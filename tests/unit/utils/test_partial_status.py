"""A tool that says it could not check everything is PARTIAL (#3989)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click
import pytest
from assertpy import assert_that

from lintro.ai.review.lint_report_entry import report_tool_result
from lintro.enums.action import Action
from lintro.enums.output_format import OutputFormat
from lintro.enums.tool_run_status import ToolRunStatus
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.base_issue import BaseIssue
from lintro.utils.execution.exit_codes import determine_exit_code
from lintro.utils.findings import tool_summary_from_result
from lintro.utils.json_output import serialize_tool_result
from lintro.utils.output.file_writer import write_output_file
from lintro.utils.result_formatters import print_tool_result
from lintro.utils.summary_tables import count_tool_statuses, print_summary_table
from lintro.utils.tool_metadata import ToolDiagnostic, with_tool_diagnostics

_GAP = ToolDiagnostic(type="Timeout", message="gave up", path="a.py", line=3)


def _result(**fields: Any) -> ToolResult:
    """Build the result of an invented tool that named one gap.

    Args:
        **fields: Fields that differ.

    Returns:
        The result.
    """
    base: dict[str, Any] = {
        "name": "ruff",
        "success": True,
        "issues_count": 0,
        "partial_coverage": True,
        "metadata": with_tool_diagnostics({}, [_GAP]),
    }
    return ToolResult(**(base | fields))


@pytest.mark.parametrize(
    ("fields", "label", "status", "is_marked", "exit_code"),
    [
        ({}, "PARTIAL", "partial", True, 0),
        (
            {
                "success": False,
                "issues_count": 1,
                "issues": [BaseIssue(file="a.py", line=1, message="bad")],
            },
            "FAIL",
            "failed",
            True,
            1,
        ),
        ({"metadata": {}}, "PASS", "ok", False, 0),
        ({"partial_coverage": False}, "PASS", "ok", False, 0),
        (
            {"success": False, "execution_failed": True, "output": "crashed"},
            "FAIL",
            "failed",
            False,
            1,
        ),
    ],
    ids=["clean", "findings", "no-named-gap", "whole", "crashed"],
)
def test_partial_is_shown_only_for_a_gap_the_tool_named(
    fields: dict[str, Any],
    label: str,
    status: str,
    is_marked: bool,
    exit_code: int,
) -> None:
    """Findings and failures decide the verdict as before, whatever the gap.

    Args:
        fields: Fields of the result that differ from a clean one with a gap.
        label: Expected label in the table.
        status: Expected JSON status.
        is_marked: Whether JSON says that the coverage is partial.
        exit_code: Expected exit code of the run.
    """
    result = _result(**fields)
    lines: list[str] = []
    print_summary_table(lambda text: lines.append(text), Action.CHECK, [result])
    data = serialize_tool_result(result, action=Action.CHECK)
    counts = count_tool_statuses([result], Action.CHECK)

    assert_that("\n".join(lines)).contains(f" {label} ")
    assert_that(data["status"]).is_equal_to(status)
    assert_that(data.get("partial_coverage", False)).is_equal_to(is_marked)
    assert_that((counts.passed, counts.partial)).is_equal_to(
        (int(label == "PASS"), int(label == "PARTIAL")),
    )
    assert_that(
        determine_exit_code(Action.CHECK, [result], result.issues_count, 0),
    ).is_equal_to(exit_code)


def test_a_saved_partial_result_is_read_back_unchanged() -> None:
    """The review's lint report reader keeps the status and the gap."""
    data = serialize_tool_result(_result(), action=Action.CHECK)

    rebuilt = report_tool_result(data, name="ruff", issues=[])
    again = serialize_tool_result(rebuilt, action=Action.CHECK)

    keys = ("status", "success", "partial_coverage", "diagnostics")
    assert_that([again[key] for key in keys]).is_equal_to([data[key] for key in keys])


@pytest.mark.parametrize("output_format", OutputFormat)
def test_every_report_names_the_gap(
    tmp_path: Path,
    output_format: OutputFormat,
) -> None:
    """No report calls a partial result clean.

    Args:
        tmp_path: Directory for the report.
        output_format: Format of the report.
    """
    report = tmp_path / "report"
    write_output_file(
        output_path=str(report),
        output_format=output_format,
        all_results=[_result()],
        action=Action.CHECK,
        total_issues=0,
        total_fixed=0,
    )

    text = report.read_text(encoding="utf-8")
    assert_that(text).contains("a.py")
    assert_that(text).does_not_contain("No issues found")


def test_the_mcp_summary_and_the_console_name_the_gap(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An agent and a person both see that something was left out.

    Args:
        capsys: Pytest capture fixture.
    """
    summary = tool_summary_from_result(result=_result(), action=Action.CHECK)
    print_tool_result(
        console_output_func=lambda text, **_: click.echo(text),
        success_func=lambda message, **_: click.echo(message),
        tool_name="ruff",
        output="",
        issues_count=0,
        success=True,
        result=_result(),
    )
    printed = capsys.readouterr().out

    assert_that(summary.status).is_equal_to(ToolRunStatus.PARTIAL)
    assert_that(printed).contains("ruff could not check everything.", "a.py:3")
    assert_that(printed).does_not_contain("No issues found")


def test_what_a_format_run_left_over_is_never_called_partial() -> None:
    """A finding outranks the gap in the table, as it does in JSON."""
    result = _result(issues_count=1, issues=[BaseIssue(file="a.py", line=1)])
    counts = count_tool_statuses([result], Action.FIX)

    assert_that((counts.passed, counts.partial)).is_equal_to((1, 0))
