"""JSON output utilities for Lintro.

This module provides functionality for creating JSON output from tool results.

It exposes a single source of truth for the per-tool JSON object shared by
both serialization paths:

- ``create_json_output`` renders the ``--output-format json`` stdout payload.
- ``lintro.utils.output.file_writer.write_output_file`` renders the
  ``--output <file>`` artifact.

Both build each per-tool object via :func:`serialize_tool_result` so their
schemas cannot silently drift.
"""

import datetime
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from lintro.enums.action import Action, normalize_action
from lintro.enums.tool_result_status import ToolResultStatus
from lintro.formatters.formatter import merge_detected_and_remaining
from lintro.models.core.severity_counts import SeverityCounts, SeverityDelta
from lintro.models.core.tool_outcome import (
    FixMeasured,
    FixPartial,
    FixUnmeasured,
    Skipped,
    TimedOut,
    Unavailable,
    matched_no_files,
)
from lintro.models.core.tool_result import DURATION_PRECISION, ToolResult
from lintro.utils.execution.exit_codes import unknown_residual_tool_names
from lintro.utils.result_reason import (
    incomplete_reason,
    is_partial,
    not_run_reason,
)
from lintro.utils.tool_metadata import (
    NOTES_KEY,
    normalize_tool_metadata,
    tool_diagnostics,
    tool_notes,
)

if TYPE_CHECKING:
    from lintro.parsers.base_issue import BaseIssue


def status_for_tool_result(
    result: ToolResult,
    *,
    issue_count: int | None = None,
) -> ToolResultStatus:
    """Derive public status from validated execution evidence.

    Args:
        result: Frozen result to report.
        issue_count: Optional serialized issue count.

    Returns:
        Stable JSON status for the execution outcome. A tool that checked no
        file (:func:`~lintro.utils.result_reason.not_run_reason`: its file
        discovery matched nothing, or it declined) is ``not_run``, never
        ``ok`` (#3579). Incomplete evidence wins over ``not_run``. A clean
        result of a tool that said it could not check everything is
        ``partial`` (#3989).
    """
    if not_run_reason(result) is not None:
        return ToolResultStatus.NOT_RUN
    outcome = result.outcome
    match outcome.execution:
        case Unavailable():
            return ToolResultStatus.UNAVAILABLE
        case Skipped():
            return ToolResultStatus.SKIPPED
        case _:
            count = outcome.issues_count if issue_count is None else issue_count
            if count or not outcome.success:
                return ToolResultStatus.FAILED
            return (
                ToolResultStatus.PARTIAL if is_partial(result) else ToolResultStatus.OK
            )


def serialize_issue(issue: "BaseIssue") -> dict[str, Any]:
    """Serialize a ``BaseIssue`` to a JSON-safe dictionary.

    Args:
        issue: The issue to serialize.

    Returns:
        Serialized issue data with ``file``, ``line``, ``code`` and
        ``message`` always present, ``doc_url`` included when set, and
        ``path`` included when it is a non-empty string.
    """
    data: dict[str, Any] = {
        "file": issue.file or "",
        "line": issue.line or 0,
        "code": issue.get_code(),
        "message": issue.message or "",
    }
    doc_url = issue.doc_url or ""
    if doc_url:
        data["doc_url"] = doc_url
    raw_path = getattr(issue, "path", "")
    if isinstance(raw_path, str) and raw_path:
        data["path"] = raw_path
    raw_category = issue.category
    if isinstance(raw_category, str) and raw_category:
        data["category"] = raw_category
    return data


def timed_out_tool_names(results: Sequence[ToolResult]) -> list[str]:
    """Collect the names of tools whose execution timed out.

    Used to populate ``summary.timed_out_tools`` in every JSON payload so a
    consumer can classify "the only failure was a timeout" without walking
    ``results`` or regex-matching the human-readable ``output`` string.

    Args:
        results: Tool results from the run, in execution order.

    Returns:
        Tool names that timed out, in execution order and de-duplicated.
        Empty when nothing timed out.
    """
    names: list[str] = []
    for result in results:
        if not isinstance(result.outcome.execution, TimedOut):
            continue
        name = result.name
        if name not in names:
            names.append(name)
    return names


