"""Unit tests for print_summary_table in summary_tables module.

Tests cover:
- print_summary_table for CHECK, FIX, and TEST actions
- Multiple tools display
- Edge cases including empty results and unknown tools
- Module constants and their usage
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from assertpy import assert_that

from lintro.enums.action import Action
from lintro.models.core.tool_outcome import matched_no_files
from lintro.models.core.tool_result import ToolResult
from lintro.tools.pytest.pytest_error_handler import PytestErrorHandler
from lintro.utils.summary_tables import (
    DEFAULT_REMAINING_COUNT,
    NO_FILES_NOTE,
    print_summary_table,
)

if TYPE_CHECKING:
    from collections.abc import Callable


# =============================================================================
# Tests for print_summary_table with CHECK action
# =============================================================================


def test_check_success_no_issues(
    console_capture: tuple[Callable[[str], None], list[str]],
    tool_result_factory: Callable[..., ToolResult],
) -> None:
    """Display passing check with no issues shows PASS status and tool name.

    Args:
        console_capture: Mock console output capture.
        tool_result_factory: Factory for creating ToolResult instances.
    """
    capture, output = console_capture
    result = tool_result_factory(name="ruff", success=True, issues_count=0)

    print_summary_table(capture, Action.CHECK, [result])

    combined = "".join(output)
    assert_that(combined).contains("ruff")
    assert_that(combined).contains("PASS")


def test_check_with_issues(
    console_capture: tuple[Callable[[str], None], list[str]],
    tool_result_factory: Callable[..., ToolResult],
) -> None:
    """Display failing check with issues shows FAIL status and issue count.

    Args:
        console_capture: Mock console output capture.
        tool_result_factory: Factory for creating ToolResult instances.
    """
    capture, output = console_capture
    result = tool_result_factory(name="ruff", success=True, issues_count=5)

    print_summary_table(capture, Action.CHECK, [result])

    combined = "".join(output)
    assert_that(combined).contains("ruff")
    assert_that(combined).contains("FAIL")
    assert_that(combined).contains("5")


def test_check_execution_failure(
    console_capture: tuple[Callable[[str], None], list[str]],
    tool_result_factory: Callable[..., ToolResult],
) -> None:
    """Display check with execution failure shows FAIL status.

    Args:
        console_capture: Mock console output capture.
        tool_result_factory: Factory for creating ToolResult instances.
    """
    capture, output = console_capture
    result = tool_result_factory(
        name="ruff",
        success=False,
        issues_count=0,
        output="timeout occurred",
    )

    print_summary_table(capture, Action.CHECK, [result])

    combined = "".join(output)
    assert_that(combined).contains("FAIL")


def test_check_skipped_tool(
    console_capture: tuple[Callable[[str], None], list[str]],
    tool_result_factory: Callable[..., ToolResult],
) -> None:
    """Display skipped status for version check failures.

    Args:
        console_capture: Mock console output capture.
        tool_result_factory: Factory for creating ToolResult instances.
    """
    capture, output = console_capture
    result = tool_result_factory(
        name="ruff",
        success=True,
        issues_count=0,
        output="Skipping ruff: version check failed",
        skipped=True,
        skip_reason="version check failed",
    )

    print_summary_table(capture, Action.CHECK, [result])

    combined = "".join(output)
    assert_that(combined).contains("SKIP")


# =============================================================================
# Tests for print_summary_table with FIX action
# =============================================================================


def test_fix_with_fixed_count(
    console_capture: tuple[Callable[[str], None], list[str]],
    tool_result_factory: Callable[..., ToolResult],
) -> None:
    """Display fixed count and remaining for fix action with columns present.

    Args:
        console_capture: Mock console output capture.
        tool_result_factory: Factory for creating ToolResult instances.
    """
    capture, output = console_capture
    result = tool_result_factory(
        name="black",
        success=True,
        issues_count=0,
        fixed_issues_count=3,
        remaining_issues_count=0,
    )

    print_summary_table(capture, Action.FIX, [result])

    combined = "".join(output)
    assert_that(combined).contains("black")
    assert_that(combined).contains("PASS")
    assert_that(combined).contains("Net Resolved")
    assert_that(combined).contains("AI-Applied")
    assert_that(combined).contains("AI-Resolved")
    assert_that(combined).contains("Remaining")


def test_fix_with_remaining_issues(
    console_capture: tuple[Callable[[str], None], list[str]],
    tool_result_factory: Callable[..., ToolResult],
) -> None:
    """Display remaining issues for fix action when some issues cannot be fixed.

    Args:
        console_capture: Mock console output capture.
        tool_result_factory: Factory for creating ToolResult instances.
    """
    capture, output = console_capture
    result = tool_result_factory(
        name="black",
        success=True,
        issues_count=0,
        fixed_issues_count=5,
        remaining_issues_count=2,
    )

    print_summary_table(capture, Action.FIX, [result])

    combined = "".join(output)
    assert_that(combined).contains("black")


def test_fix_no_files_is_not_run(
    console_capture: tuple[Callable[[str], None], list[str]],
    tool_result_factory: Callable[..., ToolResult],
) -> None:
    """A fix run that matched no files reads NOT RUN, not PASS or SKIP (#3579).

    The tool checked no file, so it gave no verdict; it was not skipped either.

    Args:
        console_capture: Mock console output capture.
        tool_result_factory: Factory for creating ToolResult instances.
    """
    capture, output = console_capture
    result = tool_result_factory(
        name="black",
        success=True,
        issues_count=0,
        output="No files to format",
        no_files=True,
    )

    print_summary_table(capture, Action.FIX, [result])

    combined = "".join(output)
    assert_that(combined).contains("NOT RUN", NO_FILES_NOTE)
    assert_that(combined).does_not_contain("PASS").does_not_contain("SKIP")


def test_fix_never_reads_a_remaining_count_off_prose_output(
    console_capture: tuple[Callable[[str], None], list[str]],
    tool_result_factory: Callable[..., ToolResult],
) -> None:
    """The prose fallback is retired: residuals come from the verify pass (#2607).

    A legacy result with no structured count shows 0 when it succeeded and
    "?" when it failed; the number in its own text is never consulted.

    Args:
        console_capture: Mock console output capture.
        tool_result_factory: Factory for creating ToolResult instances.
    """
    capture, output = console_capture
    succeeded = tool_result_factory(
        name="black",
        success=True,
        issues_count=3,
        output="Found 2 issue(s) that cannot be auto-fixed",
    )
    print_summary_table(capture, Action.FIX, [succeeded])
    combined = "".join(output)
    assert_that(combined).contains("black")
    assert_that(combined).does_not_contain("?")

    output.clear()
    failed = tool_result_factory(
        name="black",
        success=False,
        issues_count=3,
        output="Found 2 issue(s) that cannot be auto-fixed",
    )
    print_summary_table(capture, Action.FIX, [failed])
    combined = "".join(output)
    assert_that(combined).contains("?")


def test_fix_shows_ai_fixed_count_from_metadata(
    console_capture: tuple[Callable[[str], None], list[str]],
    tool_result_factory: Callable[..., ToolResult],
) -> None:
    """Display AI columns when AI metadata provides per-tool counts.

    Args:
        console_capture: Mock console output capture.
        tool_result_factory: Factory for creating ToolResult instances.
    """
    capture, output = console_capture
    result = tool_result_factory(
        name="ruff",
        success=False,
        fixed_issues_count=6,
        remaining_issues_count=5,
    )
    result = replace(
        result,
        metadata={
            "applied_count": 4,
            "verified_count": 3,
            "unverified_count": 1,
        },
    )

    print_summary_table(capture, Action.FIX, [result])

    combined = "".join(output)
    assert_that(combined).contains("AI-Applied")
    assert_that(combined).contains("AI-Resolved")
    assert_that(combined).contains("4")
    assert_that(combined).contains("3")
    assert_that(combined).contains("1 unresolved")


# =============================================================================
# Tests for print_summary_table with TEST action
# =============================================================================


def test_pytest_with_summary(
    console_capture: tuple[Callable[[str], None], list[str]],
    tool_result_factory: Callable[..., ToolResult],
) -> None:
    """Display pytest summary with detailed metrics including all columns.

    Args:
        console_capture: Mock console output capture.
        tool_result_factory: Factory for creating ToolResult instances.
    """
    capture, output = console_capture
    result = tool_result_factory(
        name="pytest",
        success=True,
        issues_count=0,
        pytest_summary={
            "passed": 10,
            "failed": 2,
            "skipped": 1,
            "duration": 1.5,
            "total": 13,
        },
    )

    print_summary_table(capture, Action.TEST, [result])

    combined = "".join(output)
    assert_that(combined).contains("pytest")
    assert_that(combined).contains("Passed")
    assert_that(combined).contains("Failed")
    assert_that(combined).contains("Skipped")
    assert_that(combined).contains("Duration")


@pytest.mark.parametrize(
    "state",
    [
        {"pytest_summary": {"passed": 1, "total": 1, "duration": 0.1}},
        {"skipped": True, "skip_reason": "why"},
        {"timed_out": True, "success": False, "output": "why"},
        {"inspected_files": False, "output": "why"},
    ],
    ids=["ran", "skipped", "timed-out", "not-run"],
)
def test_every_row_of_the_test_table_has_all_columns(
    console_capture: tuple[Callable[[str], None], list[str]],
    tool_result_factory: Callable[..., ToolResult],
    state: dict[str, object],
) -> None:
    """A note is always under Notes, whatever happened to the run (#3997).

    Args:
        console_capture: Mock console output capture.
        tool_result_factory: Factory for creating ToolResult instances.
        state: Fields of the pytest result.
    """
    capture, output = console_capture
    fields = {"name": "pytest", "success": True, "issues_count": 0, **state}

    print_summary_table(capture, Action.TEST, [tool_result_factory(**fields)])

    header, row = (
        [cell.strip() for cell in line.strip("|").split("|")]
        for line in "\n".join(output).splitlines()
        if line.startswith("|")
    )
    assert_that(header[-1]).is_equal_to("Notes")
    assert_that(row).is_length(len(header))
    if "pytest_summary" not in state:
        assert_that(row[2:-1]).is_equal_to(["-"] * (len(header) - 3))
        assert_that(row[-1]).is_not_equal_to("-")


def test_timed_out_pytest_run_says_why(
    console_capture: tuple[Callable[[str], None], list[str]],
) -> None:
    """A pytest run without counts names the timeout beside FAIL (#3975).

    Args:
        console_capture: Mock console output capture.
    """
    capture, output = console_capture
    result = PytestErrorHandler().handle_timeout_error(300, ["pytest"])

    print_summary_table(capture, Action.TEST, [result])

    assert_that("".join(output)).contains("FAIL", "incomplete: timed out")


def test_non_pytest_test_tool(
    console_capture: tuple[Callable[[str], None], list[str]],
    tool_result_factory: Callable[..., ToolResult],
) -> None:
    """Display basic pass/fail for non-pytest tools in test action.

    Tool names with underscores are displayed with hyphens for consistency.

    Args:
        console_capture: Mock console output capture.
        tool_result_factory: Factory for creating ToolResult instances.
    """
    capture, output = console_capture
    result = tool_result_factory(
        name="other_test_runner",
        success=True,
        issues_count=0,
    )

    print_summary_table(capture, Action.TEST, [result])

    combined = "".join(output)
    # Underscores are converted to hyphens for display
    assert_that(combined).contains("other-test-runner")
    assert_that(combined).does_not_contain(
        "other_test_runner",
    )  # original with underscore
    assert_that(combined).contains("PASS")


# =============================================================================
# Tests for print_summary_table with multiple tools
# =============================================================================


def test_multiple_tools_displayed(
    console_capture: tuple[Callable[[str], None], list[str]],
    tool_result_factory: Callable[..., ToolResult],
) -> None:
    """Display all tools in the summary table when multiple tools are run.

    Args:
        console_capture: Mock console output capture.
        tool_result_factory: Factory for creating ToolResult instances.
    """
    capture, output = console_capture
    results = [
        tool_result_factory(name="ruff", success=True, issues_count=0),
        tool_result_factory(name="black", success=True, issues_count=2),
        tool_result_factory(name="mypy", success=False, issues_count=5),
    ]

    print_summary_table(capture, Action.CHECK, results)

    combined = "".join(output)
    assert_that(combined).contains("ruff")
    assert_that(combined).contains("black")
    assert_that(combined).contains("mypy")


def test_tools_sorted_alphabetically(
    console_capture: tuple[Callable[[str], None], list[str]],
    tool_result_factory: Callable[..., ToolResult],
) -> None:
    """Display tools in alphabetical order regardless of input order.

    Args:
        console_capture: Mock console output capture.
        tool_result_factory: Factory for creating ToolResult instances.
    """
    capture, output = console_capture
    # Input in non-alphabetical order: ruff, bandit, clippy
    results = [
        tool_result_factory(name="ruff", success=True, issues_count=0),
        tool_result_factory(name="bandit", success=True, issues_count=0),
        tool_result_factory(name="clippy", success=True, issues_count=0),
    ]

    print_summary_table(capture, Action.CHECK, results)

    combined = "".join(output)
    # Verify alphabetical order: bandit < clippy < ruff
    bandit_pos = combined.find("bandit")
    clippy_pos = combined.find("clippy")
    ruff_pos = combined.find("ruff")

    assert_that(bandit_pos).is_less_than(clippy_pos)
    assert_that(clippy_pos).is_less_than(ruff_pos)


# =============================================================================
# Tests for edge cases in print_summary_table
# =============================================================================


def test_empty_results_list(
    console_capture: tuple[Callable[[str], None], list[str]],
) -> None:
    """Handle empty results list gracefully by still producing output.

    Args:
        console_capture: Mock console output capture.
    """
    capture, output = console_capture

    print_summary_table(capture, Action.CHECK, [])

    # Should output something (table headers even if empty)
    assert_that(output).is_not_empty()


def test_unknown_tool_name(
    console_capture: tuple[Callable[[str], None], list[str]],
    tool_result_factory: Callable[..., ToolResult],
) -> None:
    """Handle unknown tool name gracefully with underscore-to-hyphen conversion.

    Tool names with underscores are displayed with hyphens for consistency
    with actual CLI tool naming conventions.

    Args:
        console_capture: Mock console output capture.
        tool_result_factory: Factory for creating ToolResult instances.
    """
    capture, output = console_capture
    result = tool_result_factory(
        name="unknown_tool_xyz",
        success=True,
        issues_count=0,
    )

    print_summary_table(capture, Action.CHECK, [result])

    combined = "".join(output)
    # Underscores are converted to hyphens for display
    assert_that(combined).contains("unknown-tool-xyz")
    assert_that(combined).does_not_contain(
        "unknown_tool_xyz",
    )  # original with underscore


# =============================================================================
# Tests for module constants
# =============================================================================


def test_default_remaining_count_is_question_mark() -> None:
    """Verify DEFAULT_REMAINING_COUNT is the expected sentinel value."""
    assert_that(DEFAULT_REMAINING_COUNT).is_equal_to("?")
    assert_that(DEFAULT_REMAINING_COUNT).is_instance_of(str)


def test_default_remaining_count_used_in_fix_output(
    console_capture: tuple[Callable[[str], None], list[str]],
    tool_result_factory: Callable[..., ToolResult],
) -> None:
    """Verify DEFAULT_REMAINING_COUNT is used when remaining count is unknown.

    When a tool fails but the remaining issue count cannot be determined,
    the constant should appear in the output as a fallback indicator.

    Args:
        console_capture: Mock console output capture.
        tool_result_factory: Factory for creating ToolResult instances.
    """
    capture, output = console_capture
    result = tool_result_factory(
        name="ruff",
        success=False,
        issues_count=0,
        output="some remaining issues exist",
        remaining_issues_count=None,
        fixed_issues_count=None,
    )

    print_summary_table(capture, Action.FIX, [result])

    combined = "".join(output)
    # The "?" should appear in the remaining column when count is unknown
    assert_that(combined).contains(DEFAULT_REMAINING_COUNT)


# =============================================================================
# Tests for the no-files note (issue #1678)
# =============================================================================


def test_check_with_no_files_is_not_run(
    console_capture: tuple[Callable[[str], None], list[str]],
    tool_result_factory: Callable[..., ToolResult],
) -> None:
    """A check over zero files is NOT RUN, so it is not read as a clean scan.

    Args:
        console_capture: Mock console output capture.
        tool_result_factory: Factory for creating ToolResult instances.
    """
    capture, output = console_capture
    result = tool_result_factory(
        name="prettier",
        success=True,
        issues_count=0,
        output="No .md files found to check.",
        no_files=True,
    )

    print_summary_table(capture, Action.CHECK, [result])

    combined = "".join(output)
    assert_that(combined).contains("NOT RUN", NO_FILES_NOTE)
    assert_that(combined).does_not_contain("PASS")


def test_check_pass_over_real_files_has_no_note(
    console_capture: tuple[Callable[[str], None], list[str]],
    tool_result_factory: Callable[..., ToolResult],
) -> None:
    """A genuine clean scan is not annotated with the no-files note.

    Args:
        console_capture: Mock console output capture.
        tool_result_factory: Factory for creating ToolResult instances.
    """
    capture, output = console_capture
    result = tool_result_factory(
        name="prettier",
        success=True,
        issues_count=0,
        output=None,
    )

    print_summary_table(capture, Action.CHECK, [result])

    combined = "".join(output)
    assert_that(combined).contains("PASS")
    assert_that(combined).does_not_contain(NO_FILES_NOTE)


@pytest.mark.parametrize(
    "message",
    [
        "No .md files found to check.",
        "No .md files found to check",
        "No files to check.",
        "No files to fix.",
        "No files to format",
        "No Astro files to check.",
        "No TOML files to format.",
        "No Go files found to fix.",
        "No .py/.pyi files found",
        "No {file_type} found to check.",
    ],
    ids=[
        "found_to_check_period",
        "found_to_check_no_period",
        "files_to_check",
        "files_to_fix",
        "files_to_format_no_period",
        "typed_files_to_check",
        "typed_files_to_format",
        "found_to_fix",
        "files_found_no_period",
        "templated",
    ],
)
def test_matched_no_files_does_not_infer_discovery_from_text(message: str) -> None:
    """A legacy message alone is not evidence of empty discovery.

    Args:
        message: A framework "nothing to do" message.
    """
    result = ToolResult(output=message)
    assert_that(matched_no_files(result)).is_false()


@pytest.mark.parametrize(
    "message",
    [
        "No issues found.",
        "No issues found",
        "No configuration found",
        "No fixes needed.",
        "Found 3 issues",
        "",
        None,
    ],
    ids=[
        "ran_clean_period",
        "ran_clean",
        "no_config",
        "no_fixes_needed",
        "has_issues",
        "empty",
        "none",
    ],
)
def test_matched_no_files_ignores_ran_messages(message: str | None) -> None:
    """A tool that actually ran is never mistaken for a zero-file run.

    Args:
        message: A message that must not be treated as a no-files result.
    """
    result = ToolResult(output=message, inspected_files=True)
    assert_that(matched_no_files(result)).is_false()


def test_matched_no_files_prefers_the_structured_flag() -> None:
    """Only structured inspection and discovery flags establish empty discovery.

    ``prepare_execution`` and the tool definitions that build their own
    "nothing was examined" result stamp ``no_files=True`` (#1743). Both a
    flagged result with a message and one without any message render the note.
    """
    flagged = ToolResult(
        name="clippy",
        success=True,
        output="No Cargo.toml found; skipping clippy.",
        issues_count=0,
        no_files=True,
        inspected_files=False,
    )
    assert_that(matched_no_files(ToolResult(output=flagged.output))).is_false()
    assert_that(matched_no_files(flagged)).is_true()

    silent = ToolResult(
        name="typos",
        success=True,
        issues_count=0,
        no_files=True,
        inspected_files=False,
    )
    assert_that(matched_no_files(silent)).is_true()

    ran = ToolResult(
        name="ruff",
        success=True,
        output="No issues found",
        issues_count=0,
    )
    assert_that(matched_no_files(ran)).is_false()


def test_no_files_note_renders_from_the_flag_alone(
    console_capture: tuple[Callable[[str], None], list[str]],
) -> None:
    """A flagged result gets the note even when its message is unrecognised.

    Args:
        console_capture: Mock console output capture.
    """
    capture, output = console_capture
    result = ToolResult(
        name="clippy",
        success=True,
        output="No Cargo.toml found; skipping clippy.",
        issues_count=0,
        no_files=True,
        inspected_files=False,
    )

    print_summary_table(capture, Action.CHECK, [result])

    assert_that("".join(output)).contains(NO_FILES_NOTE)
