"""Tests for TaploPlugin check and fix method execution."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.tools.taplo.definition import TaploPlugin
from tests.test_samples_helpers import copy_sample

# Tests for TaploPlugin.check method


def test_check_with_mocked_subprocess_success(
    taplo_plugin: TaploPlugin,
    tmp_path: Path,
) -> None:
    """Check returns success when no issues found.

    Args:
        taplo_plugin: The TaploPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    test_file = copy_sample(
        tmp_path,
        "tools",
        "config",
        "taplo",
        "taplo_clean.toml",
        dest_name="test.toml",
    )

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            taplo_plugin,
            "_run_subprocess",
            return_value=(True, ""),
        ):
            result = taplo_plugin.check([str(test_file)], {})

    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)


def test_check_with_mocked_subprocess_lint_errors(
    taplo_plugin: TaploPlugin,
    tmp_path: Path,
) -> None:
    """Check returns issues when taplo lint finds problems.

    Args:
        taplo_plugin: The TaploPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    test_file = copy_sample(
        tmp_path,
        "tools",
        "config",
        "taplo",
        "taplo_invalid.toml",
        dest_name="test.toml",
    )

    taplo_output = """error[invalid_value]: invalid value
  --> test.toml:1:10
   |
 1 | invalid =
   |          ^ expected a value
"""

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            taplo_plugin,
            "_run_subprocess",
            side_effect=[(False, taplo_output), (True, "")],
        ):
            result = taplo_plugin.check([str(test_file)], {})

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_greater_than(0)


def test_check_with_mocked_subprocess_format_issues(
    taplo_plugin: TaploPlugin,
    tmp_path: Path,
) -> None:
    """Check returns issues when taplo fmt --check finds formatting problems.

    Args:
        taplo_plugin: The TaploPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    test_file = copy_sample(
        tmp_path,
        "tools",
        "config",
        "taplo",
        "taplo_unformatted.toml",
        dest_name="test.toml",
    )

    format_output = """error[formatting]: the file is not properly formatted
  --> test.toml:2:1
   |
 2 | name="test"
   | ^ formatting issue
"""

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            taplo_plugin,
            "_run_subprocess",
            side_effect=[(True, ""), (False, format_output)],
        ):
            result = taplo_plugin.check([str(test_file)], {})

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_greater_than(0)


def test_check_with_no_toml_files(
    taplo_plugin: TaploPlugin,
    tmp_path: Path,
) -> None:
    """Check returns success when no TOML files found.

    Args:
        taplo_plugin: The TaploPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    non_toml_file = tmp_path / "test.txt"
    non_toml_file.write_text("Not a TOML file")

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        result = taplo_plugin.check([str(non_toml_file)], {})

    assert_that(result.success).is_true()
    assert_that(result.output).is_not_none().contains("No")


# Tests for TaploPlugin.fix method


def test_fix_with_mocked_subprocess_success(
    taplo_plugin: TaploPlugin,
    tmp_path: Path,
) -> None:
    """Fix returns success when formatting applied successfully.

    Args:
        taplo_plugin: The TaploPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    test_file = copy_sample(
        tmp_path,
        "tools",
        "config",
        "taplo",
        "taplo_unformatted.toml",
        dest_name="test.toml",
    )

    format_issue_output = """error[formatting]: the file is not properly formatted
  --> test.toml:2:1
   |
 2 | name="test"
   | ^ formatting issue
"""

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            taplo_plugin,
            "_run_subprocess",
            side_effect=[
                (False, format_issue_output),  # initial format check
                (True, ""),  # lint check
                (True, ""),  # fix command
            ],
        ):
            result = taplo_plugin.fix([str(test_file)], {})

    assert_that(result.success).is_true()
    assert_that(result.fixed_issues_count).is_equal_to(1)
    assert_that(result.remaining_issues_count).is_equal_to(0)


def test_fix_measures_before_it_writes_and_never_re_lints(
    taplo_plugin: TaploPlugin,
    tmp_path: Path,
) -> None:
    """Fix runs exactly three commands: format check, lint, then fmt.

    Since #1743 taplo no longer re-runs ``fmt --check`` and ``lint`` in-process
    to count what survived. What it still owns is the pre-fix measurement the
    run-level verify pass subtracts its residual from — a fourth and fifth
    subprocess call here would be that deleted implementation coming back.

    Args:
        taplo_plugin: The TaploPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    test_file = copy_sample(
        tmp_path,
        "tools",
        "config",
        "taplo",
        "taplo_invalid.toml",
        dest_name="test.toml",
    )

    format_issue = """error[formatting]: the file is not properly formatted
  --> test.toml:1:1
   |
 1 | invalid =
   | ^ formatting issue
"""
    lint_issue = """error[invalid_value]: invalid value
  --> test.toml:1:10
   |
 1 | invalid =
   |          ^ expected a value
