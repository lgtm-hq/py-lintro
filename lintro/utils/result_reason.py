"""Name why a tool result is no complete verdict, one shape at a time (#3497).

The AI review lint digest and the advisory runner both report a tool that
did not run or did not complete instead of reading its silence as clean.
They share this module so a result gets the same verdict, and the same
reason, on every surface. It lives in :mod:`lintro.utils` so the advisory
runner, which is in the ``utils`` layer, can use it.

Each incomplete shape gets its own reason rather than the first line of the
tool's output, which for a partial parse is often one of its findings:

- timed out: ``timed out``;
- timed out, and the producer says another part failed for a different
  reason (one batch of trufflehog's batched scan timed out, another failed):
  ``timed out and failed`` with the producer's own summary of the two. A
  result that merely carries ``execution_failed`` beside ``timed_out`` (the
  per-file runner sets both when a file times out) is ``timed out``;
- an execution failure (a refused command, an npx integrity refusal, a
  crash): the first line of the output, which those producers lead with;
- a report that could not be fully parsed: how much of it could not be;
- an unknown residual: ``remaining issues unknown`` and why;
- a failure with no findings to explain it: ``failed with no findings``.

A skipped or unavailable tool is not incomplete: it made no claim either way.
"""

from __future__ import annotations

from lintro.models.core.tool_outcome import Checked, Skipped, matched_no_files
from lintro.models.core.tool_result import ToolResult
from lintro.utils.quoting import quote_first_line
from lintro.utils.tool_metadata import diagnostic_location, tool_diagnostics

__all__ = [
    "DECLINED_REASON",
    "INCOMPLETE_NOTE_PREFIX",
    "NO_FILES_REASON",
    "incomplete_note",
    "incomplete_reason",
    "is_partial",
    "not_run_reason",
    "partial_note",
    "skipped_reason",
    "unavailable_reason",
    "verdict_gap",
]

#: Why a tool whose file discovery matched nothing did not run (#3579). The
#: console summary shows the same words in its Notes column.
NO_FILES_REASON: str = "no files matched"

#: Why a tool that declined to check anything did not run, when its output
#: does not say (#3579).
DECLINED_REASON: str = "the tool declined; nothing was checked"

#: Longest piece of tool output quoted in a reason.
_QUOTE_LIMIT: int = 160


def incomplete_reason(result: ToolResult) -> str | None:
    """Name why *result* is no complete verdict, or None when it is one.

    ``findings_complete`` alone is not consulted: legacy plugins never set
    it, so it would call every one of them incomplete.

    Args:
        result: One tool's result.

    Returns:
        A one-line reason cleaned of terminal control sequences, or None for
        a complete, skipped or unavailable result.
    """
    if result.skipped or result.unavailable:
        return None
    if result.timed_out:
        # Only the producer knows whether something besides the timeout
        # failed; the two flags together do not say so. Its summary is quoted,
        # never the output, whose first line may be another file's finding.
        why = (
            quote_first_line(result.failure_besides_timeout, limit=_QUOTE_LIMIT)
            if result.execution_failed
            else ""
        )
        return _with_detail("timed out and failed", why) if why else "timed out"
    if result.execution_failed:
        line = quote_first_line(result.output, limit=_QUOTE_LIMIT)
        return line or "execution failed"
    if result.parse_failures_count:
        return (
            f"{result.parse_failures_count} part(s) of {result.name}'s output "
            "could not be parsed; its findings are partial"
        )
    if result.residual_unknown:
        why = quote_first_line(result.residual_unknown_reason, limit=_QUOTE_LIMIT)
        return _with_detail("remaining issues unknown", why)
    if not result.success and not result.issues and not result.issues_count:
        line = quote_first_line(result.output, limit=_QUOTE_LIMIT)
        return _with_detail("failed with no findings", line)
    return None


def is_partial(result: ToolResult) -> bool:
    """Whether the tool itself said that it did not check everything (#3989).

    A tool reports that by setting ``partial_coverage`` and naming each gap as a
    diagnostic. Without a named gap, Lintro would only be guessing.

    Args:
        result: One tool's result.

    Returns:
        True for a sound result with a gap, whether or not it has findings.
        An incomplete result is no verdict at all, so it is not partial.
    """
    return (
        result.partial_coverage
        and bool(tool_diagnostics(result.metadata))
        and incomplete_reason(result) is None
    )


def partial_note(result: ToolResult) -> str | None:
    """Name what a tool said it did not fully check (#3989).

    Args:
        result: One tool's result.

    Returns:
        ``"not fully checked: <first place> and <n> more"``, or None for a
        result that is not partial (:func:`is_partial`).
    """
    if not is_partial(result):
        return None
    first, *others = tool_diagnostics(result.metadata)
    place = diagnostic_location(first).removesuffix(": ") or str(first["message"])
    more = f" and {len(others)} more" if others else ""
    return f"not fully checked: {quote_first_line(place, limit=_QUOTE_LIMIT)}{more}"


#: Leads the summary table's note for an incomplete result (#3612).
INCOMPLETE_NOTE_PREFIX: str = "incomplete"


