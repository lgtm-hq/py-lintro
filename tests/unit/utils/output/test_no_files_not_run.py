"""A tool whose file discovery matched nothing is NOT RUN, never PASS (#3579).

Such a tool checked no file, so it gave no verdict. Every surface used to show
it as a pass with zero issues, so a run where most tools matched nothing read
as mostly green. It now carries its own status, distinct from a pass and from a
skip, decided by one predicate (``matched_no_files``) on the outcome model:
``NOT RUN`` in the console, ``not_run`` in JSON, MCP and the SARIF
notification, and the did-not-run statement in Markdown, HTML, CSV and plain
reports. The exit code is unchanged: a tool that matched no files does not fail
the run.
"""

from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.ai.review.lint_report_entry import report_tool_result
from lintro.enums.action import Action
from lintro.enums.output_format import OutputFormat
from lintro.enums.tool_result_status import ToolResultStatus
from lintro.enums.tool_run_status import ToolRunStatus
from lintro.models.core.tool_outcome import NoFiles, ToolOutcome, matched_no_files
from lintro.models.core.tool_result import ToolResult
from lintro.utils.execution.exit_codes import determine_exit_code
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
from lintro.utils.output.manager import OutputManager
from lintro.utils.output.sarif import (
    execution_notifications,
    render_fixes_sarif,
    standard_issues_from_results,
)
from lintro.utils.summary_tables import (
    NO_FILES_NOTE,
    TOOLS_NOT_RUN_ROW,
    TOOLS_PASSED_ROW,
    ToolStatusCounts,
    count_tool_statuses,
    print_summary_table,
    print_totals_table,
)

#: What every human-readable report says about the file-less tool.
_STATEMENT = "prettier did not run, so nothing was checked. Reason: no files matched"

#: Levels a SARIF 2.1.0 ``notification`` may carry (§3.58.6).
_SARIF_NOTIFICATION_LEVELS = {"none", "note", "warning", "error"}


@pytest.fixture
def no_files_result() -> ToolResult:
    """Return the result of a tool whose file discovery matched nothing.

    Returns:
        A successful no-files result, as ``prepare`` builds it.
    """
    return ToolResult.from_outcome(
        ToolOutcome(execution=NoFiles()),
        name="prettier",
        output="No files to check.",
    )


@pytest.fixture
def clean_result() -> ToolResult:
    """Return the result of a tool that checked files and found nothing.

    Returns:
        A clean result that inspected files.
    """
    return ToolResult(name="ruff", success=True, issues_count=0, inspected_files=True)


@pytest.fixture
def skipped_result() -> ToolResult:
    """Return the result of a deliberately skipped tool.

    Returns:
        A skipped result with a reason.
    """
    return ToolResult(
        name="cargo_audit",
        success=True,
        skipped=True,
        skip_reason="no Cargo.lock in scope",
    )


def _console(results: list[ToolResult], action: Action) -> str:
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


def _row(table: str, tool: str) -> str:
    """Return the table line for *tool*.

    Args:
        table: Rendered summary table.
        tool: Tool display name.

    Returns:
        The one row naming the tool.
    """
    rows = [line for line in table.splitlines() if f" {tool} " in line]
    assert_that(rows).is_length(1)
    return rows[0]


@pytest.mark.parametrize("action", [Action.CHECK, Action.FIX, Action.TEST])
def test_console_shows_no_files_as_not_run(
    no_files_result: ToolResult,
    action: Action,
) -> None:
    """The console row reads NOT RUN with the note, never PASS or SKIP.

    Args:
        no_files_result: The file-less result.
        action: The action performed.
    """
    row = _row(_console([no_files_result], action), "prettier")

    assert_that(row).contains("NOT RUN", NO_FILES_NOTE)
    (
        assert_that(row)
        .does_not_contain("PASS")
        .does_not_contain("SKIP")
        .does_not_contain("FAIL")
    )


