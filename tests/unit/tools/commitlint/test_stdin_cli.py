"""``commitlint:message_from=stdin`` through the real ``lintro chk`` (#3620).

A stand-in ``commitlint`` is the only executable on ``PATH``; everything else
(option parsing, the stdin read, the plugin, exit-code resolution and the
reports) runs as shipped.
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - runs lintro itself with fixed args
import sys
from pathlib import Path

import pytest
from assertpy import assert_that
from click.testing import CliRunner, Result

from lintro.cli import cli
from tests.unit.tools.commitlint.stub_commitlint import StubCommitlint

_STDIN_MODE = ["--tool-options", "commitlint:message_from=stdin"]


@pytest.fixture
def in_project(project: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run from the project so only its (absent) lintro config applies.

    Args:
        project: Project with a commitlint config.
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The project directory.
    """
    monkeypatch.chdir(project)
    return project


def _chk(
    project: Path,
    message: bytes,
    *args: str,
    tools: str = "commitlint",
) -> Result:
    """Pipe ``message`` to ``lintro chk`` in stdin mode.

    Args:
        project: Project to check.
        message: Bytes on lintro's stdin.
        *args: Extra ``chk`` arguments.
        tools: The ``--tools`` selection.

    Returns:
        The Click result.
    """
    return CliRunner().invoke(
        cli,
        ["chk", "--tools", tools, *_STDIN_MODE, "--no-art", *args, str(project)],
        input=message,
        catch_exceptions=False,
    )


@pytest.mark.parametrize(
    ("message", "detail", "expected"),
    [
        (b"feat: add x\n", True, 0),
        (b"updated stuff\n", True, 1),
        (b"feat: add x\n", False, 0),
        (b"updated stuff\n", False, 1),
    ],
    ids=["clean-detail", "violation-detail", "clean", "violation"],
)
def test_message_verdict_sets_the_exit_code(
    in_project: Path,
    stub: StubCommitlint,
    message: bytes,
    detail: bool,
    expected: int,
) -> None:
    """A clean message exits 0 and a rule violation exits 1.

    Args:
        in_project: Project to check, also the working directory.
        stub: The stand-in commitlint.
        message: The piped message.
        detail: Whether ``--exit-code-detail`` is on.
        expected: The exit code.
    """
    flag = ["--exit-code-detail"] if detail else []

    result = _chk(in_project, message, *flag)

    assert_that(result.exit_code).is_equal_to(expected)
    assert_that(stub.calls).is_equal_to([{"args": [], "stdin": message}])


@pytest.mark.parametrize(
    ("config", "reason"),
    [
        (None, "commitlint config missing: add one"),
        ("BROKEN", "SyntaxError: Unexpected token"),
        ("MISSING_PRESET", "Cannot find module"),
    ],
    ids=["missing-config", "broken-config", "missing-preset"],
)
@pytest.mark.parametrize(("detail", "expected"), [(True, 3), (False, 1)])
def test_config_problem_is_no_verdict(
    in_project: Path,
    stub: StubCommitlint,
    config: str | None,
    reason: str,
    detail: bool,
    expected: int,
) -> None:
    """A missing or unloadable config exits 3 with detail on, 1 without.

    Args:
        in_project: Project to check, also the working directory.
        stub: The stand-in commitlint.
        config: Config content, or None to remove it.
        reason: Text the incomplete reason carries.
        detail: Whether ``--exit-code-detail`` is on.
        expected: The exit code.
    """
    config_file = in_project / "commitlint.config.mjs"
    if config is None:
        config_file.unlink()
    else:
        config_file.write_text(config, encoding="utf-8")
    flag = ["--exit-code-detail"] if detail else []

    result = _chk(in_project, b"feat: add x\n", *flag)

    assert_that(result.exit_code).is_equal_to(expected)
    assert_that(result.output).contains(reason)


def test_json_report_names_the_incomplete_reason(
    in_project: Path,
    stub: StubCommitlint,
) -> None:
    """The JSON report marks the run incomplete and says why.

    Args:
        in_project: Project to check, also the working directory.
        stub: The stand-in commitlint.
    """
    (in_project / "commitlint.config.mjs").unlink()

    result = _chk(
        in_project,
        b"feat: add x\n",
        "--exit-code-detail",
        "--output-format",
        "json",
    )

    report = json.loads(result.stdout)
    [tool] = [row for row in report["results"] if row["tool"] == "commitlint"]
    assert_that(result.exit_code).is_equal_to(3)
    assert_that(tool["incomplete"]).is_true()
    assert_that(tool["incomplete_reason"]).starts_with("commitlint config missing:")


@pytest.mark.parametrize(
    ("tools", "message", "error"),
    [
        ("commitlint,ruff", b"feat: add x\n", "only tool in the run"),
        ("commitlint", b"", "empty commit message"),
        ("commitlint", b"\n\n", "empty commit message"),
    ],
    ids=["other-tool-selected", "empty", "blank"],
)
@pytest.mark.parametrize(("detail", "expected"), [(True, 2), (False, 1)])
def test_wrong_invocation_is_a_usage_error(
    in_project: Path,
    stub: StubCommitlint,
    tools: str,
    message: bytes,
    error: str,
    detail: bool,
    expected: int,
) -> None:
    """Another tool beside commitlint, or no message, exits 2 with detail on.

    Args:
        in_project: Project to check, also the working directory.
        stub: The stand-in commitlint.
        tools: The ``--tools`` selection.
        message: The piped message.
        error: Text the usage error carries.
        detail: Whether ``--exit-code-detail`` is on.
        expected: The exit code.
    """
    flag = ["--exit-code-detail"] if detail else []

    result = _chk(in_project, message, *flag, tools=tools)

    assert_that(result.exit_code).is_equal_to(expected)
    assert_that(result.output).contains(error)
    assert_that(stub.calls).is_empty()


def test_missing_binary_is_no_verdict(
    in_project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    no_local_node_install: None,
) -> None:
    """With commitlint installed nowhere the run has no verdict.

    Args:
        in_project: Project to check, also the working directory.
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
        no_local_node_install: Keeps a checkout's node_modules out of reach.
    """
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))

    result = _chk(in_project, b"feat: add x\n", "--exit-code-detail")

    assert_that(result.exit_code).is_equal_to(3)
    assert_that(result.output).contains("commitlint is not installed")


@pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")
def test_terminal_stdin_fails_instead_of_hanging(
    in_project: Path,
    stub: StubCommitlint,
) -> None:
    """With a terminal on stdin lintro refuses at once rather than wait.

    Args:
        in_project: Project to check, also the working directory.
        stub: The stand-in commitlint.
    """
    import pty

    leader, follower = pty.openpty()
    try:
        completed = subprocess.run(  # nosec B603 - fixed argv, shell=False
            [
                sys.executable,
                "-m",
                "lintro",
                "chk",
                "--tools",
                "commitlint",
                *_STDIN_MODE,
                "--exit-code-detail",
                "--no-art",
                str(in_project),
            ],
            stdin=follower,
            capture_output=True,
            text=True,
            timeout=120,
            cwd=in_project,
            env={**os.environ, "CI": ""},
            check=False,
        )
    finally:
        os.close(follower)
        os.close(leader)

    assert_that(completed.returncode).is_equal_to(2)
    assert_that(completed.stdout + completed.stderr).contains("nothing is piped")
    assert_that(stub.calls).is_empty()
