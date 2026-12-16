"""``commitlint:message_from=stdin`` through the real ``lintro chk`` (#3620).

A stand-in ``commitlint`` is the only executable on ``PATH``; everything else
(option parsing, the stdin read, the plugin, exit-code resolution and the
reports) runs as shipped.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404 - runs lintro itself with fixed args
import sys
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that
from click.testing import CliRunner, Result

from lintro.cli import cli
from tests.unit.tools.commitlint.stub_commitlint import (
    STDIN_ARGS,
    StubCommitlint,
    path_with,
)

#: ``git`` as found before any test narrows ``PATH`` to the stub.
_GIT = shutil.which("git")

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
    assert_that(stub.calls).is_equal_to([{"args": STDIN_ARGS, "stdin": message}])


@pytest.mark.parametrize(
    ("config", "reason"),
    [
        (None, "commitlint config missing: add one"),
        ("BROKEN", "SyntaxError: Unexpected token"),
        ("MISSING_PRESET", "Cannot find module"),
        ("THROWING_RULE", "Error: rule exploded"),
        # Report-like text on stdout and stderr is not a violation (#3649).
        ("REPORT_LIKE_CRASH", "Error: bad config"),
    ],
    ids=[
        "missing-config",
        "broken-config",
        "missing-preset",
        "throwing-rule",
        "report-like-crash",
    ],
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


def _json_report(result: Result) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return commitlint's row and the summary from a JSON report.

    Args:
        result: The Click result of a ``--output-format json`` run.

    Returns:
        The commitlint row and the run summary.
    """
    report = json.loads(result.stdout)
    [tool] = [row for row in report["results"] if row["tool"] == "commitlint"]
    return tool, report["summary"]


def test_plugin_rule_with_a_slash_is_a_violation(
    in_project: Path,
    stub: StubCommitlint,
) -> None:
    """Rules named ``team/subject`` or ``@scope/x.y_z`` are findings, not a crash.

    Args:
        in_project: Project to check, also the working directory.
        stub: The stand-in commitlint.
    """
    (in_project / "commitlint.config.mjs").write_text("SLASH_RULES", encoding="utf-8")

    result = _chk(
        in_project,
        b"feat: bad thing\n",
        "--exit-code-detail",
        "--output-format",
        "json",
    )

    tool, summary = _json_report(result)
    assert_that(result.exit_code).is_equal_to(1)
    assert_that(tool["status"]).is_equal_to("failed")
    assert_that(tool).does_not_contain_key("incomplete_reason")
    assert_that([issue["code"] for issue in tool["issues"]]).is_equal_to(
        ["team/subject", "@scope/x.y_z"],
    )
    assert_that(summary["severity_counts"]).contains_entry(
        {"error": 1},
        {"warning": 1},
    )


@pytest.mark.parametrize(("detail", "expected"), [(True, 0), (False, 0)])
def test_warning_only_message_passes_and_shows_the_warning(
    in_project: Path,
    stub: StubCommitlint,
    detail: bool,
    expected: int,
) -> None:
    """Warnings do not fail stdin mode, as they do not fail commitlint.

    Args:
        in_project: Project to check, also the working directory.
        stub: The stand-in commitlint.
        detail: Whether ``--exit-code-detail`` is on.
        expected: The exit code.
    """
    flag = ["--exit-code-detail"] if detail else []

    result = _chk(
        in_project,
        b"feat: x\nbody line no blank\n",
        *flag,
        "--output-format",
        "json",
    )

    tool, summary = _json_report(result)
    assert_that(result.exit_code).is_equal_to(expected)
    assert_that(tool["success"]).is_true()
    assert_that([issue["code"] for issue in tool["issues"]]).is_equal_to(
        ["body-leading-blank"],
    )
    assert_that(summary["total_issues"]).is_zero()
    assert_that(summary["severity_counts"]).contains_entry(
        {"error": 0},
        {"warning": 1},
    )


def test_error_beside_a_warning_still_fails(
    in_project: Path,
    stub: StubCommitlint,
) -> None:
    """An error-level finding fails the run even with warnings beside it.

    Args:
        in_project: Project to check, also the working directory.
        stub: The stand-in commitlint.
    """
    result = _chk(
        in_project,
        b"updated stuff\nno blank\n",
        "--exit-code-detail",
        "--output-format",
        "json",
    )

    tool, summary = _json_report(result)
    assert_that(result.exit_code).is_equal_to(1)
    assert_that([issue["code"] for issue in tool["issues"]]).is_equal_to(
        ["subject-empty", "type-empty", "body-leading-blank"],
    )
    assert_that(summary["total_issues"]).is_equal_to(2)


@pytest.mark.skipif(_GIT is None, reason="needs git")
def test_diff_is_ignored_in_a_git_repository(
    in_project: Path,
    stub: StubCommitlint,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``--diff`` with a ref that does not exist cannot stop stdin mode.

    Args:
        in_project: Project to check, also the working directory.
        stub: The stand-in commitlint.
        monkeypatch: Pytest monkeypatch fixture.
    """
    git = Path(str(_GIT))
    monkeypatch.setenv("PATH", path_with(stub.bin_dir, git.parent))
    subprocess.run(  # nosec B603 - fixed argv, shell=False
        [str(git), "init", "-q", str(in_project)],
        check=True,
    )

    result = _chk(
        in_project,
        b"feat: add x\n",
        "--diff",
        "not-a-ref",
        "--exit-code-detail",
    )

    assert_that(result.exit_code).is_equal_to(0)
    assert_that(stub.calls).is_equal_to(
        [{"args": STDIN_ARGS, "stdin": b"feat: add x\n"}],
    )


@pytest.mark.parametrize(("detail", "expected"), [(True, 2), (False, 1)])
def test_stdin_mode_in_the_config_names_the_cause(
    in_project: Path,
    stub: StubCommitlint,
    detail: bool,
    expected: int,
) -> None:
    """``message_from = "stdin"`` in pyproject breaks a plain ``lintro chk``.

    The usage error says the setting in ``[tool.lintro.commitlint]`` is the
    cause and that it belongs on the command line.

    Args:
        in_project: Project to check, also the working directory.
        stub: The stand-in commitlint.
        detail: Whether ``--exit-code-detail`` is on.
        expected: The exit code.
    """
    (in_project / "pyproject.toml").write_text(
        '[tool.lintro.commitlint]\nmessage_from = "stdin"\n',
        encoding="utf-8",
    )
    flag = ["--exit-code-detail"] if detail else []

    result = CliRunner().invoke(
        cli,
        ["chk", "--no-art", *flag, str(in_project)],
        input=b"feat: add x\n",
        catch_exceptions=False,
    )

    assert_that(result.exit_code).is_equal_to(expected)
    assert_that(result.output).contains(
        "message_from is set in [tool.lintro.commitlint]",
        "meant for the command line",
    )
    assert_that(stub.calls).is_empty()