@pytest.mark.parametrize("action", [Action.CHECK, Action.FIX, Action.TEST])
def test_console_keeps_pass_and_skip_for_tools_that_had_files(
    no_files_result: ToolResult,
    clean_result: ToolResult,
    skipped_result: ToolResult,
    action: Action,
) -> None:
    """A clean run stays PASS and a skipped tool stays SKIP beside a NOT RUN.

    Args:
        no_files_result: The file-less result.
        clean_result: A clean result that checked files.
        skipped_result: A skipped result.
        action: The action performed.
    """
    table = _console([no_files_result, clean_result, skipped_result], action)

    assert_that(_row(table, "ruff")).contains("PASS")
    (
        assert_that(_row(table, "ruff"))
        .does_not_contain("NOT RUN")
        .does_not_contain(NO_FILES_NOTE)
    )
    assert_that(_row(table, "cargo-audit")).contains("SKIP")
    assert_that(_row(table, "cargo-audit")).does_not_contain("NOT RUN")


@pytest.mark.parametrize("action", [Action.CHECK, Action.FIX, Action.TEST])
def test_totals_count_not_run_apart_from_passes(
    no_files_result: ToolResult,
    clean_result: ToolResult,
    skipped_result: ToolResult,
    action: Action,
) -> None:
    """Passed counts only tools that ran; NOT RUN has its own count.

    Args:
        no_files_result: The file-less result.
        clean_result: A clean result that checked files.
        skipped_result: A skipped result.
        action: The action performed.
    """
    second_no_files = ToolResult.from_outcome(
        ToolOutcome(execution=NoFiles()),
        name="yamllint",
    )
    counts = count_tool_statuses(
        [no_files_result, clean_result, skipped_result, second_no_files],
        action,
    )

    assert_that(counts).is_equal_to(ToolStatusCounts(passed=1, not_run=2))


def test_totals_table_prints_the_tool_counts() -> None:
    """The TOTALS table ends with the passed and not-run rows."""
    lines: list[str] = []

    print_totals_table(
        lambda text="": lines.append(text),
        Action.CHECK,
        tool_counts=ToolStatusCounts(passed=24, not_run=15),
    )

    table = "\n".join(lines)
    assert_that(table).matches(rf"\|\s*{re.escape(TOOLS_PASSED_ROW)}\s*\|\s*24\s*\|")
    assert_that(table).matches(rf"\|\s*{re.escape(TOOLS_NOT_RUN_ROW)}\s*\|\s*15\s*\|")


def test_totals_table_leaves_out_not_run_when_every_tool_had_files() -> None:
    """With nothing NOT RUN, only the passed row is added."""
    lines: list[str] = []

    print_totals_table(
        lambda text="": lines.append(text),
        Action.CHECK,
        tool_counts=ToolStatusCounts(passed=3, not_run=0),
    )

    table = "\n".join(lines)
    assert_that(table).contains(TOOLS_PASSED_ROW)
    assert_that(table).does_not_contain(TOOLS_NOT_RUN_ROW)


@pytest.mark.parametrize(
    ("make", "json_status", "mcp_status"),
    [
        ("no_files_result", ToolResultStatus.NOT_RUN, ToolRunStatus.NOT_RUN),
        ("clean_result", ToolResultStatus.OK, ToolRunStatus.PASSED),
        ("skipped_result", ToolResultStatus.SKIPPED, ToolRunStatus.SKIPPED),
    ],
)
def test_json_and_mcp_status(
    request: pytest.FixtureRequest,
    make: str,
    json_status: ToolResultStatus,
    mcp_status: ToolRunStatus,
) -> None:
    """JSON and MCP both name a no-files tool ``not_run``; others keep theirs.

    Args:
        request: Resolves the result fixture by name.
        make: Name of the result fixture.
        json_status: Expected JSON report status.
        mcp_status: Expected MCP tool-summary status.
    """
    result: ToolResult = request.getfixturevalue(make)

    serialized = serialize_tool_result(result, action=Action.CHECK)
    summary = tool_summary_from_result(result=result, action=Action.CHECK)

    assert_that(status_for_tool_result(result)).is_equal_to(json_status)
    assert_that(serialized["status"]).is_equal_to(str(json_status))
    assert_that(summary.status).is_equal_to(mcp_status)


def test_mcp_entry_keeps_no_files_beside_not_run(no_files_result: ToolResult) -> None:
    """The MCP entry carries ``status: not_run`` and still ``no_files: true``.

    Args:
        no_files_result: The file-less result.
    """
    entry = tool_summary_from_result(
        result=no_files_result,
        action=Action.CHECK,
    ).to_dict()

    assert_that(entry).contains_entry({"status": "not_run"}, {"no_files": True})
    assert_that(entry).does_not_contain_key("skipped", "skip_reason")


