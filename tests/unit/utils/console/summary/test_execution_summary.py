"""Unit tests for ThreadSafeConsoleLogger execution summary methods.

This module tests the execution summary functionality of ThreadSafeConsoleLogger,
including CHECK and FIX action handling. Counts are asserted by parsing the
rendered TOTALS table back out of the captured output rather than by inspecting
mock calls (#2315).
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.enums.action import Action
from lintro.utils.console.logger import ThreadSafeConsoleLogger
from tests.unit.tool_result_helpers import legacy_result
from tests.unit.utils.console.conftest import patch_tty_streams

if TYPE_CHECKING:
    from collections.abc import Callable

    from lintro.models.core.tool_result import ToolResult

# Braille block used by the decorative ASCII art (U+2800..U+28FF).
_BRAILLE_RE = re.compile(r"[\u2800-\u28ff]")

# One rendered totals row, e.g. "| Total Issues   | 8       |".
_TOTALS_ROW_RE = re.compile(r"^\|\s*(?P<metric>[^|]+?)\s*\|\s*(?P<count>\d+)\s*\|$")


def _totals_row(*, output: str) -> dict[str, int]:
    """Parse the rendered TOTALS table back into metric/count pairs.

    Args:
        output: Captured console output containing a totals table.

    Returns:
        A mapping of metric label to the count rendered beside it.
    """
    return {
        match.group("metric"): int(match.group("count"))
        for line in output.splitlines()
        if (match := _TOTALS_ROW_RE.match(line.strip()))
    }


# =============================================================================
# Execution Summary Tests - CHECK Action
# =============================================================================


@pytest.mark.usefixtures("labelled_ascii_art")
def test_execution_summary_check_no_issues(
    tool_result_factory: Callable[..., ToolResult],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A clean CHECK run reports zero issues and shows the success art.

    Args:
        tool_result_factory: Factory for creating ToolResult instances.
        monkeypatch: Pytest monkeypatch fixture.
    """
    stdout, _ = patch_tty_streams(monkeypatch=monkeypatch)
    logger = ThreadSafeConsoleLogger()
    results = [tool_result_factory(success=True, issues_count=0)]

    logger.print_execution_summary(Action.CHECK, results)

    out = stdout.getvalue()
    assert_that(out).contains("Total Issues")
    assert_that(out).contains("ART:success.txt")


@pytest.mark.parametrize("action", [Action.CHECK, Action.FIX])
@pytest.mark.usefixtures("labelled_ascii_art")
def test_execution_summary_counts_no_files_tools_as_not_run(
    tool_result_factory: Callable[..., ToolResult],
    monkeypatch: pytest.MonkeyPatch,
    action: Action,
) -> None:
    """A no-files tool is NOT RUN and counted apart from passes (#3579).

    The run is still a success: the exit code and the art do not change.

    Args:
        tool_result_factory: Factory for creating ToolResult instances.
        monkeypatch: Pytest monkeypatch fixture.
        action: The action performed.
    """
    stdout, _ = patch_tty_streams(monkeypatch=monkeypatch)
    logger = ThreadSafeConsoleLogger()
    results = [
        tool_result_factory(name="ruff", success=True, issues_count=0),
        tool_result_factory(name="prettier", success=True, no_files=True),
        tool_result_factory(name="yamllint", success=True, no_files=True),
    ]

    logger.print_execution_summary(action, results)

    out = stdout.getvalue()
    totals = _totals_row(output=out)
    assert_that(totals).contains_entry(
        {"Tools Passed": 1},
        {"Tools Not Run (no files)": 2},
    )
    assert_that(out).contains("NOT RUN", "ART:success.txt")


