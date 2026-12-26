"""Tests for scripts/ci/dogfood-changed-files.sh.

Drives the changed-files selection against real temporary git repositories,
asserting the diff computation, the full-repo fallbacks, and the GITHUB_OUTPUT
contract that feeds the ``paths`` input of ./actions/check.
"""

from __future__ import annotations

import os
import subprocess  # nosec B404 - subprocess is used to drive the tool/CLI under test; invocations use shell=False
from pathlib import Path

import pytest
from assertpy import assert_that

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_SCRIPT = (_REPO_ROOT / "scripts/ci/dogfood-changed-files.sh").resolve()


def _git(repo: Path, *args: str) -> None:
    """Run a git command inside a test repository.

    Args:
        repo: Repository working directory.
        *args: Git arguments (without the leading ``git``).
    """
    subprocess.run(  # nosec B603 B607 - fixed argv run against a real binary in a controlled test; shell=False, no user shell input
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        },
    )


@pytest.fixture()
def pr_repo(tmp_path: Path) -> Path:
    """Create a git repo with a main branch and a feature branch diff.

    Args:
        tmp_path: Pytest-provided temporary directory.

    Returns:
        Path: The repository root, checked out on the feature branch with
        ``changed.py`` added and ``unchanged.py`` untouched vs main.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "--initial-branch=main")
    (repo / "unchanged.py").write_text("x = 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    _git(repo, "checkout", "-b", "feature")
    (repo / "changed.py").write_text("y = 2\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feature change")
    return repo


def _select(repo: Path, **env: str) -> tuple[str, list[str]]:
    """Run the selection script in a test repository.

    Args:
        repo: Repository to run the script in.
        **env: Environment overrides.

    Returns:
        tuple[str, list[str]]: The ``lint-mode`` and ``paths`` outputs.
    """
    output = repo.parent / "github-output"
    result = subprocess.run(  # nosec B603 - fixed local script, shell=False
        [str(_SCRIPT)],
        capture_output=True,
        text=True,
        check=False,
        cwd=repo,
        env={
            "PATH": "/usr/bin:/bin:/usr/local/bin",
            "BASE_REF": "main",
            "GITHUB_OUTPUT": str(output),
            **env,
        },
    )
    assert_that(result.returncode).described_as(result.stderr).is_equal_to(0)
    lines = output.read_text().splitlines()
    mode = lines[0].removeprefix("lint-mode=")
    delimiter = lines[1].removeprefix("paths<<")
    assert_that(lines[-1]).is_equal_to(delimiter)
    return mode, lines[2:-1]


def test_dogfood_changed_files_help() -> None:
    """dogfood-changed-files.sh should provide help and exit 0."""
    result = subprocess.run(  # nosec B603 - fixed local script, shell=False
        [str(_SCRIPT), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert_that(result.returncode).is_equal_to(0)
    assert_that(result.stdout).contains("Usage:")


def test_requires_base_ref(tmp_path: Path) -> None:
    """A missing base ref name should fail fast."""
    result = subprocess.run(  # nosec B603 - fixed local script, shell=False
        [str(_SCRIPT)],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin"},
    )
    assert_that(result.returncode).is_not_equal_to(0)
    assert_that(result.stderr).contains("BASE_REF")


def test_selects_only_changed_files(pr_repo: Path) -> None:
    """Changed-files mode names only the diffed paths."""
    assert_that(_select(pr_repo)).is_equal_to(("changed-files", ["changed.py"]))


def test_empty_diff_is_reported_as_empty(pr_repo: Path) -> None:
    """A diff that leaves nothing lintable names no path."""
    _git(pr_repo, "rm", "-q", "changed.py")
    _git(pr_repo, "commit", "-m", "drop feature file")

    assert_that(_select(pr_repo)).is_equal_to(("empty", []))


@pytest.mark.parametrize(
    "env",
    [{"BASE_REF": "no-such-branch"}, {"MAX_CHANGED_FILES": "0"}],
    ids=["unresolvable-base", "oversized-change-set"],
)
def test_falls_back_to_full_repo(pr_repo: Path, env: dict[str, str]) -> None:
    """An unresolvable or oversized diff lints the whole repo."""
    assert_that(_select(pr_repo, **env)).is_equal_to(("full-fallback", ["."]))


@pytest.mark.parametrize(
    "name",
    ["-rf.py", ",", " lead.py", "trail.py ", "two\nlines.py", "link.py"],
    ids=["dash", "comma", "leading-space", "trailing-space", "newline", "symlink"],
)
def test_name_the_action_refuses_falls_back_to_full_repo(
    pr_repo: Path,
    name: str,
) -> None:
    """A path ./actions/check cannot take widens the run instead of failing it."""
    if name == "link.py":
        (pr_repo / name).symlink_to("changed.py")
    else:
        (pr_repo / name).write_text("z = 3\n")
    _git(pr_repo, "add", "--all")
    _git(pr_repo, "commit", "-m", "awkward name")

    assert_that(_select(pr_repo)).is_equal_to(("full-fallback", ["."]))
