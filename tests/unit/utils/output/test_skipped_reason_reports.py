"""Every report says a tool was skipped and why, never "No issues found" (#3544).

Markdown printed "No issues found." for a skipped tool, and CSV and SARIF held
only a zero count or an empty ``results`` array, so a security scan that
checked nothing read as clean. Every format now carries the skip reason, from
the same statement the did-not-run reports use (``verdict_gap``). CSV gains two
trailing columns, SARIF an invocation notification, and the console prints the
statement in place of "✓ No issues found.".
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
from lintro.models.core.tool_result import ToolResult
from lintro.utils.execution.run_renderer import _display_fix_result
from lintro.utils.json_output import serialize_tool_result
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

_REASON = "only vendored or build-tree Cargo.lock found; not audited"

#: What every human-readable report says about the skipped tool.
_STATEMENT = "cargo_audit was skipped, so nothing was checked."

#: The CSV columns before skipped tools were reported, in their original order.
_ORIGINAL_CSV_COLUMNS = [
    "tool",
    "issues_count",
    "file",
    "line",
    "code",
    "message",
    "doc_url",
    "notes",
    "duration_seconds",
]


@pytest.fixture
def skipped_result() -> ToolResult:
    """Return a tool result for a tool that skipped everything it could check.

    Returns:
        A successful, skipped result with a reason.
    """
    return ToolResult(
        name="cargo_audit",
        skipped=True,
        success=True,
        skip_reason=_REASON,
    )


@pytest.mark.parametrize(
    "output_format",
    [
        OutputFormat.MARKDOWN,
        OutputFormat.CSV,
        OutputFormat.SARIF,
        OutputFormat.JSON,
        OutputFormat.PLAIN,
        OutputFormat.GRID,
        OutputFormat.HTML,
        OutputFormat.GITHUB,
    ],
)
def test_every_format_shows_the_skip_reason_and_not_no_issues(
    tmp_path: Path,
    skipped_result: ToolResult,
    output_format: OutputFormat,
) -> None:
    """Each output format names the reason and never says "No issues found".

    Args:
        tmp_path: Directory for the report file.
        skipped_result: The skipped tool's result.
        output_format: Report format under test.
    """
    path = tmp_path / "report.out"

    write_output_file(
        output_path=str(path),
        output_format=output_format,
        all_results=[skipped_result],
        action=Action.CHECK,
        total_issues=0,
        total_fixed=0,
    )

    text = path.read_text(encoding="utf-8")
    assert_that(text).contains(_REASON)
    assert_that(text).does_not_contain("No issues found")


def test_markdown_says_skipped_with_the_reason(skipped_result: ToolResult) -> None:
    """Markdown labels the row and heading ``skipped`` and quotes the reason.

    Args:
        skipped_result: The skipped tool's result.
    """
    report = render_markdown_report([skipped_result], Action.CHECK)

    assert_that(report).contains(
        "| cargo_audit | skipped |",
        "### cargo_audit (skipped)",
        f"**{_STATEMENT}** Reason: {_REASON}",
    )
    (
        assert_that(report)
        .does_not_contain("No issues found")
        .does_not_contain("(0 issues)")
    )


def test_csv_appends_skipped_and_skip_reason_columns(
    skipped_result: ToolResult,
) -> None:
    """CSV keeps its original columns first and appends the skip pair.

    Args:
        skipped_result: The skipped tool's result.
    """
    reader = csv.DictReader(io.StringIO(render_csv_report([skipped_result])))
    rows = list(reader)

    assert_that(reader.fieldnames).is_equal_to(
        [*_ORIGINAL_CSV_COLUMNS, "skipped", "skip_reason"],
    )
    assert_that(rows).is_length(1)
    assert_that(rows[0]["tool"]).is_equal_to("cargo_audit")
    assert_that(rows[0]["issues_count"]).is_equal_to("0")
    assert_that(rows[0]["skipped"]).is_equal_to("true")
    assert_that(rows[0]["skip_reason"]).is_equal_to(_REASON)


def test_csv_marks_a_tool_that_ran_as_not_skipped() -> None:
    """A tool that ran has ``skipped`` false and an empty ``skip_reason``."""
    ran = ToolResult(name="ruff", success=True, issues_count=0)

    rows = list(csv.DictReader(io.StringIO(render_csv_report([ran]))))

    assert_that(rows[0]["skipped"]).is_equal_to("false")
    assert_that(rows[0]["skip_reason"]).is_equal_to("")
    assert_that(rows[0]["notes"]).is_equal_to("")


def test_sarif_records_the_skip_as_a_warning_notification(
    skipped_result: ToolResult,
) -> None:
    """SARIF adds a warning notification, and the run still succeeded.

    A skipped tool does not fail the run, so ``executionSuccessful`` is true.

    Args:
        skipped_result: The skipped tool's result.
    """
    results = [skipped_result]

    document = json.loads(
        render_fixes_sarif(
            standard_issues_from_results(results),
            notifications=execution_notifications(results),
        ),
    )

    run = document["runs"][0]
    assert_that(run["results"]).is_empty()
    assert_that(run["invocations"]).is_equal_to(
        [
            {
                "executionSuccessful": True,
                "toolExecutionNotifications": [
                    {
                        "level": "warning",
                        "message": {"text": f"{_STATEMENT} Reason: {_REASON}"},
                        "properties": {"tool": "cargo_audit", "status": "skipped"},
                    },
                ],
            },
        ],
    )


def test_sarif_fails_the_invocation_when_another_tool_fails_the_run(
    skipped_result: ToolResult,
) -> None:
    """A skipped tool beside a failing one leaves ``executionSuccessful`` false.

    Args:
        skipped_result: The skipped tool's result.
    """
    timed_out = ToolResult(
        name="semgrep",
        success=False,
        timed_out=True,
        execution_failed=True,
        output="timed out after 60s",
    )
    results = [skipped_result, timed_out]

    document = json.loads(
        render_fixes_sarif(
            standard_issues_from_results(results),
            notifications=execution_notifications(results),
        ),
    )

    invocation = document["runs"][0]["invocations"][0]
    assert_that(invocation["executionSuccessful"]).is_false()
    assert_that(
        [n["level"] for n in invocation["toolExecutionNotifications"]],
    ).is_equal_to(["warning", "error"])


def test_json_keys_are_unchanged(skipped_result: ToolResult) -> None:
    """JSON keeps ``skipped`` and ``skip_reason`` exactly as before.

    Args:
        skipped_result: The skipped tool's result.
    """
    data = serialize_tool_result(skipped_result, action=Action.CHECK)

    assert_that(data).contains_entry(
        {"skipped": True},
        {"skip_reason": _REASON},
        {"status": "skipped"},
        {"success": True},
    )


def test_console_replaces_no_issues_found_with_the_skip_statement(
    skipped_result: ToolResult,
) -> None:
    """The console prints why the tool was skipped, not "✓ No issues found.".

    Args:
        skipped_result: The skipped tool's result.
    """
    lines: list[str] = []
    successes: list[str] = []

    _display_fix_result(
        skipped_result,
        output_format="grid",
        raw_output=False,
        console_output_func=lambda text="", **_: lines.append(text),
        success_func=lambda message="", **_: successes.append(message),
        action=Action.CHECK,
    )

    assert_that(successes).is_empty()
    assert_that(lines).contains(f"⚠️  {_STATEMENT} Reason: {_REASON}")
    assert_that("\n".join(lines)).does_not_contain("No issues found")


def test_console_still_says_no_issues_found_for_a_clean_tool() -> None:
    """A tool that ran clean keeps its "✓ No issues found." line."""
    clean = ToolResult(name="ruff", success=True, issues_count=0)
    successes: list[str] = []

    _display_fix_result(
        clean,
        output_format="grid",
        raw_output=False,
        console_output_func=lambda text="", **_: None,
        success_func=lambda message="", **_: successes.append(message),
        action=Action.CHECK,
    )

    assert_that(successes).is_equal_to(["✓ No issues found."])


def test_run_directory_reports_say_the_tool_was_skipped(
    tmp_path: Path,
    skipped_result: ToolResult,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``report.md``, ``report.html`` and ``summary.csv`` carry the reason too.

    Args:
        tmp_path: Base directory for the run folder.
        skipped_result: The skipped tool's result.
        monkeypatch: Clears the log-directory override.
    """
    monkeypatch.delenv("LINTRO_LOG_DIR", raising=False)
    manager = OutputManager(base_dir=str(tmp_path))

    manager.write_reports_from_results([skipped_result])

    markdown = (manager.run_dir / "report.md").read_text(encoding="utf-8")
    html = (manager.run_dir / "report.html").read_text(encoding="utf-8")
    summary = (manager.run_dir / "summary.csv").read_text(encoding="utf-8")
    rows = list(csv.DictReader(io.StringIO(summary)))
    assert_that(markdown).contains("| cargo_audit | skipped |", _REASON)
    assert_that(html).contains("<h3>cargo_audit (skipped)</h3>", _REASON)
    assert_that(rows[0]["skipped"]).is_equal_to("true")
    assert_that(rows[0]["skip_reason"]).is_equal_to(_REASON)
    assert_that(markdown + html).does_not_contain("No issues found")


