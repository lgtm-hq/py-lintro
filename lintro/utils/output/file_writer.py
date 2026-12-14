"""File writing and output formatting functions.

This module provides functions for writing tool results to files
and formatting tool output for display.
"""

# mypy: ignore-errors
# Note: mypy errors are suppressed because lintro runs mypy from file's directory,
# breaking package resolution. When run properly (mypy lintro/...), this file passes.

from __future__ import annotations

import csv
import datetime
import html
import io
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

# Import parser_registration to auto-register all parsers
import lintro.utils.output.parser_registration  # noqa: F401
from lintro.enums.action import Action
from lintro.enums.group_by import GroupBy, normalize_group_by
from lintro.enums.output_format import OutputFormat, normalize_output_format
from lintro.enums.tool_name import ToolName
from lintro.formatters.formatter import (
    format_issues,
    format_issues_by_category,
    format_issues_with_sections,
    merge_detected_and_remaining,
)
from lintro.models.core.sarif_enrichment import AISarifEnrichment
from lintro.models.core.severity_counts import SeverityCounts, SeverityDelta
from lintro.models.core.tool_result import DURATION_PRECISION
from lintro.parsers.base_issue import BaseIssue
from lintro.utils.json_output import serialize_tool_result, timed_out_tool_names
from lintro.utils.output.helpers import (
    NOT_RUN,
    SKIPPED,
    csv_notes,
    render_html_notes,
    render_markdown_notes,
    render_plain_notes,
    sanitize_csv_value,
    says_no_issues,
)
from lintro.utils.output.parser_registration import ParserError
from lintro.utils.output.parser_registry import ParserRegistry
from lintro.utils.output.text_blocks import bound_diagnostic, markdown_code_block
from lintro.utils.result_reason import skipped_reason

try:
    import tabulate as _tabulate_module

    TABULATE_AVAILABLE = True
    del _tabulate_module
except ImportError:
    TABULATE_AVAILABLE = False

if TYPE_CHECKING:
    from lintro.models.core.tool_result import ToolResult
    from lintro.profiling.models import ProfileData


def build_doc_url_map(all_results: Sequence[ToolResult]) -> dict[str, str]:
    """Build a mapping of rule codes to documentation URLs from results.

    Iterates all issues across results and collects non-empty doc_url
    values keyed by their code. Used by SARIF output to populate helpUri.

    Args:
        all_results: Sequence of ToolResult objects.

    Returns:
        Mapping of rule codes to documentation URLs (may be empty).
    """
    doc_url_map: dict[str, str] = {}
    for result in all_results:
        if result.issues:
            for issue in result.issues:
                code = issue.get_code()
                url = str(issue.doc_url or "")
                if code and url:
                    doc_url_map[code] = url
    return doc_url_map


def _result_has_fix_split(result: ToolResult, action: Action) -> bool:
    """Check whether a result should render with the fix-mode two-table split.

    Args:
        result: Tool result to check.
        action: The action being performed.

    Returns:
        True when action is FIX and pre-fix issues are available for display.
    """
    return action == Action.FIX and bool(result.initial_issues)


def _render_markdown_issue_rows(issues: Sequence[BaseIssue]) -> list[str]:
    """Render issues as markdown table rows (without header).

    Args:
        issues: Issues to render.

    Returns:
        List of markdown table row strings.
    """
    rows: list[str] = []
    for issue in issues:
        file_val = str(issue.file or "").replace("|", r"\|")
        line_val = issue.line or 0
        code_val = issue.get_code().replace("|", r"\|")
        msg_val = str(issue.message or "").replace("|", r"\|")
        doc_url = str(issue.doc_url or "")
        # Percent-encode pipes in the URL so they don't break the
        # markdown table, and keep the label ("docs") untouched since
        # it has no special chars to escape.
        doc_val = f"[docs]({doc_url.replace('|', '%7C')})" if doc_url else ""
        rows.append(
            f"| {file_val} | {line_val} | {code_val} | {msg_val} | {doc_val} |",
        )
    return rows