def not_run_tool_names(results: Sequence[ToolResult]) -> list[str]:
    """Collect the names of tools whose status is ``not_run``.

    Used to populate ``summary.not_run_tools`` in every JSON payload, beside
    ``timed_out_tools``, so a consumer counting ``status: "ok"`` results can
    see which tools checked nothing (#3579): file discovery matched nothing,
    or the tool declined.

    Args:
        results: Tool results from the run, in execution order.

    Returns:
        Tool names whose status is ``not_run``, in execution order and
        de-duplicated. Empty when every tool checked something.
    """
    return list(
        dict.fromkeys(
            result.name for result in results if not_run_reason(result) is not None
        ),
    )


def _unavailable_fields(execution: Unavailable) -> dict[str, Any]:
    """Serialize the probe evidence of an unavailable result.

    Args:
        execution: The frozen unavailable outcome.

    Returns:
        ``unavailable`` and ``unavailable_reason``, plus ``probe_failure`` when
        the probe knows its cause and ``probe_seconds`` when it timed out.
    """
    data: dict[str, Any] = {
        "unavailable": True,
        "unavailable_reason": execution.reason,
    }
    if execution.probe_failure is not None:
        data["probe_failure"] = str(execution.probe_failure)
    if execution.probe_seconds is not None:
        data["probe_seconds"] = float(execution.probe_seconds)
    return data


def _not_run_fields(result: ToolResult) -> dict[str, Any]:
    """Serialize why a ``not_run`` result checked no file (#3579).

    Args:
        result: The tool result to serialize.

    Returns:
        ``not_run_reason`` for a ``not_run`` result, else an empty dict.
    """
    reason = not_run_reason(result)
    return {} if reason is None else {"not_run_reason": reason}


def _incomplete_fields(result: ToolResult) -> dict[str, Any]:
    """Serialize why a result is no complete verdict, from its structured fields.

    ``status`` stays ``failed`` for such a result; these fields say why, so a
    consumer need not read it off ``output`` (#3612).

    Args:
        result: The tool result to serialize.

    Returns:
        ``incomplete: true`` and ``incomplete_reason`` for an incomplete
        result, ``partial_coverage: true`` when the tool said it could not
        check everything, with or without findings, and ``diagnostics`` when
        the tool reported any. Like the other collections, an empty
        ``diagnostics`` list is left out.
    """
    data: dict[str, Any] = {}
    reason = incomplete_reason(result)
    if reason is not None:
        data["incomplete"] = True
        data["incomplete_reason"] = reason
    if is_partial(result):
        data["partial_coverage"] = True
    diagnostics = tool_diagnostics(result.metadata)
    if diagnostics:
        data["diagnostics"] = diagnostics
    return data


def verdict_gap_fields(result: ToolResult) -> dict[str, Any]:
    """Serialize what keeps a result from reading as a plain, complete pass.

    The MCP tool summary builds its keys here from the same helpers the
    per-tool JSON object uses, so the two surfaces cannot drift. ``no_files``
    and a top-level ``notes`` are MCP-only; the JSON object keeps its notes
    under ``metadata``.

    Args:
        result: The tool result to serialize.

    Returns:
        ``skipped`` for a skipped tool; ``no_files`` for a tool whose file
        discovery found nothing, so no file got a verdict;
        ``not_run_reason`` for a tool whose status is ``not_run`` (empty
        discovery or a decline);
        ``unavailable``, ``unavailable_reason``
        and any probe evidence for a tool that did not run; ``incomplete``,
        ``incomplete_reason`` and ``diagnostics`` for an incomplete result;
        and ``notes`` when the tool reported any (inputs left out,
        version-lag overrides). Keys with nothing to say are left out, so a
        clean result returns an empty dict.
    """
    data: dict[str, Any] = {}
    execution = result.outcome.execution
    if isinstance(execution, Skipped):
        data["skipped"] = True
    if matched_no_files(result):
        data["no_files"] = True
    data.update(_not_run_fields(result))
    if isinstance(execution, Unavailable):
        data.update(_unavailable_fields(execution))
    data.update(_incomplete_fields(result))
    notes = tool_notes(result.metadata)
    if notes:
        data[NOTES_KEY] = notes
    return data


def _timing_fields(result: ToolResult) -> dict[str, Any]:
    """Serialize when a tool started and how long it ran.

    Both come from the executor's single measurement on the result. A tool
    that did not run (skipped, unavailable, no files) or was never timed
    reports ``null`` for both, which cannot be mistaken for a measured run; a
    crashed or timed-out tool reports its elapsed time.

    Args:
        result: The tool result to serialize.

    Returns:
        ``duration_seconds`` (rounded seconds or ``None``) and ``started_at``
        (ISO 8601 UTC string or ``None``).
    """
    duration = result.measured_duration_seconds
    if duration is None:
        return {"duration_seconds": None, "started_at": None}
    started = result.started_at
    return {
        "duration_seconds": round(float(duration), DURATION_PRECISION),
        "started_at": (
            started.astimezone(datetime.UTC).isoformat()
            if started is not None
            else None
        ),
    }