def test_console_does_not_call_an_unavailable_tool_clean() -> None:
    """A tool that did not run, without strict mode, is not "✓ No issues found."."""
    missing = ToolResult(
        name="hadolint",
        success=True,
        unavailable_reason="hadolint not found on PATH",
    )
    lines: list[str] = []
    successes: list[str] = []

    _display_fix_result(
        missing,
        output_format="grid",
        raw_output=False,
        console_output_func=lambda text="", **_: lines.append(text),
        success_func=lambda message="", **_: successes.append(message),
        action=Action.CHECK,
    )

    assert_that(successes).is_empty()
    assert_that(lines).contains(
        "⚠️  hadolint did not run, so nothing was checked. "
        "Reason: hadolint not found on PATH",
    )


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (
            ToolResult(name="pytest", skipped=True, skip_reason="no tests collected"),
            "⚠️  pytest was skipped, so nothing was checked. "
            "Reason: no tests collected",
        ),
        (
            ToolResult(
                name="pytest",
                success=True,
                unavailable_reason="pytest not found on PATH",
            ),
            "⚠️  pytest did not run, so nothing was checked. "
            "Reason: pytest not found on PATH",
        ),
    ],
    ids=["skipped", "unavailable"],
)
def test_console_says_a_pytest_that_did_not_run_is_not_clean(
    result: ToolResult,
    expected: str,
) -> None:
    """The pytest branch prints the statement, not "✓ No issues found.".

    Args:
        result: A pytest result that was skipped or did not run.
        expected: The statement the console must print.
    """
    lines: list[str] = []
    successes: list[str] = []

    _display_fix_result(
        result,
        output_format="grid",
        raw_output=False,
        console_output_func=lambda text="", **_: lines.append(text),
        success_func=lambda message="", **_: successes.append(message),
        action=Action.TEST,
    )

    assert_that(successes).is_empty()
    assert_that(lines).contains(expected)
    assert_that("\n".join(lines)).does_not_contain("No issues found")