"""

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            taplo_plugin,
            "_run_subprocess",
            side_effect=[
                (False, format_issue),  # initial format check
                (False, lint_issue),  # initial lint check
                (True, ""),  # fix command
            ],
        ) as run_subprocess:
            result = taplo_plugin.fix([str(test_file)], {})

    assert_that(run_subprocess.call_count).is_equal_to(3)
    # A swap that keeps the count at three but makes the last call another
    # read-only probe would be the deleted self-verify wearing a disguise, so
    # pin the writing command itself rather than only how many ran.
    write_argv = run_subprocess.call_args_list[2].kwargs["cmd"]
    assert_that(write_argv).contains("fmt")
    assert_that(write_argv).does_not_contain("--check")
    assert_that(result.success).is_true()
    assert_that(result.initial_issues_count).is_equal_to(2)
    assert_that(result.initial_issues).is_length(2)
    assert_that(result.fixed_issues_count).is_equal_to(2)
    assert_that(result.remaining_issues_count).is_equal_to(0)


def test_fix_with_no_changes_needed(
    taplo_plugin: TaploPlugin,
    tmp_path: Path,
) -> None:
    """Fix returns success when no changes are needed.

    Args:
        taplo_plugin: The TaploPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    test_file = copy_sample(
        tmp_path,
        "tools",
        "config",
        "taplo",
        "taplo_clean.toml",
        dest_name="test.toml",
    )

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            taplo_plugin,
            "_run_subprocess",
            side_effect=[
                (True, ""),  # initial format check - no issues
                (True, ""),  # initial lint check - no issues
                (True, ""),  # fix command
            ],
        ):
            result = taplo_plugin.fix([str(test_file)], {})

    assert_that(result.success).is_true()
    assert_that(result.initial_issues_count).is_equal_to(0)
    assert_that(result.fixed_issues_count).is_equal_to(0)
    assert_that(result.remaining_issues_count).is_equal_to(0)


def test_fix_with_no_toml_files(
    taplo_plugin: TaploPlugin,
    tmp_path: Path,
) -> None:
    """Fix returns success when no TOML files found.

    Args:
        taplo_plugin: The TaploPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    non_toml_file = tmp_path / "test.txt"
    non_toml_file.write_text("Not a TOML file")

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        result = taplo_plugin.fix([str(non_toml_file)], {})

    assert_that(result.success).is_true()
    assert_that(result.output).is_not_none().contains("No .toml files")


def test_fix_fails_when_the_format_command_fails(
    taplo_plugin: TaploPlugin,
    tmp_path: Path,
) -> None:
    """A `taplo fmt` that could not write must fail the result.

    The run-level verify pass (#1743) replaced the post-fix re-lint, not the
    exit status of the mutation command. A write error on an already-clean
    file leaves nothing for a later CHECK to find, so a dropped failure would
    read as a clean run with exit code 0 and taplo's stderr thrown away.

    Args:
        taplo_plugin: The TaploPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    test_file = copy_sample(
        tmp_path,
        "tools",
        "config",
        "taplo",
        "taplo_clean.toml",
        dest_name="test.toml",
    )

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            taplo_plugin,
            "_run_subprocess",
            side_effect=[
                (True, ""),  # initial format check: clean
                (True, ""),  # initial lint check: clean
                (False, "error: failed to write test.toml"),  # fmt fails
            ],
        ):
            result = taplo_plugin.fix([str(test_file)], {})

    assert_that(result.success).is_false()
    assert_that(result.output).is_not_none().contains("failed to write test.toml")
    assert_that(result.execution_failed).is_true()
    assert_that(result.fixed_issues_count).is_none()


def test_check_finds_unformatted_file_when_taplo_drops_its_log_line(
    taplo_plugin: TaploPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fmt check asks for ``--diff`` and reads the file from its header (#3709).

    Taplo 0.10 can exit 1 without flushing the ERROR line that names the file,
    so the stdout patch is the only reliable report.

    Args:
        taplo_plugin: The TaploPlugin instance to test.
        tmp_path: Temporary directory path for test files.
        monkeypatch: Fixture restoring the working directory.
    """
    monkeypatch.chdir(tmp_path)
    Path("[c].toml").write_text("x=1\n")
    Path("c.toml").write_text("x=1\n")
    target = (tmp_path / "[c].toml").resolve()
    lost_log = (
        f"diff a/{target} b/{target}\n--- a/{target}\n+++ b/{target}\n"
        "@@ -0,1 +0,1 @@\n-x=1\n+x = 1\n"
        " INFO taplo:format_files:collect_files: found files total=1\n"
    )
    commands: list[list[str]] = []

    def fake_run(cmd: list[str], **_: object) -> tuple[bool, str]:
        commands.append(cmd)
        return (True, "") if "lint" in cmd else (False, lost_log)

    with patch.object(taplo_plugin, "_run_subprocess", side_effect=fake_run):
        result = taplo_plugin.check(["[c].toml"], {})

    assert_that(commands[1][-3:]).is_equal_to(["--check", "--diff", "[[]c].toml"])
    assert_that(
        [(Path(issue.file).name, issue.get_code()) for issue in result.issues or []],
    ).is_equal_to([("[c].toml", "format")])
    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_false()


def test_check_failure_without_findings_is_an_explained_execution_failure(
    taplo_plugin: TaploPlugin,
    tmp_path: Path,
) -> None:
    """A non-zero taplo exit that names no finding cannot pass as a verdict.

    It used to come back as ``success=False`` with no output, no issues and
    ``execution_failed=False`` (#3709).

    Args:
        taplo_plugin: The TaploPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    test_file = tmp_path / "a.toml"
    test_file.write_text("x=1\n")
    info_only = " INFO taplo:format_files:collect_files: found files total=1\n"

    with patch.object(
        taplo_plugin,
        "_run_subprocess",
        side_effect=[(True, ""), (False, info_only)],
    ):
        result = taplo_plugin.check([str(test_file)], {})

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.issues).is_empty()
    assert_that(result.output).contains(
        "taplo exited non-zero without reporting a finding",
        "found files total=1",
    )
    assert_that(taplo_plugin.incremental_checked).is_empty()