def serialize_tool_result(
    result: ToolResult,
    *,
    action: Action,
) -> dict[str, Any]:
    """Serialize a single ``ToolResult`` into the shared per-tool JSON object.

    This is the single source of truth for the per-tool schema emitted by both
    the stdout payload (:func:`create_json_output`) and the file artifact
    (``write_output_file``). Keeping both callers on this helper prevents the
    two serializers from drifting.

    The ``issues_count`` is derived from the deduplicated merge of pre-fix and
    remaining issues (``len(merged_issues)``) so it stays consistent with the
    ``issues`` array in fix mode, where ``merge_detected_and_remaining``
    collapses duplicate detected/remaining entries.

    ``timed_out`` reports whether the tool's subprocess exceeded its deadline.
    Per the timeout accounting model in
    :mod:`lintro.tools.core.timeout_utils`, a timeout is an execution failure
    rather than a lint finding, so a timed-out tool serializes
    ``timed_out: true``, ``success: false`` and contributes nothing to
    ``issues_count``.

    Args:
        result: The tool result to serialize.
        action: The action being performed (check, fmt, test).

    Returns:
        The per-tool JSON object: always ``tool``, ``success``,
        ``issues_count``, ``skipped``, ``skip_reason``, ``timed_out``,
        ``output``; plus ``parse_failures_count`` when set, ``execution_failed``
        and ``residual_unknown`` (with its reason) when set,
        ``fixed``/``remaining`` in FIX mode, ``incomplete`` and
        ``incomplete_reason`` for an incomplete result, ``diagnostics`` when
        the tool reported any, ``test_summary`` with a test runner's own
        counts, normalized ``metadata`` when present, and
        ``issues`` when any exist. ``status`` names the execution verdict;
        unavailable results also carry ``unavailable: true`` and
        ``unavailable_reason`` separately from deliberate skip evidence, plus
        ``probe_failure`` (``binary_missing`` or ``probe_timeout``) when the
        probe knows its cause and ``probe_seconds`` when it timed out. The
        last two keys are always ``duration_seconds`` and ``started_at``
        (both ``null`` for a tool that never ran).
    """
    outcome = result.outcome
    execution = outcome.execution
    merged_issues = merge_detected_and_remaining(
        result.initial_issues,
        result.issues,
    )
    data: dict[str, Any] = {
        "tool": result.name,
        "success": outcome.success,
        "issues_count": len(merged_issues),
        "skipped": isinstance(execution, Skipped),
        "skip_reason": execution.reason if isinstance(execution, Skipped) else None,
        "timed_out": isinstance(execution, TimedOut),
        "output": result.output,
    }
    data["status"] = status_for_tool_result(result)
    data.update(_not_run_fields(result))
    if isinstance(execution, Unavailable):
        data.update(_unavailable_fields(execution))
    if result.parse_failures_count is not None:
        data["parse_failures_count"] = result.parse_failures_count
    if result.baselined_count is not None:
        data["baselined_count"] = result.baselined_count
    if result.execution_failed:
        data["execution_failed"] = True
    if result.residual_unknown and action != Action.FIX:
        # A FIX row writes these from its accounting below. Any other row
        # still carries them, so a saved report keeps the result incomplete
        # when it is read back (#3497).
        data["residual_unknown"] = True
        data["residual_unknown_reason"] = result.residual_unknown_reason
    if action == Action.FIX:
        # These keys belong to every FIX row, including check-only tools and
        # legacy results with no fix measurements.
        data.update(net_resolved=0, fixed=0, remaining=0)
        match outcome.accounting:
            case FixUnmeasured(reason=reason):
                # No after-count exists. Keep the public nulls and deprecated
                # ``fixed`` alias of ``net_resolved`` (#1743).
                data["net_resolved"] = None
                data["fixed"] = None
                data["remaining"] = None
                data["residual_unknown"] = True
                data["residual_unknown_reason"] = reason
            case FixMeasured(fixed=fixed, remaining=remaining) | FixPartial(
                fixed=fixed,
                remaining=remaining,
            ):
                # Preserve the legacy wire defaults for partial accounting;
                # they do not turn its missing counters into measurements.
                data["net_resolved"] = fixed if fixed is not None else 0
                data["fixed"] = data["net_resolved"]
                data["remaining"] = remaining if remaining is not None else 0
    if action == Action.FIX and isinstance(execution, Unavailable):
        data.update(net_resolved=None, fixed=None, remaining=None)
    data.update(_incomplete_fields(result))
    summary = result.pytest_summary
    data.update({"test_summary": summary} if summary else {})
    metadata = result.metadata
    if metadata:
        normalized_metadata = normalize_tool_metadata(metadata)
        if normalized_metadata:
            data["metadata"] = normalized_metadata
    if merged_issues:
        data["issues"] = [serialize_issue(issue) for issue in merged_issues]
    # Last, so every key an existing consumer reads keeps its position.
    data.update(_timing_fields(result))
    return data