def _render_html_issue_rows(issues: Sequence[BaseIssue]) -> list[str]:
    """Render issues as HTML table rows (without <table> wrapper).

    Args:
        issues: Issues to render.

    Returns:
        List of HTML ``<tr>`` strings.
    """
    rows: list[str] = []
    for issue in issues:
        f_val = html.escape(str(issue.file or ""))
        l_val = html.escape(str(issue.line or 0))
        c_val = html.escape(issue.get_code())
        m_val = html.escape(str(issue.message or ""))
        doc_url = str(issue.doc_url or "")
        d_val = (
            f'<a href="{html.escape(doc_url, quote=True)}">docs</a>' if doc_url else ""
        )
        rows.append(
            f"<tr><td>{f_val}</td><td>{l_val}</td>"
            f"<td>{c_val}</td><td>{m_val}</td><td>{d_val}</td></tr>",
        )
    return rows


_MARKDOWN_ISSUES_HEADER = (
    "| File | Line | Code | Message | Docs |\n|------|------|------|---------|------|"
)

_HTML_ISSUES_HEADER = (
    "<table border='1'><tr><th>File</th><th>Line</th>"
    "<th>Code</th><th>Message</th><th>Docs</th></tr>"
)


def _merged_issues(result: ToolResult) -> list[BaseIssue]:
    """Return the deduplicated issue list for a result.

    Uses ``merge_detected_and_remaining(...)`` so every output format
    reports the same issues the JSON writer does. In check mode
    ``initial_issues`` is empty and the merged list equals ``result.issues``;
    in fix mode the merge deduplicates pre-fix and remaining issues.

    Args:
        result: Tool result to collect issues for.

    Returns:
        The merged/deduplicated issue list.
    """
    return merge_detected_and_remaining(
        result.initial_issues,
        result.issues,
    )


def _merged_issue_count(result: ToolResult) -> int:
    """Return the deduplicated issue count for a result.

    Args:
        result: Tool result to count issues for.

    Returns:
        The merged/deduplicated issue count.
    """
    return len(_merged_issues(result))


_CSV_REPORT_HEADER: list[str] = [
    "tool",
    "issues_count",
    "file",
    "line",
    "code",
    "message",
    "doc_url",
    # Appended after the original columns so their positions do not change:
    # the notes a tool attached to a complete result (#3352).
    "notes",
    # Appended last for the same reason: the tool's wall-clock seconds, empty
    # for a tool that did not run (#2335).
    "duration_seconds",
    # Appended after those, again leaving every earlier position alone: whether
    # the tool was skipped and why, the same two fields the JSON report has
    # (#3544). ``skipped`` is ``true`` or ``false``; ``skip_reason`` is empty
    # unless the tool was skipped.
    "skipped",
    "skip_reason",
]


def _duration_cell(result: ToolResult, *, empty: str) -> str:
    """Format a result's wall-clock seconds for a tabular report.

    Args:
        result: The tool result to describe.
        empty: Text for a tool that did not run, so it never reads as ``0``.

    Returns:
        The rounded seconds, or ``empty`` when the tool has no measured run.
    """
    duration = result.measured_duration_seconds
    if duration is None:
        return empty
    return f"{duration:.{DURATION_PRECISION}f}"


def render_csv_report(all_results: Sequence[ToolResult]) -> str:
    """Render all results as a single CSV document.

    This is the shared source of truth for the ``--output-format csv`` stdout
    payload and the ``--output <file>.csv`` artifact, so both stay identical
    and machine-parseable.

    Args:
        all_results: Sequence of ToolResult objects.

    Returns:
        The complete CSV document as a string, including the header row.
    """
    rows: list[list[str]] = []
    for result in all_results:
        merged_issues = _merged_issues(result)
        merged_count = len(merged_issues)
        notes = csv_notes(result)
        duration = _duration_cell(result, empty="")
        why_skipped = skipped_reason(result)
        skip_cells = [
            "true" if why_skipped is not None else "false",
            sanitize_csv_value(why_skipped or ""),
        ]
        if merged_issues:
            for issue in merged_issues:
                rows.append(
                    [
                        sanitize_csv_value(result.name),
                        sanitize_csv_value(str(merged_count)),
                        sanitize_csv_value(str(issue.file or "")),
                        sanitize_csv_value(str(issue.line or 0)),
                        sanitize_csv_value(issue.get_code()),
                        sanitize_csv_value(str(issue.message or "")),
                        sanitize_csv_value(str(issue.doc_url or "")),
                        notes,
                        duration,
                        *skip_cells,
                    ],
                )
        else:
            rows.append(
                [sanitize_csv_value(result.name), sanitize_csv_value(str(merged_count))]
                + ["", "", "", "", "", notes, duration, *skip_cells],
            )
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(_CSV_REPORT_HEADER)
    writer.writerows(rows)
    return buffer.getvalue()


