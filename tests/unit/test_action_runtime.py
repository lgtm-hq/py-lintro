"""Public action release and isolated reader contracts."""

import hashlib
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
from scripts.ci.ai_tools_arg_pin import resolve_arg
from tests.contract import action_flags
from tests.unit.workflow_wiring_helpers import _load_workflow


@pytest.fixture
def pins() -> dict[str, str]:
    """Load the committed public runtime."""
    return runtime.validate(json.loads(runtime.MANIFEST.read_text(encoding="utf-8")))


def test_public_runtime(pins: dict[str, str]) -> None:
    """Every required pin has its exact format and is readable in isolation."""
    assert_that(tuple(map(int, pins["lintro"].split(".")))).is_greater_than_or_equal_to(
        (0, 188, 2),
    )
    assert_that(pins["app_digest"]).is_not_equal_to(pins["ai_digest"])
    assert_that(pins["@commitlint/cli"]).is_equal_to(
        pins["@commitlint/config-conventional"],
    )
    if pins["lintro"] == "0.188.2":
        assert_that(pins["uv"]).is_equal_to("0.13.14")
        assert_that(pins["bun"]).is_equal_to("1.4.5")
        assert_that(pins["app_digest"]).is_equal_to(
            "sha256:ba8596d842dc6f934026c8b94a43cbec11ee8ff5617845bec2364111d4c6eddf",
        )
        assert_that(pins["ai_digest"]).is_equal_to(
            "sha256:8f49e2deb885dd122f7f186e11043d4df12ea486b9af9cfccee69efb1f3a8939",
        )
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
        ("{}", "lintro", "schema"),
        ('{"schema":2}', "lintro", "schema"),
        ('{"schema":true}', "lintro", "schema"),
        (
            '{"schema":1,"uv":"1.0.0","bun":"1.0.0","lintro":"latest"}',
            "codex",
            "lintro",
        ),
        (
            '{"schema":1,"uv":"1.0.0","bun":"1.0.0","lintro":"1.0.0","app_digest":"sha256:abc"}',
            "lintro",
            "app_digest",
        ),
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
    action = tmp_path / "commit-message"
    shutil.copytree(runtime.MANIFEST.parent / "commit-message", action)
    lock = tmp_path / "requirements.txt"
    shutil.copyfile(action / "requirements.txt", lock)
    lock.write_text(
        re.sub(r"lintro==[\d.]+", "lintro==1.2.3", lock.read_text(encoding="utf-8")),
        encoding="utf-8",
    )
    monkeypatch.setenv("ACTION_RUNTIME_ASSETS", str(tmp_path))
    archive = "uv-x86_64-unknown-linux-gnu.tar.gz"
    for name, file, checksums in (
        ("UV_VERSION", archive, archive + ".sha256"),
        ("BUN_VERSION", "bun-linux-x64.zip", "SHASUMS256.txt"),
    ):
        folder = tmp_path / resolve_arg(
            dockerfile_text=Path("docker/tools.Dockerfile").read_text(encoding="utf-8"),
            name=name,
        )
        folder.mkdir(exist_ok=True)
        (folder / file).write_bytes(file.encode())
        digest = hashlib.sha256(file.encode()).hexdigest()
        (folder / checksums).write_text(f"{digest}  {file}\n", encoding="utf-8")
    monkeypatch.setattr(update_action_runtime, "MANIFEST", target)
    monkeypatch.setenv("GITHUB_REF_NAME", "v1.2.3+build.1")
    monkeypatch.setenv("FULL_DIGEST", "sha256:" + "a" * 64)
    monkeypatch.setenv("AI_DIGEST", "sha256:" + "b" * 64)
    update_action_runtime.main()
    generated = json.loads(target.read_text(encoding="utf-8"))
    assert_that((action / "requirements.txt").read_bytes()).is_equal_to(
        lock.read_bytes(),
    )
    assert_that(runtime.validate(generated)["lintro"]).is_equal_to("1.2.3")
    assert_that(generated["app_digest"]).is_equal_to("sha256:" + "a" * 64)
    assert_that(generated["ai_digest"]).is_equal_to("sha256:" + "b" * 64)
    monkeypatch.setenv("AI_DIGEST", "latest")
    with pytest.raises(ValueError, match="ai_digest"):
        update_action_runtime.main()
    monkeypatch.setenv("AI_DIGEST", "sha256:" + "b" * 64)
    monkeypatch.setenv("GITHUB_REF_NAME", "v1.2.4")
    with pytest.raises(ValueError, match="lintro requirement"):
        update_action_runtime.main()
    published = lock.read_bytes()
    lock.write_bytes(published.replace(b"1.2.3", b"1.2.4"))
    next(tmp_path.glob("*/bun-linux-x64.zip")).write_bytes(b"tampered")
    with pytest.raises(ValueError, match="checksum mismatch"):
        update_action_runtime.main()
    assert_that(json.loads(target.read_text(encoding="utf-8"))).is_equal_to(generated)
    assert_that((action / "requirements.txt").read_bytes()).is_equal_to(published)


