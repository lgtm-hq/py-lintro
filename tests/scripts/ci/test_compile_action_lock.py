"""Offline checks for action lock generation during PyPI propagation."""

from __future__ import annotations

import json
import subprocess  # nosec B404 - construct a simulated uv timeout
from pathlib import Path

import pytest
from assertpy import assert_that

from scripts.ci import compile_action_lock as action

_WHEEL = "lintro-1.2.3-py3-none-any.whl"
_SOURCE = "lintro-1.2.3.tar.gz"
_HASHES = {_WHEEL: "a" * 64, _SOURCE: "b" * 64}
_PIN = "lintro==1.2.3"
# uv 0.14.0 on a local simple index, matching the release resolver failure.
_MISSING = (
    "error: No solution found when resolving dependencies\n"
    f"  cause: Because there is no version of {_PIN} and you require {_PIN}, "
    "we can conclude that your requirements are unsatisfiable."
)
_NO_WHEEL = f"Because {_PIN} has no usable wheels and you require {_PIN},"
_LOCK = f"{_PIN} \\\n    --hash=sha256:{_HASHES[_WHEEL]} \\\n    --hash=sha256:{_HASHES[_SOURCE]}\n"


@pytest.fixture
def uv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Stand in for the verified uv executable, recording both requests."""
    executable = tmp_path / "uv"
    executable.write_text(
        """#!/usr/bin/env python3
import json, sys
from pathlib import Path
root = Path(__file__).parent
with (root / "calls").open("a") as log:
    print(json.dumps([sys.argv[1:], sys.stdin.read()]), file=log)
plan = root / "plan"
responses = json.loads(plan.read_text())
error = responses.pop(0)
plan.write_text(json.dumps(responses))
if error:
    print(error, file=sys.stderr)
    sys.exit(1)
if "compile" in sys.argv:
    print((root / "lock").read_text(), end="")
""",
        encoding="utf-8",
    )
    executable.chmod(0o755)
    (tmp_path / "lock").write_text(_LOCK, encoding="utf-8")
    monkeypatch.setattr(action, "_BACKOFF", (0, 0))
    return executable


def _resolve(uv: Path, responses: list[str]) -> None:
    """Resolve against a deterministic sequence of index responses."""
    (uv.parent / "plan").write_text(json.dumps(responses), encoding="utf-8")
    action.compile_lock(uv=uv, assets=uv.parent, version="1.2.3", hashes=_HASHES)


@pytest.mark.parametrize(
    "responses",
    [
        ["", ""],
        [_MISSING, _NO_WHEEL, "", ""],
        ["", _MISSING, ""],
    ],
    ids=["available", "delayed-wheel", "stale-compile-index"],
)
def test_stage_verified_lock(uv: Path, responses: list[str]) -> None:
    """Each attempt bypasses the cache and resolves only the new release."""
    _resolve(uv, responses)
    calls = (uv.parent / "calls").read_text(encoding="utf-8").splitlines()
    assert_that(calls).is_length(len(responses))
    for call in calls:
        args, requirement = json.loads(call)
        assert_that(args).contains("--no-cache", "--only-binary", ":all:")
        if "install" in args:
            assert_that(args).contains("--require-hashes", "--no-deps", "--target")
            assert_that(requirement).is_equal_to(f"{_PIN} --hash=sha256:{'a' * 64}\n")
        else:
            assert_that(args).contains("compile", "--generate-hashes")
            assert_that(requirement).is_equal_to(f"{_PIN}\n")
    staged = uv.parent / "requirements.txt"
    assert_that(staged.read_text(encoding="utf-8")).is_equal_to(_LOCK)


@pytest.mark.parametrize(
    ("responses", "error"),
    [
        ([_MISSING] * 3, TimeoutError),
        ([_MISSING, "", _NO_WHEEL, _MISSING], TimeoutError),
        (["Hash mismatch for lintro==1.2.3"], RuntimeError),
        (["", "No compatible version of click"], RuntimeError),
        ([_MISSING.replace("1.2.3", "1.2.30")], RuntimeError),
    ],
    ids=["absent", "shared-budget", "wrong-bytes", "dependency", "other-version"],
)
def test_failed_resolution_leaves_no_lock(
    uv: Path,
    responses: list[str],
    error: type[Exception],
) -> None:
    """Retry only missing wheels, with a bound shared across both steps."""
    with pytest.raises(error, match="lintro==1.2.3"):
        _resolve(uv, responses)
    assert_that((uv.parent / "plan").read_text(encoding="utf-8")).is_equal_to("[]")
    assert_that((uv.parent / "requirements.txt").exists()).is_false()


@pytest.mark.parametrize(
    "lock",
    [
        _LOCK.replace("1.2.3", "1.2.2"),
        _LOCK.replace("a" * 64, "c" * 64),
        _LOCK.replace("b" * 64, "d" * 64),
        _LOCK + _LOCK,
    ],
    ids=["old-version", "wrong-wheel", "extra-hash", "duplicate"],
)
def test_reject_unapproved_lock(uv: Path, lock: str) -> None:
    """A later resolution cannot substitute hashes or change the version."""
    (uv.parent / "lock").write_text(lock, encoding="utf-8")
    with pytest.raises(ValueError, match="lintro==1.2.3"):
        _resolve(uv, ["", ""])
    assert_that((uv.parent / "requirements.txt").exists()).is_false()


@pytest.mark.parametrize(
    ("version", "hashes"),
    [
        ("latest", _HASHES),
        ("1.2.3", {_SOURCE: "a" * 64}),
        ("1.2.3", {**_HASHES, _WHEEL: "not-a-digest"}),
        ("1.2.2", _HASHES),
    ],
    ids=["bad-pin", "missing-wheel", "malformed-digest", "other-release"],
)
def test_invalid_release_rejected_before_uv(
    uv: Path,
    version: str,
    hashes: dict[str, str],
) -> None:
    """An invalid release never reaches the resolver."""
    with pytest.raises(ValueError, match="version|manifest"):
        action.compile_lock(uv=uv, assets=uv.parent, version=version, hashes=hashes)
    assert_that((uv.parent / "calls").exists()).is_false()


def test_wheel_only_lock_is_valid(uv: Path) -> None:
    """A wheel-only index need not advertise the approved sdist yet."""
    lock = f"{_PIN} --hash=sha256:{_HASHES[_WHEEL]}\n"
    (uv.parent / "lock").write_text(lock, encoding="utf-8")
    _resolve(uv, ["", ""])
    staged = uv.parent / "requirements.txt"
    assert_that(staged.read_text(encoding="utf-8")).is_equal_to(lock)


def test_deadline_prevents_another_attempt(
    uv: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A remaining delay longer than the budget ends retries immediately."""
    monkeypatch.setattr(action, "_BACKOFF", (action._BUDGET + 1,))
    with pytest.raises(TimeoutError, match="still unavailable"):
        _resolve(uv, [_MISSING, "", ""])
    assert_that((uv.parent / "requirements.txt").exists()).is_false()


def test_resolver_timeout_preserves_diagnostics(
    uv: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Report partial uv diagnostics when the process exhausts its budget."""

    def hang(*args: object, **kwargs: object) -> None:
        """Simulate a stalled uv process."""
        raise subprocess.TimeoutExpired("uv", 150, stderr=b"fetching wheel")

    monkeypatch.setattr(subprocess, "run", hang)
    with pytest.raises(TimeoutError, match="timed out resolving"):
        _resolve(uv, [])
    assert_that(capsys.readouterr().err).contains("fetching wheel")