def incomplete_note(result: ToolResult) -> str | None:
    """Word :func:`incomplete_reason` as a summary table note.

    The summary table's Notes column shows this beside a tool's own notes and
    its suppression counts, so an incomplete result says why on the same row
    instead of being guessed from words in its output (#3612).

    Args:
        result: One tool's result.

    Returns:
        ``"incomplete: <reason>"``, or None for a complete, skipped or
        unavailable result.
    """
    reason = incomplete_reason(result)
    return None if reason is None else f"{INCOMPLETE_NOTE_PREFIX}: {reason}"


def residual_unknown_detail(result: ToolResult) -> str:
    """Quote why a fix run's residual is unknown, safe for one table cell.

    Args:
        result: One tool's result.

    Returns:
        The reason's first line with terminal controls removed and its length
        capped, or an empty string when the producer gave none.
    """
    return quote_first_line(result.residual_unknown_reason, limit=_QUOTE_LIMIT)


def _with_detail(reason: str, detail: str) -> str:
    """Append a quoted detail to a reason in parentheses, when there is one.

    Args:
        reason: The fixed reason.
        detail: The cleaned detail, possibly empty.

    Returns:
        ``"reason (detail)"``, or the reason alone when the detail is empty
        or only repeats it.
    """
    return f"{reason} ({detail})" if detail and detail != reason else reason


def unavailable_reason(result: ToolResult) -> str | None:
    """Name why an unavailable tool did not run, or None when it is available.

    Args:
        result: One tool's result.

    Returns:
        ``"unavailable: <reason>"``, or None.
    """
    if not result.unavailable:
        return None
    why = quote_first_line(result.unavailable_reason, limit=_QUOTE_LIMIT)
    return f"unavailable: {why or 'tool not found'}"


#: Longest unavailable reason a report quotes; long enough for a refusal's
#: reason, reference and the command that fixes it.
_REPORT_QUOTE_LIMIT: int = 1000


def skipped_reason(result: ToolResult) -> str | None:
    """Return why a tool was skipped, read from its outcome like the JSON report.

    Args:
        result: One tool's result.

    Returns:
        The skip reason, or None when the tool was not skipped.
    """
    execution = result.outcome.execution
    return execution.reason if isinstance(execution, Skipped) else None


def not_run_reason(result: ToolResult) -> str | None:
    """Name why *result* is NOT RUN: it gave a verdict about no file (#3579).

    This decides the NOT RUN status in every report. Two outcomes qualify:
    file discovery matched nothing (``matched_no_files``), or the tool
    declined after discovery and says it inspected no file
    (``inspected_files=False`` on a successful run with no findings, such as
    import-linter without configuration). Incomplete evidence wins: a result
    :func:`incomplete_reason` names is reported as incomplete, never NOT RUN.
    A skip or an unavailable tool keeps its own status.

    Args:
        result: One tool's result.

    Returns:
        :data:`NO_FILES_REASON` for empty discovery; the first line of the
        tool's output, or :data:`DECLINED_REASON`, for a decline; None for
        any other result.
    """
    if result.skipped or result.unavailable or incomplete_reason(result):
        return None
    if matched_no_files(result):
        return NO_FILES_REASON
    execution = result.outcome.execution
    declined = (
        isinstance(execution, Checked)
        and execution.success
        and execution.inspected_files is False
        and not result.issues_count
        and not result.issues
        and not result.initial_issues
        and not result.initial_issues_count
        and not result.fixed_issues_count
        and not result.remaining_issues_count
    )
    if not declined:
        return None
    return quote_first_line(result.output, limit=_QUOTE_LIMIT) or DECLINED_REASON


def verdict_gap(result: ToolResult) -> tuple[str, str] | None:
    """Say that *result* is no clean verdict, for a report to print.

    A report that printed "No issues found" for a tool that never ran, was
    skipped, or ran without a complete result, read as a clean pass (#3556,
    #3544). Every report format prints this statement instead.

    Args:
        result: One tool's result.

    Returns:
        ``(headline, reason)``: the headline says the tool was skipped, did
        not run or did not complete; the reason is the skip reason, the
        unavailable reason in full, :func:`incomplete_reason`, or
        :func:`not_run_reason` for a tool that checked no file (#3579), or
        :func:`partial_note` for a tool that could not check everything (#3989).
        Incomplete evidence comes before NOT RUN. None for a complete result.
    """
    skipped = skipped_reason(result)
    if skipped is not None:
        why = quote_first_line(skipped, limit=_REPORT_QUOTE_LIMIT)
        return f"{result.name} was skipped, so nothing was checked.", f"Reason: {why}"
    if result.unavailable:
        why = quote_first_line(result.unavailable_reason, limit=_REPORT_QUOTE_LIMIT)
        headline = f"{result.name} did not run, so nothing was checked."
        return headline, f"Reason: {why or 'tool not found'}"
    reason = incomplete_reason(result)
    if reason is not None:
        headline = (
            f"{result.name} could not complete its check; findings are incomplete."
        )
        return headline, f"Reason: {reason}"
    why_not_run = not_run_reason(result)
    if why_not_run is not None:
        headline = f"{result.name} did not run, so nothing was checked."
        return headline, f"Reason: {why_not_run}"
    note = partial_note(result)
    if note is None:
        return None
    return f"{result.name} could not check everything.", f"{note[0].upper()}{note[1:]}."
