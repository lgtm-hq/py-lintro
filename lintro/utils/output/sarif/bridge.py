"""SARIF bridge: derive SARIF inputs from ``ToolResult`` objects.

``standard_issues_from_results`` normalizes parsed lint issues and has no
dependency on the AI layer, so this module never imports :mod:`lintro.ai`.
Reconstructing the optional AI enrichment (fix suggestions and the run
summary) needs :mod:`lintro.ai.models`, so it lives in
:mod:`lintro.ai.sarif_bridge`; core receives the finished value as the
``ai_enrichment`` argument (issues #724, #1823).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from lintro.enums.tool_result_status import ToolResultStatus
from lintro.utils.findings import Finding, finding_from_issue
from lintro.utils.json_output import status_for_tool_result
from lintro.utils.output.sarif.document import StandardIssue
from lintro.utils.result_reason import is_partial, verdict_gap
from lintro.utils.tool_metadata import tool_diagnostics

if TYPE_CHECKING:
    from lintro.models.core.tool_result import ToolResult
    from lintro.parsers.base_issue import BaseIssue


def standard_issues_from_results(
    all_results: list[ToolResult],
) -> list[StandardIssue]:
    """Extract normalized standard lint issues from ToolResults.

    Reads ``result.issues`` directly (independent of AI metadata) and
    normalizes each ``BaseIssue`` into a ``StandardIssue`` carrying the
    fields required for SARIF standard-mode emission.

    Args:
        all_results: List of tool results carrying parsed lint issues.

    Returns:
        List of normalized standard issues across all results.
    """
    standard_issues: list[StandardIssue] = []
    for result in all_results:
        issues = result.issues
        if not issues:
            continue
        tool_name = str(result.name or "")
        for issue in issues:
            standard_issues.append(
                _to_standard_issue(issue, tool_name=tool_name),
            )
    return standard_issues


def execution_notifications(all_results: list[ToolResult]) -> list[dict[str, Any]]:
    """Build SARIF notifications for tools that were skipped or gave no verdict.

    A tool that was skipped, did not run, matched no files or did not
    complete has no findings to report, and an empty ``results`` array reads
    as a clean scan. Each such tool is reported as an invocation-level
    ``toolExecutionNotifications`` entry instead of a synthetic finding
    (#3556, #3544, #3579). The text is the same
    statement the other report formats print (:func:`verdict_gap`).

    Args:
        all_results: The run's tool results.

    Returns:
        One notification per tool without a complete verdict: ``error`` when
        it fails the run, ``note`` for a tool whose file discovery matched
        nothing (#3579), ``warning`` otherwise. ``properties.status`` is the
        tool's ``status`` from the JSON report (``not_run``, ``skipped``,
        ...). Then one per diagnostic a tool reported about a part it could
        not fully analyse (#3613), located at its file and line when it names
        them: ``error`` beside a failing gap, otherwise ``warning``. Empty
        when every tool completed and none reported a diagnostic.
    """
    notifications: list[dict[str, Any]] = []
    for result in all_results:
        gap = verdict_gap(result)
        if gap is not None:
            status = status_for_tool_result(result)
            if not result.success and not is_partial(result):
                level = "error"
            elif status == ToolResultStatus.NOT_RUN:
                level = "note"
            else:
                level = "warning"
            notifications.append(
                {
                    "level": level,
                    "message": {"text": " ".join(gap)},
                    "properties": {"tool": result.name, "status": str(status)},
                },
            )
        is_failing = gap is not None and not is_partial(result) and not result.success
        diagnostic_level = "error" if is_failing else "warning"
        notifications.extend(
            _diagnostic_notification(
                entry,
                tool=result.name,
                level=diagnostic_level,
            )
            for entry in tool_diagnostics(result.metadata)
        )
    return notifications


def _diagnostic_notification(
    diagnostic: dict[str, str | int],
    *,
    tool: str,
    level: str,
) -> dict[str, Any]:
    """Build the SARIF notification for one tool diagnostic.

    Args:
        diagnostic: A diagnostic as :func:`tool_diagnostics` returns it.
        tool: The tool that reported it.
        level: SARIF notification level.

    Returns:
        The notification, with a location when the diagnostic names a file
        (and its line, when it names one) and the rule id among its
        properties when it names a rule.
    """
    notification: dict[str, Any] = {
        "level": level,
        "message": {"text": f"{diagnostic['type']}: {diagnostic['message']}"},
        "properties": {
            "tool": tool,
            **({"rule_id": diagnostic["rule_id"]} if "rule_id" in diagnostic else {}),
        },
    }
    if "path" in diagnostic:
        # A URI reference: a raw "#" would start a fragment (#3613).
        uri = quote(str(diagnostic["path"]))
        physical: dict[str, Any] = {"artifactLocation": {"uri": uri}}
        if "line" in diagnostic:
            physical["region"] = {"startLine": diagnostic["line"]}
        notification["locations"] = [{"physicalLocation": physical}]
    return notification


def _to_standard_issue(
    issue: BaseIssue,
    *,
    tool_name: str,
) -> StandardIssue:
    """Normalize a single ``BaseIssue`` into a ``StandardIssue``.

    Delegates the extraction to :func:`lintro.utils.findings.finding_from_issue`
    so SARIF and MCP read a ``BaseIssue`` by exactly the same rules;
    ``StandardIssue`` is the SARIF-shaped projection of that canonical
    :class:`~lintro.utils.findings.Finding` (it carries no ``fixable``, and
    names the rule identifier ``code``).

    Args:
        issue: Parsed lint issue to normalize.
        tool_name: Name of the tool that produced the issue.

    Returns:
        Normalized standard issue.
    """
    return _standard_issue_from_finding(
        finding=finding_from_issue(issue=issue, tool_name=tool_name),
    )


def _standard_issue_from_finding(*, finding: Finding) -> StandardIssue:
    """Project a canonical finding onto the SARIF-facing ``StandardIssue``.

    Args:
        finding: The canonical finding.

    Returns:
        Normalized standard issue.
    """
    return StandardIssue(
        tool_name=finding.tool,
        file=finding.file,
        line=finding.line,
        column=finding.column,
        code=finding.rule,
        message=finding.message,
        severity=finding.severity,
        doc_url=finding.doc_url,
    )
