"""Read what Semgrep could not analyse, and say so on the result (#3613).

Semgrep reports most problems it met in the report's ``errors`` list. An
``error``-level entry (or one without a level) already fails the run. A
``warn``-level entry means Semgrep ran but did not fully analyse a file or a
rule: the file only partially parsed, did not parse at all, or a rule timed
out, ran out of memory, overflowed the stack or hit the match limit. A file
semgrep could not analyse used to look clean; such entries now make the
result incomplete. Every ``warn``-level type counts, including types this
module does not know, so a new kind of coverage loss is never read as clean.
``info``-level entries say nothing may be wrong and are ignored.

A dataflow (taint) fixpoint timeout is the exception. Semgrep reports it only
in its profiling data, ``time.fixpoint_timeouts``, with ``errors`` empty; the
``time`` section is present without ``--time``. It comes from a fixed CPU
budget per function that no flag controls, so whether it happens depends on
machine load. The policy: lintro fails when the user can configure their way
out of a loss; when the loss depends on timing nobody controls, lintro shows
it and writes nothing from the scan to the baseline, but does not fail.
Acknowledged findings stay suppressed. Fixpoint timeouts therefore fail the
run in neither mode. The profiling data is not a
stable contract, so a block lintro cannot read is a note, not a failure.

The wire names follow ``error_type`` in Semgrep's ``semgrep_output_v1.atd``:
most types are a string (``"Syntax error"``, ``"Timeout"``), and the types
with arguments are a list whose first element names them
(``["PartialParsing", [...]]``).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from lintro.enums.semgrep_enums import SemgrepIncompleteMode
from lintro.models.core.tool_outcome import Checked, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.tools.core.readable_paths import with_unread_paths
from lintro.utils.quoting import clean_line, quote_first_line
from lintro.utils.tool_metadata import (
    ToolDiagnostic,
    ToolNote,
    diagnostic_lines,
    diagnostic_location,
    diagnostic_text,
    positive_line,
    tool_diagnostics,
    with_tool_diagnostics,
    with_tool_notes,
)
from lintro.utils.url_redaction import scrub_urls

#: Semgrep's ``error_severity`` wire names.
_LEVEL_ERROR: str = "error"
_LEVEL_WARN: str = "warn"
_LEVEL_INFO: str = "info"

#: Used when an entry's ``type`` is missing or has an unknown shape.
_UNKNOWN_TYPE: str = "unknown"

#: How a type reads in the summary line, where its wire name reads poorly.
_TYPE_LABELS: Mapping[str, str] = {"PartialParsing": "partial parse"}

#: Longest message quoted on one per-file line.
_MESSAGE_LIMIT: int = 200

#: The rule information a fixpoint timeout carries, only in its message: a
#: ``core_error`` from ``time.fixpoint_timeouts`` has no ``rule_id``.
_FIXPOINT_RULES = re.compile(r"\[rules: (?P<count>\d+), first: (?P<first>[^\]]+)\]")

#: What to try when fixpoint timeouts show up.
_FIXPOINT_ADVICE: str = "try semgrep:jobs=1"


@dataclass(frozen=True)
class SemgrepError:
    """One entry of a Semgrep report's ``errors`` list.

    Attributes:
        type: The error type's wire name, such as ``Timeout``.
        level: ``error``, ``warn`` or ``info``; a missing level reads as
            ``error``.
        message: The message on one line, cleaned of control characters.
        path: The file it concerns, when Semgrep names one.
        rule_id: The rule it concerns, when Semgrep names one.
        line: The line it concerns, when Semgrep names one.
    """

    type: str
    level: str
    message: str
    path: str | None = None
    rule_id: str | None = None
    line: int | None = None

    @property
    def fatal(self) -> bool:
        """Whether the entry fails the run however ``incomplete`` is set.

        Returns:
            True for an ``error``-level entry and for an unknown level.
        """
        return self.level not in (_LEVEL_WARN, _LEVEL_INFO)

    @property
    def coverage_loss(self) -> bool:
        """Whether the entry means part of the scan was not analysed.

        Returns:
            True for a ``warn``-level entry.
        """
        return self.level == _LEVEL_WARN

    def diagnostic(self) -> ToolDiagnostic:
        """Return the entry as a tool diagnostic for the result's metadata.

        Returns:
            The diagnostic; an empty message falls back to the type.
        """
        return ToolDiagnostic(
            type=self.type,
            message=self.message or self.type,
            path=self.path,
            rule_id=self.rule_id,
            line=self.line,
        )


def _text(entry: Mapping[str, Any], key: str) -> str | None:
    """Read a non-empty string field of an error entry.

    Args:
        entry: The error entry.
        key: The field.

    Returns:
        The value, or None when it is missing, empty or not a string.
    """
    value = entry.get(key)
    return value if isinstance(value, str) and value.strip() else None


def _type_name(raw: object) -> str:
    """Read an error type in either of Semgrep's wire shapes.

    Args:
        raw: The entry's ``type``: a string, or a list led by the name.

    Returns:
        The type name, or ``unknown`` for a missing or unreadable type.
    """
    if isinstance(raw, list) and raw:
        raw = raw[0]
    return raw if isinstance(raw, str) and raw.strip() else _UNKNOWN_TYPE


def _shown(value: str, remote_urls: Sequence[str]) -> str:
    """Make a report field safe to show.

    Args:
        value: The field as Semgrep wrote it.
        remote_urls: Rule URLs to scrub.

    Returns:
        One printable line without the rule URLs. Cleaning comes first: an
        escape sequence inside a URL would defeat the scrubber's exact match.
    """
    return scrub_urls(clean_line(value), remote_urls)


def parse_semgrep_error(
    entry: Mapping[str, Any],
    *,
    remote_urls: Sequence[str] = (),
) -> SemgrepError:
    """Read one ``errors`` entry, accepting every shape Semgrep emits.

    Args:
        entry: The entry as decoded from the report.
        remote_urls: Rule URLs to scrub from every shown field.

    Returns:
        The entry; missing fields become None, a missing level ``error``.
    """
    message = " ".join(clean_line(_text(entry, "message") or "").split())
    # Scrubbed before truncation: a cut URL would no longer match.
    message = scrub_urls(message.rstrip(" :"), remote_urls)
    path = _shown(_text(entry, "path") or "", remote_urls)
    rule_id = _shown(_text(entry, "rule_id") or "", remote_urls)
    return SemgrepError(
        type=_shown(_type_name(entry.get("type")), remote_urls) or _UNKNOWN_TYPE,
        level=_text(entry, "level") or _LEVEL_ERROR,
        message=quote_first_line(message, limit=_MESSAGE_LIMIT),
        path=path or None,
        rule_id=rule_id or None,
    )


def parse_core_error(
    entry: Mapping[str, Any],
    *,
    remote_urls: Sequence[str] = (),
) -> SemgrepError:
    """Read one ``core_error`` entry, the shape of ``time.fixpoint_timeouts``.

    A ``core_error`` names its fields differently from an ``errors`` entry:
    ``error_type`` for ``type``, ``severity`` for ``level``, and the file
    under ``location.path`` with its line under ``location.start.line``.

    Args:
        entry: The entry as decoded from the report.
        remote_urls: Rule URLs to scrub from the message, path and rule id.

    Returns:
        The entry, read with the same defaults as :func:`parse_semgrep_error`.
    """
    raw_location = entry.get("location")
    location = raw_location if isinstance(raw_location, Mapping) else {}
    start = location.get("start")
    parsed = parse_semgrep_error(
        {
            "type": entry.get("error_type"),
            "level": entry.get("severity"),
            "message": entry.get("message"),
            "path": _text(location, "path"),
            "rule_id": entry.get("rule_id"),
        },
        remote_urls=remote_urls,
    )
    line = positive_line(start.get("line")) if isinstance(start, Mapping) else None
    return replace(parsed, line=line)


@dataclass(frozen=True)
class FixpointTimeouts:
    """The taint fixpoint timeouts in a report's profiling data.

    Attributes:
        entries: Each timeout lintro could read, in report order.
        unreadable: Whether ``time.fixpoint_timeouts`` had a shape lintro
            cannot read, in whole or in part.
    """

    entries: tuple[SemgrepError, ...] = ()
    unreadable: bool = False


def read_fixpoint_timeouts(
    data: Mapping[str, Any],
    *,
    remote_urls: Sequence[str] = (),
) -> FixpointTimeouts:
    """Read the fixpoint timeouts Semgrep reports only in its profiling data.

    Args:
        data: The decoded report.
        remote_urls: Rule URLs to scrub from each entry.

    Returns:
        The entries lintro could read, and whether any part of
        ``time.fixpoint_timeouts`` was unreadable; a report without either
        field has neither.
    """
    profile = data.get("time")
    if profile is None:
        return FixpointTimeouts()
    if not isinstance(profile, Mapping):
        return FixpointTimeouts(unreadable=True)
    raw = profile.get("fixpoint_timeouts")
    if raw is None:
        return FixpointTimeouts()
    if not isinstance(raw, list):
        return FixpointTimeouts(unreadable=True)
    entries = tuple(
        parse_core_error(entry, remote_urls=remote_urls)
        for entry in raw
        if isinstance(entry, Mapping)
    )
    return FixpointTimeouts(entries=entries, unreadable=len(entries) < len(raw))


def coverage_reason(losses: Sequence[SemgrepError]) -> str:
    """Say in one line how much of the scan Semgrep did not analyse.

    Args:
        losses: The coverage-loss entries; at least one.

    Returns:
        For example ``Semgrep could not fully analyse 2 file(s): 1 partial
        parse, 1 timeout``. Entries naming no file are counted apart.
    """
    files = len({loss.path for loss in losses if loss.path})
    unplaced = sum(1 for loss in losses if not loss.path)
    scope = [f"{files} file(s)"] if files else []
    if unplaced:
        scope.append(f"{unplaced} other part(s)")
    counts = Counter(_TYPE_LABELS.get(loss.type, loss.type.lower()) for loss in losses)
    kinds = ", ".join(f"{count} {kind}" for kind, count in counts.items())
    return f"Semgrep could not fully analyse {' and '.join(scope)}: {kinds}"


def _entry_lines(
    entries: Sequence[SemgrepError],
    *,
    text: Callable[[Mapping[str, str | int]], str] = diagnostic_text,
) -> list[str]:
    """Word entries one per indented line, capped as diagnostics are.

    Args:
        entries: The entries.
        text: How to word one entry's diagnostic.

    Returns:
        One indented line per entry, then how many were left out, if any.
    """
    diagnostics = tool_diagnostics(
        with_tool_diagnostics({}, [entry.diagnostic() for entry in entries]),
    )
    return [f"  {line}" for line in diagnostic_lines(diagnostics, text=text)]


def coverage_lines(losses: Sequence[SemgrepError]) -> list[str]:
    """Name each part Semgrep did not analyse, one line each.

    Args:
        losses: The coverage-loss entries.

    Returns:
        ``<path>: <type> [rule <id>]: <message>`` per entry, indented and
        capped as :func:`diagnostic_lines` caps them.
    """
    return _entry_lines(losses)


def fixpoint_text(diagnostic: Mapping[str, str | int]) -> str:
    """Word one fixpoint timeout as a per-file line.

    A fixpoint timeout names no ``rule_id``; Semgrep gives the rules only in
    its message, as ``[rules: N, first: X]``, so that is what this repeats.

    Args:
        diagnostic: A fixpoint timeout as :func:`tool_diagnostics` returns it.

    Returns:
        ``<path>:<line>: taint analysis of the function here was cut short
        (N rule(s), first: X)``, or Semgrep's message when it carries no rule
        information.
    """
    where = diagnostic_location(diagnostic)
    found = _FIXPOINT_RULES.search(str(diagnostic["message"]))
    if found is None:
        return f"{where}{diagnostic['message']}"
    count = int(found["count"])
    rules = f"{count} rule{'' if count == 1 else 's'}, first: {found['first']}"
    return f"{where}taint analysis of the function here was cut short ({rules})"


def _fixpoint_notes(fixpoints: FixpointTimeouts) -> list[ToolNote]:
    """Say which functions' taint analysis Semgrep cut short, and what helps.

    Args:
        fixpoints: The report's fixpoint timeouts.

    Returns:
        A note for the timeouts and one for an unreadable profiling block;
        none when there is neither.
    """
    notes: list[ToolNote] = []
    entries = fixpoints.entries
    if entries:
        files = len({entry.path for entry in entries if entry.path})
        notes.append(
            ToolNote(
                summary=(
                    f"{len(entries)} fixpoint timeout(s) in {files} file(s); "
                    f"taint analysis was cut short there ({_FIXPOINT_ADVICE})"
                ),
                message="\n".join(
                    [
                        f"Semgrep cut short the taint analysis of {len(entries)} "
                        f"function(s) in {files} file(s); other rules and "
                        "functions still ran:",
                        *_entry_lines(entries, text=fixpoint_text),
                        "These timeouts depend on machine load. Running Semgrep "
                        "with fewer parallel jobs (semgrep:jobs 1 or 2) makes "
                        "them rare. They do not fail the run, and acknowledged "
                        "findings stay suppressed, but the baseline is not "
                        "written or pruned from this scan.",
                    ],
                ),
            ),
        )
    if fixpoints.unreadable:
        notes.append(
            ToolNote(
                summary="fixpoint timeouts unreadable",
                message=(
                    "Fixpoint timeouts could not be read from Semgrep's report "
                    "(time.fixpoint_timeouts has an unexpected shape); the "
                    "baseline is not written or pruned from this scan."
                ),
            ),
        )
    return notes


def _withhold_from_baseline(result: ToolResult) -> ToolResult:
    """Keep a result's pass or fail but mark its coverage as partial.

    Args:
        result: The result.

    Returns:
        The result without an inspected-file count, with incomplete findings
        and ``partial_coverage`` set: the fingerprint baseline is neither
        written nor pruned from it, but still applies to it.
    """
    outcome = result.outcome
    if isinstance(outcome.execution, Checked):
        result = result.with_outcome(
            ToolOutcome(
                execution=Checked(
                    success=outcome.execution.success,
                    inspected_files=None,
                ),
                accounting=outcome.accounting,
                issues_count=outcome.issues_count,
            ),
        )
    return replace(result, findings_complete=False, partial_coverage=True)


def apply_coverage(
    result: ToolResult,
    *,
    errors: Sequence[SemgrepError],
    fixpoints: FixpointTimeouts,
    mode: SemgrepIncompleteMode,
) -> ToolResult:
    """Attach Semgrep's errors to a result and act on lost coverage.

    Every ``error`` and ``warn`` entry, and every fixpoint timeout, becomes a
    diagnostic. When any ``errors`` entry is a coverage loss the baseline is
    never written or pruned from the result: ``fail`` makes it an incomplete
    execution failure that keeps its findings and leads its output with the
    reason and the per-file lines; ``warn`` leaves pass or fail to the result as
    it was and adds a note carrying the same text. Fixpoint timeouts, and a
    profiling block lintro cannot read, fail in neither mode: they add a note
    and mark the coverage partial, so existing acknowledgements still apply.

    Args:
        result: The result built from the report.
        errors: The report's parsed ``errors`` entries.
        fixpoints: The report's fixpoint timeouts.
        mode: The ``incomplete`` option.

    Returns:
        The result with diagnostics and notes, and failed as ``mode`` says.
    """
    diagnostics = [
        *(error.diagnostic() for error in errors if error.level != _LEVEL_INFO),
        *(entry.diagnostic() for entry in fixpoints.entries),
    ]
    notes = _fixpoint_notes(fixpoints)
    result = replace(
        result,
        metadata=with_tool_notes(
            with_tool_diagnostics(result.metadata, diagnostics),
            notes,
        ),
    )
    if notes:
        result = _withhold_from_baseline(result)
    losses = [error for error in errors if error.coverage_loss]
    if not losses:
        return result
    reason = "\n".join([coverage_reason(losses), *coverage_lines(losses)])
    if mode is SemgrepIncompleteMode.FAIL:
        failed = with_unread_paths(result=result, reason=reason)
        if failed.timed_out and not failed.failure_besides_timeout:
            return replace(failed, failure_besides_timeout=coverage_reason(losses))
        return failed
    note = ToolNote(
        summary=(
            f"coverage warning: {len(losses)} part(s) not fully analysed "
            "(semgrep:incomplete=warn)"
        ),
        message=reason,
    )
    return replace(
        _withhold_from_baseline(result),
        metadata=with_tool_notes(result.metadata, [note]),
    )