def create_json_output(
    action: str | Action,
    results: list[ToolResult],
    total_issues: int,
    total_fixed: int,
    total_remaining: int,
    exit_code: int,
    severity_counts: SeverityCounts | None = None,
    severity_delta: SeverityDelta | None = None,
) -> dict[str, Any]:
    """Create JSON output data structure from tool results.

    Args:
        action: The action being performed (check, fmt, test).
        results: List of tool result objects.
        total_issues: Total number of issues found.
        total_fixed: The net resolved figure — issues detected before the
            mutation phase minus the residual measured after it. Serialized
            as ``summary.total_net_resolved``; it is a difference between two
            measurements rather than any tool's own fix count (#1743).
        total_remaining: Total number of issues remaining. In FIX mode this is
            the post-fix remaining count; in CHECK/TEST mode nothing is fixed,
            so it mirrors ``total_issues``.
        exit_code: Exit code for the run.
        severity_counts: Optional issue tallies by normalized severity. When
            provided they are added additively under
            ``summary.severity_counts`` without altering any existing keys.
        severity_delta: Optional change in those tallies since the previous
            recorded run, added under ``summary.severity_delta``. Negative
            values mean fewer issues, which is an improvement.

    Returns:
        Dictionary containing JSON-serializable results and summary data.
    """
    # Normalize action to Action enum if string
    action_enum = normalize_action(action) if isinstance(action, str) else action

    json_data: dict[str, Any] = {
        "results": [],
        "summary": {
            "total_issues": total_issues,
            "total_net_resolved": total_fixed if action_enum == Action.FIX else 0,
            # Deprecated alias of ``total_net_resolved``, carrying the same
            # value so existing consumers keep working.
            "total_fixed": total_fixed if action_enum == Action.FIX else 0,
            # In CHECK/TEST mode nothing is fixed, so remaining mirrors the
            # total issues rather than the misleading constant 0.
            "total_remaining": (
                total_remaining if action_enum == Action.FIX else total_issues
            ),
            # Names of tools whose execution timed out. Timeouts are execution
            # failures, not findings, so they never appear in ``total_issues``;
            # this list is where a consumer reads them instead.
            "timed_out_tools": timed_out_tool_names(results),
            # Names of tools that checked no file (#3579): discovery matched
            # nothing, or they declined. Their ``status`` is ``not_run``; this
            # list saves a consumer the walk over ``results``.
            "not_run_tools": not_run_tool_names(results),
            # Names of tools whose residual the verify pass could not measure
            # (#1743). The two derived totals above leave them out rather
            # than folding a zero in, so this list is what tells a consumer
            # which tools the numbers do not cover.
            "residual_unknown_tools": unknown_residual_tool_names(list(results)),
        },
    }
    # Additive: include the severity tallies under summary when supplied so
    # the existing schema keys remain untouched.
    if any(result.baselined_count is not None for result in results):
        json_data["summary"]["total_baselined"] = sum(
            result.baselined_count or 0 for result in results
        )
    if severity_counts is not None:
        json_data["summary"]["severity_counts"] = severity_counts.to_dict()
    if severity_delta is not None:
        json_data["summary"]["severity_delta"] = severity_delta.to_dict()
    for result in results:
        result_data = serialize_tool_result(result, action=action_enum)
        # Extract AI summary from the first result that has one.
        metadata = result_data.get("metadata")
        if (
            isinstance(metadata, dict)
            and "summary" in metadata
            and "ai_summary" not in json_data
        ):
            json_data["ai_summary"] = metadata["summary"]
        json_data["results"].append(result_data)

    return json_data