def render_markdown_report(
    all_results: Sequence[ToolResult],
    action: Action,
) -> str:
    """Render all results as a single Markdown report.

    Shared source of truth for the ``--output-format markdown`` stdout payload
    and the ``--output <file>.md`` artifact.

    Args:
        all_results: Sequence of ToolResult objects.
        action: The action performed (check, fmt, test).

    Returns:
        The complete Markdown report as a string.
    """
    lines: list[str] = ["# Lintro Report", ""]
    lines.append("## Summary\n")
    lines.append("| Tool | Issues | Duration (s) |")
    lines.append("|------|--------|--------------|")
    for result in all_results:
        lines.append(
            f"| {result.name} | {_issue_cell(result)} "
            f"| {_duration_cell(result, empty='-')} |",
        )
    lines.append("")
    for result in all_results:
        lines.append(f"### {result.name} ({_issue_heading(result)})")
        if _result_has_fix_split(result, action):
            initial = list(result.initial_issues)
            lines.append(f"#### Detected issues ({len(initial)})")
            lines.append(_MARKDOWN_ISSUES_HEADER)
            lines.extend(_render_markdown_issue_rows(initial))
            lines.append("")
            remaining = list(result.issues)
            if remaining:
                lines.append(f"#### Remaining issues ({len(remaining)})")
                lines.append(_MARKDOWN_ISSUES_HEADER)
                lines.extend(_render_markdown_issue_rows(remaining))
                lines.append("")
            else:
                lines.append("#### All issues were auto-fixed.")
                lines.append("")
            tool_output = result.output or ""
            if tool_output.strip():
                lines.append("#### Tool output")
                lines.extend(markdown_code_block(tool_output.strip(), info=""))
        else:
            if result.issues:
                lines.append(_MARKDOWN_ISSUES_HEADER)
                lines.extend(_render_markdown_issue_rows(result.issues))
                lines.append("")
            elif says_no_issues(result):
                lines.append("No issues found.\n")
        # The notes lead with the statement that the tool did not run or did
        # not complete, so they come before the tool's diagnostic.
        lines.extend(render_markdown_notes(result))
        if result.execution_failed and not _result_has_fix_split(result, action):
            lines.extend(_render_markdown_execution_failure(result))
    return "\n".join(lines)


def _issue_cell(result: ToolResult) -> str:
    """Return a summary table's Issues cell for a result.

    Args:
        result: Tool result to summarize.

    Returns:
        The issue count, ``skipped`` for a skipped tool, or ``did not run``
        for a tool that never ran; a zero would read as a clean pass.
    """
    if skipped_reason(result) is not None:
        return SKIPPED
    return NOT_RUN if result.unavailable else str(_merged_issue_count(result))


def _issue_heading(result: ToolResult) -> str:
    """Return the parenthesised part of a result's section heading.

    Args:
        result: Tool result to summarize.

    Returns:
        ``N issues``, ``skipped`` for a skipped tool, or ``did not run`` for a
        tool that never ran.
    """
    if skipped_reason(result) is not None:
        return SKIPPED
    return NOT_RUN if result.unavailable else f"{_merged_issue_count(result)} issues"


