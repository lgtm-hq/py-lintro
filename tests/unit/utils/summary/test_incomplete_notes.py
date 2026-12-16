"""The summary table reads incompleteness from structured fields (#3612).

The table used to call a result an execution failure when its output held
the word "timeout", "error processing" or "tool execution failed". It now
reads ``execution_failed``, ``timed_out`` and
:func:`~lintro.utils.result_reason.incomplete_reason`, and shows the reason
in the Notes column beside the tool's own notes and its suppression counts.
"""

from __future__ import annotations

from assertpy import assert_that

from lintro.enums.action import Action
from lintro.models.core.tool_result import ToolResult
from lintro.utils.summary_tables import print_summary_table
from lintro.utils.tool_metadata import ToolNote, with_tool_notes

_SUPPRESSIONS = {
    "suppressions": [
        {"id": "GHSA-1", "status": "expired"},
        {"id": "GHSA-2", "status": "stale"},
        {"id": "GHSA-3", "status": "active"},
    ],
}


def _row(
    action: Action,
    result: ToolResult,
) -> list[str]:
    """Render a one-tool summary table and return that tool's cells.

    Args:
        action: The action the table is for.
        result: The only result in the table.

    Returns:
        The stripped cells of the tool's row, after the tool name.
    """
    printed: list[str] = []

    def capture(text: str = "", **_: object) -> None:
        printed.append(text)

    print_summary_table(capture, action, [result])
    table = "\n".join(printed)
    # The header row comes first; the tool's row is the only other one.
    line = [row for row in table.splitlines() if row.startswith("|")][1]
    return [cell.strip() for cell in line.strip("|").split("|")][1:]


def test_a_passing_tool_whose_output_says_timeout_stays_pass() -> None:
    """Words in the output are not evidence of a failure."""
    result = ToolResult(
        name="ruff",
        success=True,
        issues_count=0,
        output="Checked 3 files; no timeout configured",
    )

    assert_that(_row(Action.CHECK, result)).is_equal_to(["✅ PASS", "0", ""])


def test_an_execution_failure_shows_its_reason_alone() -> None:
    """A failed run is FAIL | ERROR with the reason in Notes."""
    result = ToolResult(
        name="ruff",
        success=False,
        issues_count=0,
        output="ruff: error: invalid config\nmore detail",
        execution_failed=True,
    )

    assert_that(_row(Action.CHECK, result)).is_equal_to(
        ["❌ FAIL", "ERROR", "incomplete: ruff: error: invalid config"],
    )


def test_a_timeout_next_to_findings_keeps_the_count_and_notes_it() -> None:
    """A partial run with findings shows them and says it timed out."""
    result = ToolResult(
        name="ruff",
        success=False,
        issues_count=2,
        output="a.py:1: F401 unused import",
        timed_out=True,
        execution_failed=True,
    )

    assert_that(_row(Action.CHECK, result)).is_equal_to(
        ["❌ FAIL", "2", "incomplete: timed out"],
    )


def test_suppression_tool_and_incomplete_notes_show_together() -> None:
    """Suppression counts are appended to, not replaced by, other notes."""
    metadata = with_tool_notes(
        _SUPPRESSIONS,
        [ToolNote(summary="indirect dependencies not resolved", message="m")],
    )
    result = ToolResult(
        name="osv_scanner",
        success=False,
        issues_count=0,
        output="osv-scanner crashed",
        execution_failed=True,
        metadata=metadata,
    )

    assert_that(_row(Action.CHECK, result)[2]).is_equal_to(
        "1 expired, 1 stale suppression(s); "
        "indirect dependencies not resolved; "
        "incomplete: osv-scanner crashed",
    )


def test_a_complete_result_keeps_its_suppression_note_alone() -> None:
    """A complete result gets no incomplete note."""
    result = ToolResult(
        name="osv_scanner",
        success=True,
        issues_count=0,
        metadata=dict(_SUPPRESSIONS),
    )

    assert_that(_row(Action.CHECK, result)).is_equal_to(
        ["✅ PASS", "0", "1 expired, 1 stale suppression(s)"],
    )


def test_the_fix_table_notes_a_partly_parsed_report() -> None:
    """The FIX table's Notes column carries the incomplete reason too."""
    result = ToolResult(
        name="prettier",
        success=False,
        issues_count=0,
        parse_failures_count=2,
    )

    assert_that(_row(Action.FIX, result)[-1]).is_equal_to(
        "incomplete: 2 part(s) of prettier's output could not be parsed; "
        "its findings are partial",
    )


def test_the_fix_table_gives_the_reason_for_an_unknown_residual_once() -> None:
    """An unmeasured residual says why, without a second incomplete note."""
    result = ToolResult(
        name="prettier",
        success=False,
        issues_count=0,
        residual_unknown=True,
        residual_unknown_reason="verify check timed out",
    )

    assert_that(_row(Action.FIX, result)[-1]).is_equal_to(
        "residual unknown (verify check timed out)",
    )


def test_the_fix_table_keeps_the_residual_note_beside_unresolved_fixes() -> None:
    """Unresolved AI fixes do not hide that the residual is unknown."""
    result = ToolResult(
        name="prettier",
        success=False,
        issues_count=0,
        residual_unknown=True,
        residual_unknown_reason="verify failed",
        metadata={"unverified_count": 2},
    )

    assert_that(_row(Action.FIX, result)[-1]).is_equal_to(
        "2 unresolved; residual unknown (verify failed)",
    )


def test_the_fix_table_shows_suppression_and_tool_notes_with_the_reason() -> None:
    """The FIX table joins every note, as the CHECK table does."""
    result = ToolResult(
        name="osv_scanner",
        success=False,
        issues_count=0,
        parse_failures_count=1,
        metadata=with_tool_notes(
            _SUPPRESSIONS,
            [ToolNote(summary="tool note", message="a longer message")],
        ),
    )

    assert_that(_row(Action.FIX, result)[-1]).is_equal_to(
        "1 expired, 1 stale suppression(s); tool note; "
        "incomplete: 1 part(s) of osv_scanner's output could not be parsed; "
        "its findings are partial",
    )


def test_the_fix_table_cleans_and_caps_the_residual_reason() -> None:
    """A long reason carrying terminal escapes is quoted like other reasons."""
    result = ToolResult(
        name="prettier",
        success=False,
        issues_count=0,
        residual_unknown=True,
        residual_unknown_reason="\x1b[31mverify failed\x1b[0m " + "x" * 400,
    )

    note = _row(Action.FIX, result)[-1]

    assert_that(note).starts_with("residual unknown (verify failed ")
    assert_that(note).does_not_contain("\x1b[31m")
    assert_that(len(note)).is_less_than(200)