def test_json_summary_lists_not_run_tools(
    no_files_result: ToolResult,
    clean_result: ToolResult,
) -> None:
    """``summary.not_run_tools`` names the file-less tools; old keys stay.

    Args:
        no_files_result: The file-less result.
        clean_result: A clean result that checked files.
    """
    document = create_json_output(
        action=Action.CHECK,
        results=[clean_result, no_files_result],
        total_issues=0,
        total_fixed=0,
        total_remaining=0,
        exit_code=0,
    )

    assert_that(document["summary"]["not_run_tools"]).is_equal_to(["prettier"])
    assert_that(document["summary"]).contains_key(
        "total_issues",
        "timed_out_tools",
        "residual_unknown_tools",
    )
    entry = document["results"][1]
    assert_that(entry).contains_entry({"status": "not_run"}, {"success": True})
    assert_that(entry).contains_entry({"skipped": False}, {"issues_count": 0})


#: The two halves of the statement; Markdown and HTML put markup between them.
_HALVES = ("prettier did not run, so nothing was checked.", "Reason: no files matched")


@pytest.mark.parametrize(
    ("output_format", "expected"),
    [
        (OutputFormat.MARKDOWN, _HALVES),
        (OutputFormat.CSV, _HALVES),
        (OutputFormat.HTML, _HALVES),
        (OutputFormat.PLAIN, _HALVES),
        (OutputFormat.GRID, _HALVES),
        (OutputFormat.GITHUB, _HALVES),
        (OutputFormat.SARIF, _HALVES),
        (OutputFormat.JSON, ('"status": "not_run"', '"not_run_tools": [')),
    ],
)
def test_every_report_format_says_the_tool_did_not_run(
    tmp_path: Path,
    no_files_result: ToolResult,
    output_format: OutputFormat,
    expected: tuple[str, str],
) -> None:
    """Each ``--output`` format says the tool did not run, never that it passed.

    Args:
        tmp_path: Directory for the report file.
        no_files_result: The file-less result.
        output_format: Report format under test.
        expected: Text the report must carry.
    """
    path = tmp_path / "report.out"

    write_output_file(
        output_path=str(path),
        output_format=output_format,
        all_results=[no_files_result],
        action=Action.CHECK,
        total_issues=0,
        total_fixed=0,
    )

    text = path.read_text(encoding="utf-8")
    assert_that(text).contains(*expected)
    (
        assert_that(text)
        .does_not_contain("No issues found")
        .does_not_contain('"status": "ok"')
    )


def test_json_file_summary_lists_not_run_tools(
    tmp_path: Path,
    no_files_result: ToolResult,
) -> None:
    """The ``--output`` JSON artifact carries ``not_run_tools`` too.

    Args:
        tmp_path: Directory for the report file.
        no_files_result: The file-less result.
    """
    path = tmp_path / "report.json"

    write_output_file(
        output_path=str(path),
        output_format=OutputFormat.JSON,
        all_results=[no_files_result],
        action=Action.CHECK,
        total_issues=0,
        total_fixed=0,
    )

    summary = json.loads(path.read_text(encoding="utf-8"))["summary"]
    assert_that(summary["not_run_tools"]).is_equal_to(["prettier"])


def test_markdown_labels_the_row_and_heading_not_run(
    no_files_result: ToolResult,
) -> None:
    """Markdown shows ``not run (no files matched)`` where a count would be.

    Args:
        no_files_result: The file-less result.
    """
    report = render_markdown_report([no_files_result], Action.CHECK)

    assert_that(report).contains(
        "| prettier | not run (no files matched) |",
        "### prettier (not run (no files matched))",
        f"**prettier did not run, so nothing was checked.** Reason: {NO_FILES_NOTE}",
    )
    (
        assert_that(report)
        .does_not_contain("(0 issues)")
        .does_not_contain("No issues found")
    )