def _render_markdown_execution_failure(result: ToolResult) -> list[str]:
    """Quote the diagnostic of a tool that could not produce a verdict.

    The notes before it say that the findings are incomplete and why; without
    both, an execution failure with no parsed findings rendered as "No issues
    found." and the tool's diagnostic was lost (#2371).

    Args:
        result: A result with ``execution_failed`` set.

    Returns:
        Markdown lines quoting the tool output; none without output.
    """
    tool_output = (result.output or "").strip()
    if not tool_output:
        return []
    return markdown_code_block(bound_diagnostic(tool_output))


@dataclass(frozen=True)
class JsonReportExtras:
    """Optional payloads that only the JSON report carries.

    Bundled rather than passed as separate keyword arguments so
    :func:`write_output_file` stays within the structural argument budget
    (``PLR0913``) as the JSON summary grows.

    Attributes:
        diagnostics: Source-qualified configuration warnings.
        profile_data: ``--profile`` payload, attached under ``profile`` so the
            file matches the stdout document.
        severity_counts: Issue tallies by normalized severity, added under
            ``summary.severity_counts``.
        severity_delta: Change in those tallies since the previous comparable
            run, added under ``summary.severity_delta``.
        timing_summary: Always-on timing block (``wall_seconds``,
            ``cumulative_tool_seconds``, ``slowest_tools``) merged into
            ``summary``. Built by the caller from ``lintro.profiling`` because
            this package may not import it (#2335).
    """

    diagnostics: list[dict[str, str]] | None = None
    profile_data: ProfileData | None = None
    severity_counts: SeverityCounts | None = None
    severity_delta: SeverityDelta | None = None
    timing_summary: Mapping[str, Any] | None = None


