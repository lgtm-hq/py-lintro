"""Tests for the pull-request binary build classifier and verdict (#3071)."""

from __future__ import annotations

import subprocess  # nosec B404 - fixed git and python argv in a temp repo
import sys
from pathlib import Path
from types import ModuleType

import pytest
from assertpy import assert_that

from tests.module_helpers import load_fresh_module

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO_ROOT / "scripts" / "ci" / "binary-build-pr.py"


@pytest.fixture
def script(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Load the script as a module without running its command line.

    Args:
        monkeypatch: Unregisters the module after the test.

    Returns:
        The loaded ``binary-build-pr.py``.
    """
    return load_fresh_module(monkeypatch, path=_SCRIPT, name="binary_build_pr")


def _git(repo: Path, *args: str) -> str:
    """Run git in a temporary repository.

    Args:
        repo: Repository directory.
        *args: git arguments.

    Returns:
        Standard output, stripped.
    """
    completed = subprocess.run(  # nosec B603 B607 - fixed git argv
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


def _commit(repo: Path, *, files: dict[str, str], message: str) -> str:
    """Write files and commit them.

    Args:
        repo: Repository directory.
        files: Relative path to content.
        message: Commit message.

    Returns:
        The new commit's SHA.
    """
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def merge_repo(tmp_path: Path) -> Path:
    """Build a repository whose HEAD is a pull_request-style merge commit.

    The base branch changes docs only; the pull request branch changes
    ``scripts/build/new_helper.sh``. ``HEAD^1`` is the base tip, so the
    merge's diff against it is exactly the pull request's change.

    Args:
        tmp_path: Pytest temporary directory.

    Returns:
        The repository directory.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _commit(repo, files={"README.md": "base\n"}, message="base")
    _git(repo, "switch", "-q", "-c", "feature")
    _commit(repo, files={"scripts/build/new_helper.sh": "echo\n"}, message="pr")
    _git(repo, "switch", "-q", "main")
    _commit(repo, files={"docs/guide.md": "main moved on\n"}, message="main")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge", "feature")
    return repo


def _run_cli(
    *,
    command: str,
    cwd: Path,
    env: dict[str, str],
    output: Path,
) -> tuple[int, dict[str, str]]:
    """Run the script and read back what it wrote to GITHUB_OUTPUT.

    Args:
        command: ``classify`` or ``verdict``.
        cwd: Working directory (the checkout).
        env: Extra environment.
        output: Path used as GITHUB_OUTPUT.

    Returns:
        The exit code and the parsed outputs.
    """
    completed = subprocess.run(  # nosec B603 - fixed interpreter and script
        [sys.executable, str(_SCRIPT), command],
        cwd=cwd,
        env={"PATH": "/usr/bin:/bin", "GITHUB_OUTPUT": str(output), **env},
        capture_output=True,
        text=True,
        check=False,
    )
    written = output.read_text(encoding="utf-8") if output.exists() else ""
    pairs = dict(line.split("=", 1) for line in written.splitlines() if line)
    return completed.returncode, pairs


@pytest.mark.parametrize(
    ("path", "selected"),
    [
        ("scripts/build/build_linux.py", True),
        ("scripts/build/fixtures/nested/file.txt", True),
        (".github/actions/binary/verify/action.yml", True),
        ("lintro/assets/logo.png", True),
        ("lintro/tools/manifest.src.json", True),
        ("pyproject.toml", True),
        ("uv.lock", True),
        ("lintro/cli.py", False),
        ("lintro/tools/ruff/definition.py", False),
        ("docs/getting-started.md", False),
        ("scripts/buildx/other.sh", False),
        ("sub/pyproject.toml", False),
        (".github/actions/binary-other/action.yml", False),
    ],
)
def test_is_build_path(script: ModuleType, path: str, selected: bool) -> None:
    """Directory entries cover their subtree; file entries match exactly.

    Args:
        script: The loaded script.
        path: Changed file.
        selected: Whether it selects the build.
    """
    assert_that(script.is_build_path(path)).is_equal_to(selected)


@pytest.mark.parametrize(
    ("changed", "build", "reason_part"),
    [
        (None, True, "unavailable"),
        ([], True, "unavailable"),
        (["docs/a.md", "lintro/cli.py"], False, "no binary build input"),
        (["docs/a.md", "uv.lock"], True, "uv.lock"),
    ],
    ids=["unreadable", "empty", "out-of-scope", "build-input"],
)
def test_classify(
    script: ModuleType,
    changed: list[str] | None,
    build: bool,
    reason_part: str,
) -> None:
    """Only a readable list with no build input skips the build.

    Args:
        script: The loaded script.
        changed: Changed files, or None when unreadable.
        build: Expected decision.
        reason_part: Text the reason must carry.
    """
    decision = script.classify(changed_files=changed)

    assert_that(decision.build).is_equal_to(build)
    assert_that(decision.reason).contains(reason_part)


def test_classify_reason_is_bounded(script: ModuleType) -> None:
    """A large diff names five paths and counts the rest on one line.

    Args:
        script: The loaded script.
    """
    changed = [f"scripts/build/file_{index}.sh" for index in range(8)]

    decision = script.classify(changed_files=changed)

    assert_that(decision.reason).contains("file_4.sh", "(+3 more)")
    assert_that(decision.reason).does_not_contain("file_5.sh")
    assert_that(decision.reason).does_not_contain("\n")


@pytest.mark.parametrize(
    ("changes_result", "decision", "build_result", "passed"),
    [
        ("success", "false", "skipped", True),
        ("success", "true", "success", True),
        ("failure", "", "success", True),
        ("success", "true", "failure", False),
        ("success", "true", "cancelled", False),
        ("success", "true", "skipped", False),
        ("failure", "", "skipped", False),
        ("cancelled", "", "skipped", False),
        ("success", "false", "failure", False),
    ],
    ids=[
        "out-of-scope",
        "built",
        "classifier-failed-but-built",
        "build-failed",
        "build-cancelled",
        "wrongly-skipped",
        "classifier-failed-and-skipped",
        "classifier-cancelled",
        "out-of-scope-but-failed",
    ],
)
def test_judge(
    script: ModuleType,
    changes_result: str,
    decision: str,
    build_result: str,
    passed: bool,
) -> None:
    """Pass on an explicit out-of-scope decision or a successful matrix only.

    Args:
        script: The loaded script.
        changes_result: Result of the classification job.
        decision: Its build output.
        build_result: Result of the build matrix.
        passed: Expected verdict.
    """
    verdict = script.judge(
        changes_result=changes_result,
        build_decision=decision,
        build_result=build_result,
    )

    assert_that(verdict.passed).is_equal_to(passed)
    assert_that(verdict.message).is_not_empty()


def test_changed_files_come_from_the_merge_commit(
    script: ModuleType,
    merge_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The merge's first parent is the base tip, so only the PR's files count.

    Args:
        script: The loaded script.
        merge_repo: Repository with a merge-commit HEAD.
        monkeypatch: Changes the working directory.
    """
    monkeypatch.chdir(merge_repo)

    changed = script.changed_files_from_git(base="", head="")

    assert_that(changed).is_equal_to(["scripts/build/new_helper.sh"])


def test_a_non_merge_head_is_unreadable(
    script: ModuleType,
    merge_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a merge HEAD and no explicit range there is no list to trust.

    Args:
        script: The loaded script.
        merge_repo: Repository with a merge-commit HEAD.
        monkeypatch: Changes the working directory.
    """
    _git(merge_repo, "switch", "-q", "feature")
    monkeypatch.chdir(merge_repo)

    assert_that(script.changed_files_from_git(base="", head="")).is_none()


def test_renames_list_both_paths(
    script: ModuleType,
    merge_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Moving a build input out of the list still selects the build.

    Args:
        script: The loaded script.
        merge_repo: Repository used for its history.
        monkeypatch: Changes the working directory.
    """
    base = _git(merge_repo, "rev-parse", "HEAD")
    _git(merge_repo, "mv", "scripts/build/new_helper.sh", "docs/new_helper.sh")
    _git(merge_repo, "commit", "-q", "-m", "move")
    head = _git(merge_repo, "rev-parse", "HEAD")
    monkeypatch.chdir(merge_repo)

    changed = script.changed_files_from_git(base=base, head=head)

    assert_that(changed).contains("scripts/build/new_helper.sh", "docs/new_helper.sh")
    assert_that(script.classify(changed_files=changed).build).is_true()


@pytest.mark.parametrize(
    "name",
    [
        "scripts/build/h\u00e9llo.sh",
        'scripts/build/q"uote.sh',
        "scripts/build/t\tab.sh",
        "scripts/build/x\ny.sh",
        "scripts/build/with space.sh",
    ],
    ids=["non_ascii", "double_quote", "tab", "newline", "space"],
)
def test_unusual_file_names_still_select_the_build(
    script: ModuleType,
    merge_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    """Git quotes these names by default; quoted, they would match no build path.

    Args:
        script: The loaded script.
        merge_repo: Repository used for its history.
        tmp_path: Holds the output file.
        monkeypatch: Changes the working directory and the environment.
        name: Path of the only file the change adds.
    """
    base = _git(merge_repo, "rev-parse", "HEAD")
    (merge_repo / name).write_text("#!/bin/sh\n", encoding="utf-8")
    _git(merge_repo, "add", "-A")
    _git(merge_repo, "commit", "-q", "-m", "add an oddly named build script")
    head = _git(merge_repo, "rev-parse", "HEAD")
    output = tmp_path / "github_output"
    monkeypatch.chdir(merge_repo)
    monkeypatch.setenv("BASE_SHA", base)
    monkeypatch.setenv("HEAD_SHA", head)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    changed = script.changed_files_from_git(base=base, head=head)
    exit_code = script.main(["classify"])

    assert_that(changed).is_equal_to([name])
    assert_that(exit_code).is_equal_to(0)
    written = output.read_text(encoding="utf-8").splitlines()
    assert_that(written).is_length(2)
    assert_that(written[0]).is_equal_to("build=true")
    assert_that(written[1]).starts_with("reason=build inputs changed: ")


def test_classify_cli_writes_outputs(merge_repo: Path, tmp_path: Path) -> None:
    """The classify command writes build and reason for the workflow.

    Args:
        merge_repo: Repository with a merge-commit HEAD.
        tmp_path: Pytest temporary directory.
    """
    code, outputs = _run_cli(
        command="classify",
        cwd=merge_repo,
        env={},
        output=tmp_path / "out",
    )

    assert_that(code).is_equal_to(0)
    assert_that(outputs["build"]).is_equal_to("true")
    assert_that(outputs["reason"]).contains("scripts/build/new_helper.sh")


def test_classify_cli_fails_open_outside_a_repository(tmp_path: Path) -> None:
    """No readable diff resolves to building, never to an error.

    Args:
        tmp_path: Pytest temporary directory, not a git repository.
    """
    workdir = tmp_path / "plain"
    workdir.mkdir()

    code, outputs = _run_cli(
        command="classify",
        cwd=workdir,
        env={"GIT_CEILING_DIRECTORIES": str(tmp_path)},
        output=tmp_path / "out",
    )

    assert_that(code).is_equal_to(0)
    assert_that(outputs["build"]).is_equal_to("true")


@pytest.mark.parametrize(
    ("build_result", "expected_code"),
    [("success", 0), ("cancelled", 1)],
)
def test_verdict_cli_exit_code(
    tmp_path: Path,
    build_result: str,
    expected_code: int,
) -> None:
    """The verdict command's exit code is the result check.

    Args:
        tmp_path: Pytest temporary directory.
        build_result: Result of the build matrix.
        expected_code: Expected exit code.
    """
    code, _ = _run_cli(
        command="verdict",
        cwd=tmp_path,
        env={
            "CHANGES_RESULT": "success",
            "BUILD_DECISION": "true",
            "BUILD_RESULT": build_result,
        },
        output=tmp_path / "out",
    )

    assert_that(code).is_equal_to(expected_code)