def test_csv_states_it_in_the_notes_column(no_files_result: ToolResult) -> None:
    """CSV keeps its columns; the notes cell says the tool did not run.

    Args:
        no_files_result: The file-less result.
    """
    rows = list(csv.DictReader(io.StringIO(render_csv_report([no_files_result]))))

    assert_that(rows).is_length(1)
    assert_that(rows[0]["notes"]).is_equal_to(_STATEMENT)
    assert_that(rows[0]["skipped"]).is_equal_to("false")
    assert_that(rows[0]["issues_count"]).is_equal_to("0")


def test_sarif_records_a_note_notification(
    no_files_result: ToolResult,
    clean_result: ToolResult,
) -> None:
    """SARIF adds a valid ``note`` notification with ``status: not_run``.

    The run still succeeded, so ``executionSuccessful`` stays true.

    Args:
        no_files_result: The file-less result.
        clean_result: A clean result that checked files.
    """
    results = [clean_result, no_files_result]

    document = json.loads(
        render_fixes_sarif(
            standard_issues_from_results(results),
            notifications=execution_notifications(results),
        ),
    )

    assert_that(document["version"]).is_equal_to("2.1.0")
    run = document["runs"][0]
    assert_that(run["results"]).is_empty()
    assert_that(run["invocations"]).is_equal_to(
        [
            {
                "executionSuccessful": True,
                "toolExecutionNotifications": [
                    {
                        "level": "note",
                        "message": {"text": _STATEMENT},
                        "properties": {"tool": "prettier", "status": "not_run"},
                    },
                ],
            },
        ],
    )
    levels = {
        notification["level"]
        for notification in run["invocations"][0]["toolExecutionNotifications"]
    }
    assert_that(_SARIF_NOTIFICATION_LEVELS.issuperset(levels)).is_true()


def test_run_directory_reports_say_the_tool_did_not_run(
    tmp_path: Path,
    no_files_result: ToolResult,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``report.md``, ``report.html`` and ``summary.csv`` say so too.

    Args:
        tmp_path: Base directory for the run folder.
        no_files_result: The file-less result.
        monkeypatch: Clears the log-directory override.
    """
    monkeypatch.delenv("LINTRO_LOG_DIR", raising=False)
    manager = OutputManager(base_dir=str(tmp_path))

    manager.write_reports_from_results([no_files_result])

    markdown = (manager.run_dir / "report.md").read_text(encoding="utf-8")
    html = (manager.run_dir / "report.html").read_text(encoding="utf-8")
    summary = (manager.run_dir / "summary.csv").read_text(encoding="utf-8")
    assert_that(markdown).contains("| prettier | not run (no files matched) |")
    assert_that(html).contains("<h3>prettier (not run (no files matched))</h3>")
    assert_that(summary).contains("prettier did not run, so nothing was checked.")
    assert_that(markdown + html).does_not_contain("No issues found")


@pytest.mark.parametrize("action", [Action.CHECK, Action.FIX])
@pytest.mark.parametrize("detail", [False, True])
def test_exit_code_is_unchanged(
    no_files_result: ToolResult,
    clean_result: ToolResult,
    action: Action,
    detail: bool,
) -> None:
    """A tool that matched no files does not fail the run.

    Args:
        no_files_result: The file-less result.
        clean_result: A clean result that checked files.
        action: The action performed.
        detail: Whether the detailed exit-code contract is on.
    """
    code = determine_exit_code(
        action,
        [clean_result, no_files_result],
        0,
        0,
        detail=detail,
    )

    assert_that(code).is_equal_to(0)


def test_saved_report_reads_back_as_not_run(no_files_result: ToolResult) -> None:
    """A saved ``not_run`` entry is rebuilt as a no-files result.

    Args:
        no_files_result: The file-less result.
    """
    entry = serialize_tool_result(no_files_result, action=Action.CHECK)

    rebuilt = report_tool_result(entry, name="prettier", issues=[])

    assert_that(matched_no_files(rebuilt)).is_true()
    assert_that(rebuilt.execution_failed).is_false()


def test_saved_not_run_entry_that_failed_is_a_contradiction() -> None:
    """``status: not_run`` beside ``success: false`` is not a clean read."""
    entry = {"tool": "prettier", "success": False, "status": "not_run"}

    rebuilt = report_tool_result(entry, name="prettier", issues=[])

    assert_that(matched_no_files(rebuilt)).is_false()
    assert_that(rebuilt.execution_failed).is_true()
    assert_that(rebuilt.output).contains("has status 'not_run'")