def test_runtime_publication_order() -> None:
    """Action tags skip all publishers and only stable promotions propose pins."""
    jobs = _load_workflow(name="publish-pypi-on-tag.yml")["jobs"]
    for name, job in jobs.items():
        assert_that(job["if"]).described_as(name).contains(
            "!startsWith(github.ref_name, 'actions-v')",
        )
    update = jobs["action-runtime"]
    gate = jobs["release-gate"]
    writer = next(step for step in gate["steps"] if step.get("id") == "manifest")
    assert_that(writer["run"]).contains("write_manifest.py")
    assert_that(gate["outputs"]["dist-hashes"]).is_equal_to(
        "${{ steps.manifest.outputs.dist-hashes }}",
    )
    generate = next(
        step
        for step in update["steps"]
        if "generate-action-runtime" in step.get("run", "")
    )
    assert_that(generate["env"]["RELEASE_DIST_HASHES"]).is_equal_to(
        "${{ needs.release-gate.outputs.dist-hashes }}",
    )
    assert_that(update["needs"]).contains(
        "release-gate",
        "pypi-upload",
        "docker-promote",
        "docker-build",
    )
    assert_that(update["if"]).contains(
        "needs.classify-tag.outputs.is_prerelease == 'false'",
    )
    assert_that(jobs["notify-failure"]["needs"]).does_not_contain("action-runtime")
    assert_that(update["continue-on-error"]).is_true()
    assert_that(update["steps"][-1]["if"]).is_equal_to("failure()")
    assert_that(update["concurrency"]).is_equal_to(
        {"group": "action-runtime", "cancel-in-progress": False},
    )


def test_runtime_job_security() -> None:
    """Only the final write receives the App token on a restricted runner."""
    job = _load_workflow(name="publish-pypi-on-tag.yml")["jobs"]["action-runtime"]
    assert_that(job["permissions"]).is_equal_to({"contents": "read"})
    assert_that(job["runs-on"]).is_equal_to("ubuntu-26.04")
    assert_that(str(job)).does_not_contain("always()")
    steps = job["steps"]
    assert_that(steps[0]["uses"]).starts_with("step-security/harden-runner@")
    assert_that(steps[0]["with"]["egress-policy"]).is_equal_to("block")
    assert_that(set(steps[0]["with"]["allowed-endpoints"].split())).is_equal_to(
        {
            "github.com:443",
            "api.github.com:443",
            "codeload.github.com:443",
            "objects.githubusercontent.com:443",
            "release-assets.githubusercontent.com:443",
            "pypi.org:443",
            "files.pythonhosted.org:443",
        },
    )
    for step in steps:
        if step.get("uses", "").startswith("actions/checkout@"):
            assert_that(step["with"]["persist-credentials"]).is_false()
    generate = next(s for s in steps if "generate-action-runtime" in s.get("run", ""))
    mint = next(s for s in steps if s.get("id") == "app")
    assert_that(mint["uses"]).matches(r"^actions/create-github-app-token@[a-f0-9]{40}$")
    assert_that(steps.index(generate)).is_less_than(steps.index(mint))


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
    """A consumer workflow with every action pinned at the same release."""
    return "\n".join(
        f"  - uses: lgtm-hq/py-lintro/actions/{name}@{'a' * 40} # actions-v2.0.0"
        for name in ("commit-message", "review", "review/finalize", "check")
    )


def test_renovate_consumer(consumer: str) -> None:
    """Apply the documented extraction and version rules to a mixed tag feed."""
    readme = (runtime.MANIFEST.parent / "README.md").read_text(encoding="utf-8")
    config = json.loads(readme.split("```json\n")[1].split("```")[0])
    manager = config["customManagers"][0]
    native, rule = config["packageRules"]
    assert_that(native["matchJsonata"][0]).contains("$substringBefore(replaceString")
    for action in ("commit-message", "review", "review/finalize", "check"):
        assert_that(native["matchJsonata"][0]).contains(
            f"'{manager['packageNameTemplate']}/actions/{action}'",
        )
        assert_that(rule["matchDepNames"]).contains(action)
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
    assert_that(updated.count("b" * 40 + " # actions-v2.0.1")).is_equal_to(4)


@pytest.mark.parametrize("key", ["uv_linux_x86_64_sha256", "bun_linux_x86_64_sha256"])
def test_linux_hashes(pins: dict[str, str], key: str) -> None:
    """Both downloads need a full digest in every release."""
    assert_that(pins[key]).matches("^[a-f0-9]{64}$")
    with pytest.raises(ValueError, match=key):
        runtime.validate({"schema": 1, **pins, key: pins[key][:-1]})


@pytest.mark.parametrize(
    "key",
    ["@commitlint/config-conventional", "@commitlint/cli", "lintro"],
)
def test_action_locks(pins: dict[str, str], key: str) -> None:
    """All direct versions must agree with their hashed locks."""
    action = runtime.MANIFEST.parent / "commit-message"
    runtime.check_locks(pins, action)
    with pytest.raises(ValueError, match="runtime"):
        runtime.check_locks({**pins, key: "0.0.0"}, action)
