"""What NOT RUN covers, and what wins over it, in every report (#3579).

NOT RUN means a tool gave a verdict about no file. Two outcomes qualify: its
file discovery matched nothing, or it declined after discovery and says it
inspected no file (import-linter without configuration). Incomplete evidence
wins over both: a file-less result that also carries a parse failure is
reported as incomplete, never as NOT RUN. A result whose coverage is unknown
(``inspected_files`` left as None by a legacy plugin) stays a pass.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.enums.action import Action
from lintro.enums.output_format import OutputFormat
from lintro.enums.tool_result_status import ToolResultStatus
from lintro.enums.tool_run_status import ToolRunStatus
from lintro.models.core.tool_outcome import Checked, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.base_issue import BaseIssue
from lintro.utils.findings import tool_summary_from_result
from lintro.utils.json_output import (
    create_json_output,
    serialize_tool_result,
    status_for_tool_result,
)
from lintro.utils.output.file_writer import (
    render_csv_report,
    render_markdown_report,
    write_output_file,
)
from lintro.utils.output.sarif import execution_notifications
from lintro.utils.result_reason import not_run_reason
from lintro.utils.summary_tables import (
    ToolStatusCounts,
    count_tool_statuses,
    print_summary_table,
)

_DECLINE = "No import-linter configuration found; skipping."
_INCOMPLETE = "demo could not complete its check; findings are incomplete."


@pytest.fixture
def declined_result() -> ToolResult:
    """Return import-linter's result when the project has no contracts.

    Returns:
        A successful run that says it inspected no file.
    """
    return ToolResult.from_outcome(
        ToolOutcome(execution=Checked(success=True, inspected_files=False)),
        name="import_linter",
        output=_DECLINE,
    )


@pytest.fixture
def incomplete_no_files_result() -> ToolResult:
    """Return a file-less result that also reports a parse failure.

    Returns:
        A result the model accepts with both pieces of evidence.
    """
    return ToolResult(
        name="demo",
        success=True,
        no_files=True,
        parse_failures_count=1,
    )


def _console(results: list[ToolResult], action: Action = Action.CHECK) -> str:
    """Render the console summary table.

    Args:
        results: Tool results to render.
        action: The action performed.

    Returns:
        The rendered table text.
    """
    lines: list[str] = []
    print_summary_table(lambda text="": lines.append(text), action, results)
    return "\n".join(lines)


def test_incomplete_evidence_wins_over_no_files_in_every_report(
    incomplete_no_files_result: ToolResult,
) -> None:
    """A parse failure on a file-less result is reported as incomplete.

    Markdown, CSV and SARIF say the check could not complete; SARIF keeps a
    warning, MCP keeps ``errored``, JSON keeps ``incomplete`` and never says
    ``not_run``, and the console does not count it as passed or not run.

    Args:
        incomplete_no_files_result: The contradictory result.
    """
    result = incomplete_no_files_result

    markdown = render_markdown_report([result], Action.CHECK)
    rows = list(csv.DictReader(io.StringIO(render_csv_report([result]))))
    notification = execution_notifications([result])[0]
    serialized = serialize_tool_result(result, action=Action.CHECK)
    summary = tool_summary_from_result(result=result, action=Action.CHECK)
    counts = count_tool_statuses([result], Action.CHECK)
    table = _console([result])

    assert_that(not_run_reason(result)).is_none()
    assert_that(markdown).contains(_INCOMPLETE)
    assert_that(markdown).does_not_contain("did not run").does_not_contain("not run (")
    assert_that(rows[0]["notes"]).starts_with(_INCOMPLETE)
    assert_that(notification["level"]).is_equal_to("warning")
    assert_that(notification["message"]["text"]).starts_with(_INCOMPLETE)
    assert_that(serialized["status"]).is_not_equal_to(ToolResultStatus.NOT_RUN)
    assert_that(serialized).contains_entry({"incomplete": True})
    assert_that(serialized).does_not_contain_key("not_run_reason")
    assert_that(summary.status).is_equal_to(ToolRunStatus.ERRORED)
    assert_that(summary.verdict_gap).contains_entry(
        {"incomplete": True},
        {"no_files": True},
    )
    assert_that(counts).is_equal_to(ToolStatusCounts(passed=0, not_run=0))
    assert_that(table).contains("incomplete", "no files matched")
    assert_that(table).does_not_contain("NOT RUN")


@pytest.mark.parametrize("action", [Action.CHECK, Action.FIX, Action.TEST])
def test_console_shows_a_decline_as_not_run_with_its_reason(
    declined_result: ToolResult,
    action: Action,
) -> None:
    """A decline is NOT RUN with the tool's reason, never PASS.

    Args:
        declined_result: import-linter's decline.
        action: The action performed.
    """
    row = next(
        line
        for line in _console([declined_result], action).splitlines()
        if " import-linter " in line
    )

    assert_that(row).contains("NOT RUN", _DECLINE)
    assert_that(row).does_not_contain("PASS").does_not_contain("no files matched")


def test_totals_leave_declines_out_of_passed(declined_result: ToolResult) -> None:
    """Only the tool that checked files is counted as passed.

    Mirrors ``lintro check . --tools ruff,import-linter,yamllint`` in a clean
    Python-only directory: ruff checked a file, import-linter declined and
    yamllint matched nothing.

    Args:
        declined_result: import-linter's decline.
    """
    ruff = ToolResult(name="ruff", success=True, inspected_files=True)
    yamllint = ToolResult(name="yamllint", success=True, no_files=True)

    counts = count_tool_statuses([ruff, declined_result, yamllint], Action.CHECK)

    assert_that(counts).is_equal_to(ToolStatusCounts(passed=1, not_run=2))


def test_json_and_mcp_report_a_decline_as_not_run(
    declined_result: ToolResult,
) -> None:
    """JSON and MCP say ``not_run`` with the reason, and no ``no_files``.

    Args:
        declined_result: import-linter's decline.
    """
    serialized = serialize_tool_result(declined_result, action=Action.CHECK)
    entry = tool_summary_from_result(
        result=declined_result,
        action=Action.CHECK,
    ).to_dict()
    document = create_json_output(
        action=Action.CHECK,
        results=[declined_result],
        total_issues=0,
        total_fixed=0,
        total_remaining=0,
        exit_code=0,
    )

    assert_that(status_for_tool_result(declined_result)).is_equal_to(
        ToolResultStatus.NOT_RUN,
    )
    assert_that(serialized).contains_entry(
        {"status": "not_run"},
        {"not_run_reason": _DECLINE},
        {"success": True},
    )
    assert_that(entry).contains_entry(
        {"status": "not_run"},
        {"not_run_reason": _DECLINE},
    )
    assert_that(entry).does_not_contain_key("no_files")
    assert_that(document["summary"]["not_run_tools"]).is_equal_to(["import_linter"])


@pytest.mark.parametrize(
    "output_format",
    [
        OutputFormat.MARKDOWN,
        OutputFormat.CSV,
        OutputFormat.HTML,
        OutputFormat.PLAIN,
        OutputFormat.SARIF,
        OutputFormat.JSON,
    ],
)
def test_every_report_names_the_decline(
    tmp_path: Path,
    declined_result: ToolResult,
    output_format: OutputFormat,
) -> None:
    """Every ``--output`` format carries the decline's reason, not a pass.

    Args:
        tmp_path: Directory for the report file.
        declined_result: import-linter's decline.
        output_format: Report format under test.
    """
    path = tmp_path / "report.out"

    write_output_file(
        output_path=str(path),
        output_format=output_format,
        all_results=[declined_result],
        action=Action.CHECK,
        total_issues=0,
        total_fixed=0,
    )

    text = path.read_text(encoding="utf-8")
    assert_that(text).contains("No import-linter configuration found")
    (
        assert_that(text)
        .does_not_contain("No issues found")
        .does_not_contain('"status": "ok"')
    )


def test_markdown_labels_a_decline_not_run(declined_result: ToolResult) -> None:
    """Markdown shows ``not run (declined)`` and quotes the reason.

    Args:
        declined_result: import-linter's decline.
    """
    report = render_markdown_report([declined_result], Action.CHECK)

    assert_that(report).contains(
        "| import_linter | not run (declined) |",
        f"Reason: {_DECLINE}",
    )


def test_sarif_records_a_decline_as_a_note(declined_result: ToolResult) -> None:
    """A decline is a ``note`` notification with ``status: not_run``.

    Args:
        declined_result: import-linter's decline.
    """
    notification = execution_notifications([declined_result])[0]

    assert_that(notification).contains_entry(
        {"level": "note"},
        {"properties": {"tool": "import_linter", "status": "not_run"}},
    )


@pytest.mark.parametrize(
    "result",
    [
        ToolResult(name="legacy", success=True),
        ToolResult(name="ruff", success=True, inspected_files=True),
    ],
    ids=["unknown-coverage", "inspected"],
)
def test_a_run_that_did_not_say_it_declined_stays_a_pass(result: ToolResult) -> None:
    """Unknown or affirmative coverage is not a decline.

    Args:
        result: A clean result that did not report ``inspected_files=False``.
    """
    table = _console([result])

    assert_that(not_run_reason(result)).is_none()
    assert_that(status_for_tool_result(result)).is_equal_to(ToolResultStatus.OK)
    assert_that(count_tool_statuses([result], Action.CHECK)).is_equal_to(
        ToolStatusCounts(passed=1, not_run=0),
    )
    assert_that(table).contains("PASS")


def test_a_decline_with_findings_is_not_not_run() -> None:
    """A result with findings is never NOT RUN, whatever it says it inspected."""
    result = ToolResult.from_outcome(
        ToolOutcome(
            execution=Checked(success=False, inspected_files=False),
            issues_count=1,
        ),
        name="demo",
        issues=[BaseIssue(file="a.py", line=1, message="m")],
    )

    assert_that(not_run_reason(result)).is_none()
    assert_that(
        json.dumps(serialize_tool_result(result, action=Action.CHECK)),
    ).contains(
        '"status": "failed"',
    )


@pytest.mark.parametrize(
    "result",
    [
        ToolResult(
            name="demo",
            success=True,
            inspected_files=False,
            fixed_issues_count=1,
        ),
        ToolResult(
            name="demo",
            success=True,
            inspected_files=False,
            remaining_issues_count=1,
        ),
    ],
    ids=["fixed-count", "remaining-count"],
)
def test_a_decline_with_fix_accounting_is_not_not_run(
    result: ToolResult,
) -> None:
    """Partial fix accounting is never classified as NOT RUN.

    Args:
        result: Synthetic result carrying nonzero fix/remaining counts.
    """
    assert_that(not_run_reason(result)).is_none()
    payload = serialize_tool_result(result, action=Action.FIX)
    assert_that(payload["status"]).is_not_equal_to(ToolResultStatus.NOT_RUN.value)