def write_output_file(
    *,
    output_path: str,
    output_format: OutputFormat,
    all_results: list[ToolResult],
    action: Action,
    total_issues: int,
    total_fixed: int,
    ai_enrichment: AISarifEnrichment | None = None,
    json_extras: JsonReportExtras | None = None,
) -> None:
    """Write results to user-specified output file.

    Args:
        output_path: str: Path to the output file.
        output_format: OutputFormat: Format for the output.
        all_results: list: List of ToolResult objects.
        action: Action: The action performed (check, fmt, test).
        total_issues: int: Total number of issues found.
        total_fixed: int: The net resolved figure — issues detected before
            the mutation phase minus the residual measured after it. Written
            as ``total_net_resolved`` / ``Total Net Resolved`` (#1743).
        ai_enrichment: Optional AI objects for SARIF output, supplied by the
            caller via the AI seam. Ignored for non-SARIF formats. When None,
            SARIF is rendered without AI enrichment.
        json_extras: Optional JSON-only additions (performance profile and
            severity tallies). Ignored for every other format; see
            :class:`JsonReportExtras`.
    """
    output_file = Path(output_path)
    output_file.parent.mkdir(parents=True, exist_ok=True)

    if output_format == OutputFormat.JSON:
        # Build JSON structure similar to stdout JSON mode
        json_data: dict[str, Any] = {
            "timestamp": datetime.datetime.now(datetime.UTC).isoformat(),
            "action": action.value,
            "summary": {
                "total_issues": total_issues,
                "total_net_resolved": total_fixed,
                # Deprecated alias of ``total_net_resolved``, same value.
                "total_fixed": total_fixed,
                "tools_run": len(all_results),
                # Timeouts are execution failures, not findings, so they never
                # appear in ``total_issues``; a consumer reads them here.
                "timed_out_tools": timed_out_tool_names(all_results),
            },
            "results": [],
        }
        # Additive, and mirrors the stdout JSON document so a consumer reading
        # the file sees the same severity evidence (issue #1739).
        extras = json_extras or JsonReportExtras()
        if extras.diagnostics:
            json_data["diagnostics"] = extras.diagnostics
        if any(result.baselined_count is not None for result in all_results):
            json_data["summary"]["total_baselined"] = sum(
                result.baselined_count or 0 for result in all_results
            )
        if extras.timing_summary is not None:
            json_data["summary"].update(extras.timing_summary)
        if extras.severity_counts is not None:
            json_data["summary"]["severity_counts"] = extras.severity_counts.to_dict()
        if extras.severity_delta is not None:
            json_data["summary"]["severity_delta"] = extras.severity_delta.to_dict()
        for result in all_results:
            # Build each per-tool object via the shared serializer so the
            # file artifact and the stdout payload cannot drift.
            json_data["results"].append(
                serialize_tool_result(result, action=action),
            )
        if extras.profile_data is not None:
            json_data["profile"] = extras.profile_data
        output_file.write_text(
            json.dumps(json_data, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    elif output_format == OutputFormat.CSV:
        # Write CSV format via the shared renderer so the artifact matches the
        # ``--output-format csv`` stdout payload byte-for-byte. ``newline=""``
        # avoids the csv module's ``\r\n`` being translated a second time.
        output_file.write_text(
            render_csv_report(all_results),
            encoding="utf-8",
            newline="",
        )

    elif output_format == OutputFormat.MARKDOWN:
        # Write Markdown format via the shared renderer (see render_markdown_report).
        output_file.write_text(
            render_markdown_report(all_results, action),
            encoding="utf-8",
        )

    elif output_format == OutputFormat.HTML:
        # Write HTML format
        html_lines: list[str] = [
            "<html><head><title>Lintro Report</title></head><body>",
        ]
        html_lines.append("<h1>Lintro Report</h1>")
        html_lines.append("<h2>Summary</h2>")
        html_lines.append("<table border='1'><tr><th>Tool</th><th>Issues</th></tr>")
        for result in all_results:
            safe_name = html.escape(result.name)
            html_lines.append(
                f"<tr><td>{safe_name}</td><td>{_issue_cell(result)}</td></tr>",
            )
        html_lines.append("</table>")
        for result in all_results:
            html_lines.append(
                f"<h3>{html.escape(result.name)} ({_issue_heading(result)})</h3>",
            )
            if _result_has_fix_split(result, action):
                initial = list(result.initial_issues)
                html_lines.append(f"<h4>Detected issues ({len(initial)})</h4>")
                html_lines.append(_HTML_ISSUES_HEADER)
                html_lines.extend(_render_html_issue_rows(initial))
                html_lines.append("</table>")
                remaining = list(result.issues)
                if remaining:
                    html_lines.append(
                        f"<h4>Remaining issues ({len(remaining)})</h4>",
                    )
                    html_lines.append(_HTML_ISSUES_HEADER)
                    html_lines.extend(_render_html_issue_rows(remaining))
                    html_lines.append("</table>")
                else:
                    html_lines.append("<p>All issues were auto-fixed.</p>")
                tool_output = result.output or ""
                if tool_output.strip():
                    html_lines.append("<h4>Tool output</h4>")
                    html_lines.append(f"<pre>{html.escape(tool_output.strip())}</pre>")
            elif result.issues:
                html_lines.append(_HTML_ISSUES_HEADER)
                html_lines.extend(_render_html_issue_rows(result.issues))
                html_lines.append("</table>")
            elif says_no_issues(result):
                html_lines.append("<p>No issues found.</p>")
            html_lines.extend(render_html_notes(result))
        html_lines.append("</body></html>")
        output_file.write_text("\n".join(html_lines), encoding="utf-8")

    elif output_format == OutputFormat.SARIF:
        from lintro.utils.output.sarif import (
            execution_notifications,
            standard_issues_from_results,
            write_sarif,
        )

        enrichment = ai_enrichment or AISarifEnrichment()
        write_sarif(
            standard_issues_from_results(all_results),
            output_path=output_file,
            doc_urls=build_doc_url_map(all_results) or None,
            ai_suggestions=enrichment.suggestions,
            ai_summary=enrichment.summary,
            notifications=execution_notifications(all_results),
        )

    else:
        # Plain or Grid format - write formatted text output
        from lintro.formatters.formatter import format_fix_results

        lines = [f"Lintro {action.value.capitalize()} Report", "=" * 40, ""]
        for result in all_results:
            lines.append(f"{result.name}: {_issue_heading(result)}")
            if _result_has_fix_split(result, action):
                split_output = format_fix_results(
                    detected_issues=list(result.initial_issues),
                    remaining_issues=list(result.issues) if result.issues else None,
                    output_format=output_format,
                    tool_name=result.name,
                )
                if split_output and split_output.strip():
                    lines.append(split_output.strip())
                tool_output = result.output or ""
                if tool_output.strip():
                    lines.append(tool_output.strip())
            else:
                output_text = result.output
                if output_text and output_text.strip():
                    lines.append(output_text.strip())
            lines.extend(render_plain_notes(result))
            lines.append("")
        lines.append(f"Total Issues: {total_issues}")
        if action == Action.FIX:
            lines.append(f"Total Net Resolved: {total_fixed}")
        output_file.write_text("\n".join(lines), encoding="utf-8")


def format_tool_output(
    tool_name: str,
    output: str,
    output_format: str | OutputFormat = "grid",
    issues: Sequence[BaseIssue] | None = None,
    *,
    success: bool | None = None,
    issues_count: int | None = None,
    group_by: str | GroupBy | None = None,
) -> str:
    """Format tool output using the specified format.

    Args:
        tool_name: str: Name of the tool that generated the output.
        output: str: Raw output from the tool.
        output_format: str: Output format (plain, grid, markdown, html, json, csv).
        issues: Sequence[BaseIssue] | None: List of parsed issue objects (optional).
        success: bool | None: Whether the tool run succeeded. When a Bandit
            run succeeds with zero issues, informational (non-JSON) output is
            returned as-is instead of being re-parsed, avoiding parse-error
            noise for clean passes (#1534).
        issues_count: int | None: The tool-reported issue count, used together
            with ``success`` to detect a clean zero-issue pass.
        group_by: Optional grouping strategy. When ``category``, issues are
            sectioned by concern taxonomy instead of fixable status.

    Returns:
        str: Formatted output string.
    """
    output_format = normalize_output_format(output_format)
    group_by_enum = normalize_group_by(group_by) if group_by is not None else None

    # Pytest output is already formatted by build_output_with_failures
    # in pytest_output_processor.py, so return it directly
    if tool_name == ToolName.PYTEST:
        return output if output else ""

    # If parsed issues are provided, use the unified formatter
    if issues:
        if group_by_enum == GroupBy.CATEGORY:
            return format_issues_by_category(
                issues=issues,
                output_format=output_format,
                tool_name=tool_name,
            )

        # Get fixability predicate from registry (O(1) lookup)
        is_fixable = ParserRegistry.get_fixability_predicate(tool_name)

        if output_format != "json" and is_fixable is not None and TABULATE_AVAILABLE:
            # Use unified formatter with built-in fixable grouping
            return format_issues_with_sections(
                issues=issues,
                output_format=output_format,
                group_by_fixable=True,
                tool_name=tool_name,
            )

        # Use unified formatter for all issues
        return format_issues(issues=issues, output_format=output_format)

    if not output or not output.strip():
        return "No issues found."

    # A successful, zero-issue Bandit run with no parsed issues may carry only
    # informational (non-JSON) text. Return it verbatim rather than feeding it
    # to the JSON parser, which would raise and print parse-error noise for a
    # clean pass (#1534). Real failures (success is False) still get parsed so
    # unparseable diagnostic output surfaces as an error (#1044).
    if tool_name == ToolName.BANDIT.value and success and issues_count == 0:
        return output

    # Try to parse the output using registered parser (O(1) lookup)
    # Note: pytest output is already formatted by build_output_with_failures
    # in pytest_output_processor.py, so we skip re-parsing here
    try:
        parsed_issues = ParserRegistry.parse(tool_name, output)
    except ParserError as e:
        # Parsing failed - return error message with raw output for debugging
        return f"Error: {e}\n\nRaw output:\n{output}"

    if parsed_issues:
        if group_by_enum == GroupBy.CATEGORY:
            return format_issues_by_category(
                issues=parsed_issues,
                output_format=output_format,
                tool_name=tool_name,
            )
        return format_issues(issues=parsed_issues, output_format=output_format)

    # Fallback: return the raw output
    return output