@pytest.mark.usefixtures("labelled_ascii_art")
def test_execution_summary_check_with_issues(
    tool_result_factory: Callable[..., ToolResult],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The aggregated total reaches both the totals table and the art choice.

    Two tools reporting 5 and 3 issues must render a summed total of 8, and
    the same non-zero total must select the failure art rather than the
    success art.

    Args:
        tool_result_factory: Factory for creating ToolResult instances.
        monkeypatch: Pytest monkeypatch fixture.
    """
    stdout, _ = patch_tty_streams(monkeypatch=monkeypatch)
    logger = ThreadSafeConsoleLogger()
    results = [
        tool_result_factory(success=True, issues_count=5),
        tool_result_factory(success=True, issues_count=3),
    ]

    logger.print_execution_summary(Action.CHECK, results)

    out = stdout.getvalue()
    assert_that(_totals_row(output=out)).contains_entry({"Total Issues": 8})
    assert_that(out).contains("ART:fail.txt")
    assert_that(out).does_not_contain("ART:success.txt")


@pytest.mark.usefixtures("labelled_ascii_art")
def test_execution_summary_check_failed_tool_shows_minimum_issues(
    tool_result_factory: Callable[..., ToolResult],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed tool reporting zero issues still shows the failure art.

    The counted total stays at zero, but the run must not look like a clean
    pass, so the art is selected as if there were at least one issue.

    Args:
        tool_result_factory: Factory for creating ToolResult instances.
        monkeypatch: Pytest monkeypatch fixture.
    """
    stdout, _ = patch_tty_streams(monkeypatch=monkeypatch)
    logger = ThreadSafeConsoleLogger()
    results = [tool_result_factory(success=False, issues_count=0)]

    logger.print_execution_summary(Action.CHECK, results)

    out = stdout.getvalue()
    assert_that(out).contains("ART:fail.txt")
    assert_that(out).does_not_contain("ART:success.txt")


@pytest.mark.parametrize(
    ("issue_counts", "expected_total"),
    [
        ([0], 0),
        ([5], 5),
        ([5, 3], 8),
        ([1, 2, 3, 4], 10),
        ([0, 0, 0], 0),
    ],
)
def test_execution_summary_check_issue_aggregation(
    tool_result_factory: Callable[..., ToolResult],
    issue_counts: list[int],
    expected_total: int,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The totals table reports the sum of every tool's issue count.

    Args:
        tool_result_factory: Factory for creating ToolResult instances.
        issue_counts: List of issue counts for each tool.
        expected_total: Expected total issues after aggregation.
        capsys: Pytest stdout/stderr capture fixture.
    """
    logger = ThreadSafeConsoleLogger()
    results = [
        tool_result_factory(success=True, issues_count=count) for count in issue_counts
    ]

    logger.print_execution_summary(Action.CHECK, results)

    assert_that(_totals_row(output=capsys.readouterr().out)).contains_entry(
        {"Total Issues": expected_total},
    )


# =============================================================================
# Execution Summary Tests - FIX Action
# =============================================================================


def test_execution_summary_fix_with_standardized_counts(
    tool_result_factory: Callable[..., ToolResult],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Standardized fix counts are reported verbatim, not re-parsed from output.

    Args:
        tool_result_factory: Factory for creating ToolResult instances.
        capsys: Pytest stdout/stderr capture fixture.
    """
    logger = ThreadSafeConsoleLogger()
    results = [
        tool_result_factory(
            success=True,
            fixed_issues_count=10,
            remaining_issues_count=2,
        ),
    ]

    logger.print_execution_summary(Action.FIX, results)

    rows = _totals_row(output=capsys.readouterr().out)
    assert_that(rows).contains_entry({"Net Resolved (Native)": 10})
    assert_that(rows).contains_entry({"Remaining Issues": 2})


def test_execution_summary_omits_an_unknown_residual_from_the_totals(
    tool_result_factory: Callable[..., ToolResult],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A residual nobody measured contributes to neither total (#1743).

    The guard matters because the fallback below it would otherwise fold the
    tool's ``issues_count`` into "net resolved" — reporting the pre-fix
    number as though the mutation phase had resolved it — while the remaining
    column stayed at zero. Only the measured tool is summed; the run still
    fails on the unknown tool's own ``success=False``.

    Args:
        tool_result_factory: Factory for creating ToolResult instances.
        capsys: Pytest stdout/stderr capture fixture.
    """
    logger = ThreadSafeConsoleLogger()
    results = [
        tool_result_factory(
            name="ruff",
            success=False,
            issues_count=2,
            fixed_issues_count=None,
            remaining_issues_count=None,
            residual_unknown=True,
            residual_unknown_reason="the verify check timed out",
        ),
        tool_result_factory(
            name="taplo",
            success=True,
            fixed_issues_count=3,
            remaining_issues_count=1,
        ),
    ]

    logger.print_execution_summary(Action.FIX, results)

    output = capsys.readouterr().out
    rows = _totals_row(output=output)
    assert_that(rows).contains_entry({"Net Resolved (Native)": 3})
    assert_that(rows).contains_entry({"Remaining Issues": 1})
    # And the table says what those numbers do not cover, so "Remaining
    # Issues 1" cannot be read as the whole run's measured residual.
    assert_that(rows).contains_entry({"Residual Unknown (tools)": 1})
    assert_that(output).contains("Residual unknown for 1 tool (ruff)")
    # The per-tool row above says "unknown" in both count columns and carries
    # the reason as its note, so the totals are not the only thing a reader
    # has to go on.
    assert_that(output).contains("unknown")
    assert_that(output).contains("residual unknown")


def test_execution_summary_fix_fallback_to_issues_count(
    tool_result_factory: Callable[..., ToolResult],
) -> None:
    """Verify print_execution_summary falls back when fixed_issues_count not provided.

    Legacy tools that don't provide fixed_issues_count should still have
    their issues_count used for the summary calculation.


    Args:
        tool_result_factory: Factory for creating ToolResult instances.
    """
    logger = ThreadSafeConsoleLogger()
    results = [
        tool_result_factory(
            success=True,
            issues_count=5,
            fixed_issues_count=None,
        ),
    ]

    with (
        patch.object(logger, "console_output"),
        patch.object(logger, "_print_summary_table"),
        patch.object(logger, "_print_ascii_art"),
    ):
        # Should not raise any exception
        logger.print_execution_summary(Action.FIX, results)


def test_execution_summary_fix_failed_tool_handled(
    tool_result_factory: Callable[..., ToolResult],
) -> None:
    """Verify print_execution_summary handles failed tools in fix action gracefully.

    Failed tools should not contribute to numeric totals to avoid misleading
    success metrics.


    Args:
        tool_result_factory: Factory for creating ToolResult instances.
    """
    logger = ThreadSafeConsoleLogger()
    results = [
        tool_result_factory(
            success=False,
            issues_count=0,
            remaining_issues_count=None,
        ),
    ]

    with (
        patch.object(logger, "console_output"),
        patch.object(logger, "_print_summary_table"),
        patch.object(logger, "_print_ascii_art"),
    ):
        # Should not raise and should handle sentinel values
        logger.print_execution_summary(Action.FIX, results)


def test_execution_summary_fix_ignores_prose_when_no_count_is_reported(
    tool_result_factory: Callable[..., ToolResult],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A remaining count is never read off a tool's prose output (#2607).

    Every mutator declares ``CHECK``, so the verify pass is the only source of
    residuals; a legacy result with no structured count contributes nothing
    to the remaining total, whatever its text says.

    Args:
        tool_result_factory: Factory for creating ToolResult instances.
        capsys: Pytest stdout/stderr capture fixture.
    """
    logger = ThreadSafeConsoleLogger()
    results = [
        tool_result_factory(
            success=True,
            output="5 remaining issues that cannot be auto-fixed",
            remaining_issues_count=None,
        ),
        tool_result_factory(
            success=True,
            output="Found 3 issues that cannot be auto-fixed",
            remaining_issues_count=None,
        ),
    ]

    logger.print_execution_summary(Action.FIX, results)

    assert_that(_totals_row(output=capsys.readouterr().out)).contains_entry(
        {"Remaining Issues": 0},
    )


# =============================================================================
# ASCII Art Gating - Buffer / TTY / Toggle
# =============================================================================


def test_art_never_enters_tracked_buffer_on_tty(
    tool_result_factory: Callable[..., ToolResult],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify braille art reaches the TTY but never the captured buffer.

    ``report.md`` and ``console.log`` are rendered from ``get_buffer()``. Art
    must be emitted via the untracked writer so those machine-facing artifacts
    stay free of the non-ASCII braille blob, even during an interactive run.

    Args:
        tool_result_factory: Factory for creating ToolResult instances.
        capsys: Pytest capture fixture for stdout/stderr.
    """
    logger = ThreadSafeConsoleLogger()
    results = [tool_result_factory(success=False, issues_count=3)]

    with patch(
        "lintro.utils.display_helpers.sys.stdout.isatty",
        return_value=True,
    ):
        logger.print_execution_summary(Action.CHECK, results)

    captured = capsys.readouterr()
    # Art is emitted to the terminal on a TTY...
    assert_that(bool(_BRAILLE_RE.search(captured.out))).is_true()
    # ...but must not leak into the tracked buffer backing report.md.
    assert_that(bool(_BRAILLE_RE.search(logger.get_buffer()))).is_false()


def test_art_suppressed_in_buffer_and_stdout_when_not_tty(
    tool_result_factory: Callable[..., ToolResult],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify no braille art on stdout or in the buffer when not a TTY.

    Args:
        tool_result_factory: Factory for creating ToolResult instances.
        capsys: Pytest capture fixture for stdout/stderr.
    """
    logger = ThreadSafeConsoleLogger()
    results = [tool_result_factory(success=False, issues_count=3)]

    with patch(
        "lintro.utils.display_helpers.sys.stdout.isatty",
        return_value=False,
    ):
        logger.print_execution_summary(Action.CHECK, results)

    captured = capsys.readouterr()
    assert_that(bool(_BRAILLE_RE.search(captured.out))).is_false()
    assert_that(bool(_BRAILLE_RE.search(logger.get_buffer()))).is_false()


def test_art_suppressed_when_art_disabled_even_on_tty(
    tool_result_factory: Callable[..., ToolResult],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify ``art_enabled=False`` suppresses art on an interactive TTY.

    Args:
        tool_result_factory: Factory for creating ToolResult instances.
        capsys: Pytest capture fixture for stdout/stderr.
    """
    logger = ThreadSafeConsoleLogger(art_enabled=False)
    results = [tool_result_factory(success=False, issues_count=3)]

    with patch(
        "lintro.utils.display_helpers.sys.stdout.isatty",
        return_value=True,
    ):
        logger.print_execution_summary(Action.CHECK, results)

    captured = capsys.readouterr()
    assert_that(bool(_BRAILLE_RE.search(captured.out))).is_false()
    assert_that(bool(_BRAILLE_RE.search(logger.get_buffer()))).is_false()


@pytest.mark.parametrize(
    ("fixed", "remaining", "expected_remaining"),
    [
        (10, 0, 0),
        (5, 3, 3),
        (0, 0, 0),
        (100, 10, 10),
    ],
)
def test_execution_summary_fix_various_counts(
    tool_result_factory: Callable[..., ToolResult],
    fixed: int,
    remaining: int,
    expected_remaining: int,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Each fixed/remaining combination reaches the totals table intact.

    Args:
        tool_result_factory: Factory for creating ToolResult instances.
        fixed: Number of fixed issues.
        remaining: Number of remaining issues.
        expected_remaining: Expected remaining issues total.
        capsys: Pytest stdout/stderr capture fixture.
    """
    logger = ThreadSafeConsoleLogger()
    results = [
        tool_result_factory(
            success=True,
            fixed_issues_count=fixed,
            remaining_issues_count=remaining,
        ),
    ]

    logger.print_execution_summary(Action.FIX, results)

    rows = _totals_row(output=capsys.readouterr().out)
    assert_that(rows).contains_entry({"Net Resolved (Native)": fixed})
    assert_that(rows).contains_entry({"Remaining Issues": expected_remaining})


def test_execution_summary_rejects_legacy_non_numeric_remaining_sentinel() -> None:
    """An untyped legacy sentinel cannot silently contribute zero to a summary."""
    result = legacy_result(name="legacy", remaining_issues_count="N/A")
    logger = ThreadSafeConsoleLogger(art_enabled=False)
    assert_that(logger.print_execution_summary).raises(ValueError).when_called_with(
        Action.FIX,
        [result],
    )
