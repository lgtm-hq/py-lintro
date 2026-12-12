"""Public action release and isolated reader contracts."""

import json
import re
import shutil
import sys
from pathlib import Path

import pytest
from assertpy import assert_that

from actions._lib import runtime
from lintro.models.core.subprocess_result import SubprocessResult
from lintro.plugins.subprocess_executor import run_subprocess
from scripts.ci import update_action_runtime
from tests.contract import action_flags
from tests.unit.workflow_wiring_helpers import _load_workflow


@pytest.fixture
def pins() -> dict[str, str]:
    """Load the committed public runtime."""
    return runtime.validate(json.loads(runtime.MANIFEST.read_text(encoding="utf-8")))


def test_public_runtime(pins: dict[str, str]) -> None:
    """Every required pin has its exact format and is readable in isolation."""
    versions = {
        "lintro",
        "claude",
        "codex",
        "@commitlint/cli",
        "@commitlint/config-conventional",
    }
    assert_that(set(pins)).is_equal_to(versions | {"cursor", "app_digest", "ai_digest"})
    for key in versions:
        assert_that(pins[key]).matches(r"^[0-9]+\.[0-9]+\.[0-9]+$")
    for key in ("app_digest", "ai_digest"):
        assert_that(pins[key]).matches(r"^sha256:[a-f0-9]{64}$")
    assert_that(pins["cursor"]).matches(r"^[0-9]{4}\.[0-9]{2}\.[0-9]{2}-[a-f0-9]{7}$")
    result = run_subprocess(
        cmd=[sys.executable, "-I", runtime.__file__, "lintro"],
        timeout=10,
    )
    assert_that(result.returncode).is_zero()
    assert_that(result.stdout).is_equal_to(pins["lintro"] + "\n")


@pytest.mark.parametrize(
    ("contents", "key", "reason"),
    [
        (None, "lintro", "runtime.json"),
        ("{", "lintro", "Expecting"),
        ("[]", "lintro", "object"),
        ("{}", "lintro", "lintro"),
        ('{"lintro":"latest"}', "codex", "lintro"),
        ('{"lintro":"1.0.0","app_digest":"sha256:abc"}', "lintro", "app_digest"),
        ("{}", "absent", "invalid choice"),
    ],
)
def test_reader_usage_errors(
    tmp_path: Path,
    contents: str | None,
    key: str,
    reason: str,
) -> None:
    """Bad manifests and unknown keys never return a partial result."""
    lib = tmp_path / "_lib"
    lib.mkdir()
    reader = shutil.copy(runtime.__file__, lib)
    if contents is not None:
        (tmp_path / "runtime.json").write_text(contents, encoding="utf-8")
    result = run_subprocess(cmd=[sys.executable, "-I", str(reader), key], timeout=10)
    assert_that(result.returncode).is_equal_to(2)
    assert_that(result.stdout).is_empty()
    assert_that(result.stderr).contains("usage:", reason).does_not_contain("Traceback")


def test_generate_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Use the tagged inputs and reject an unpromoted digest before writing."""
    target = tmp_path / "runtime.json"
    monkeypatch.setattr(update_action_runtime, "MANIFEST", target)
    monkeypatch.setenv("GITHUB_REF_NAME", "v1.2.3")
    monkeypatch.setenv("FULL_DIGEST", "sha256:" + "a" * 64)
    monkeypatch.setenv("AI_DIGEST", "sha256:" + "b" * 64)
    update_action_runtime.main()
    generated = json.loads(target.read_text(encoding="utf-8"))
    assert_that(generated["lintro"]).is_equal_to("1.2.3")
    assert_that(generated["app_digest"]).is_equal_to("sha256:" + "a" * 64)
    assert_that(generated["ai_digest"]).is_equal_to("sha256:" + "b" * 64)
    monkeypatch.setenv("AI_DIGEST", "latest")
    with pytest.raises(ValueError, match="ai_digest"):
        update_action_runtime.main()
    assert_that(json.loads(target.read_text(encoding="utf-8"))).is_equal_to(generated)


def test_runtime_publication_order() -> None:
    """Action tags skip all publishers and only stable promotions propose pins."""
    jobs = _load_workflow(name="publish-pypi-on-tag.yml")["jobs"]
    for name, job in jobs.items():
        assert_that(job["if"]).described_as(name).contains(
            "!startsWith(github.ref_name, 'actions-v')",
        )
    update = jobs["action-runtime"]
    assert_that(update["needs"]).contains(
        "pypi-upload",
        "docker-promote",
        "docker-build",
    )
    assert_that(update["if"]).contains(
        "needs.classify-tag.outputs.is_prerelease == 'false'",
    )
    assert_that(jobs["notify-failure"]["needs"]).contains("action-runtime")


def test_action_flags(monkeypatch: pytest.MonkeyPatch, pins: dict[str, str]) -> None:
    """Only whole, advertised options of the selected release pass."""

    def help_result(*, cmd: list[str], timeout: float) -> SubprocessResult:
        expected = [
            "uv",
            "tool",
            "run",
            "--from",
            f"lintro=={pins['lintro']}",
            "lintro",
            "check",
            "--help",
        ]
        if cmd != expected:
            return SubprocessResult(1, "", "wrong wheel", "")
        return SubprocessResult(0, "  -t, --tools TEXT  See --other\n", "", "")

    monkeypatch.setattr(action_flags, "run_subprocess", help_result)
    action_flags.assert_action_flags(command=["check"], flags=["-t", "--tools"])
    with pytest.raises(AssertionError, match="--tool"):
        action_flags.assert_action_flags(command=["check"], flags=["--tool"])


@pytest.fixture
def consumer() -> str:
    """A consumer workflow with all three pins at the same release."""
    return "\n".join(
        f"  - uses: lgtm-hq/py-lintro/actions/{name}@{'a' * 40} # actions-v2.0.0"
        for name in ("commit-message", "review", "check")
    )


def test_renovate_consumer(consumer: str) -> None:
    """Apply the documented extraction and version rules to a mixed tag feed."""
    readme = (runtime.MANIFEST.parent / "README.md").read_text(encoding="utf-8")
    config = json.loads(readme.split("```json\n")[1].split("```")[0])
    manager = config["customManagers"][0]
    rule = config["packageRules"][1]
    assert_that(rule["matchPackageNames"]).contains(manager["packageNameTemplate"])
    assert_that(rule["groupName"]).is_equal_to("Lintro actions")
    pattern = re.compile(manager["matchStrings"][0].replace("(?<", "(?P<"))
    version = re.compile(
        manager["versioningTemplate"].removeprefix("regex:").replace("(?<", "(?P<"),
    )
    tags = ["v9.0.0", "actions-v1.0.13", "actions-v2.0.1", "actions-v3.0.0"]
    eligible = [tag for tag in tags if version.fullmatch(tag)]
    assert_that(eligible).is_equal_to(["actions-v2.0.1"])
    for match in pattern.finditer(consumer):
        assert_that(match["currentDigest"]).is_equal_to("a" * 40)
        assert_that(match["currentValue"]).is_equal_to("actions-v2.0.0")
    updated = pattern.sub(
        lambda m: m[0]
        .replace(m["currentDigest"], "b" * 40)
        .replace(m["currentValue"], eligible[0]),
        consumer,
    )
    assert_that(updated.count("b" * 40 + " # actions-v2.0.1")).is_equal_to(3)
