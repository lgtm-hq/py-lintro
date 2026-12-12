"""Read what Semgrep could not analyse, and say so on the result (#3613).

Semgrep reports most problems it met in the report's ``errors`` list. A
dataflow (taint) fixpoint timeout is the exception: Semgrep reports it only in
the profiling data, ``time.fixpoint_timeouts``, with ``errors`` empty, and the
``time`` section is present without ``--time``. Those entries are read here
too, so a taint analysis Semgrep cut short is not read as complete. An
``error``-level entry (or one without a level) already fails the run. A
``warn``-level entry means Semgrep ran but did not fully analyse a file or a
rule: the file only partially parsed, did not parse at all, or a rule timed
out, ran out of memory, overflowed the stack or hit the match limit. A file
semgrep could not analyse used to look clean; such entries now make the
result incomplete. Every ``warn``-level type counts, including types this
module does not know, so a new kind of coverage loss is never read as clean.
``info``-level entries say nothing may be wrong and are ignored.

The wire names follow ``error_type`` in Semgrep's ``semgrep_output_v1.atd``:
most types are a string (``"Syntax error"``, ``"Timeout"``), and the types
with arguments are a list whose first element names them
(``["PartialParsing", [...]]``).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from lintro.enums.semgrep_enums import SemgrepIncompleteMode
from lintro.models.core.tool_outcome import Checked, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.tools.core.readable_paths import with_unread_paths
from lintro.utils.quoting import quote_first_line
from lintro.utils.tool_metadata import (
    ToolDiagnostic,
    ToolNote,
    diagnostic_lines,
    tool_diagnostics,
    with_tool_diagnostics,
    with_tool_notes,
)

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
    """

    type: str
    level: str
    message: str
    path: str | None = None
    rule_id: str | None = None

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


def parse_semgrep_error(entry: Mapping[str, Any]) -> SemgrepError:
    """Read one ``errors`` entry, accepting every shape Semgrep emits.

    Args:
        entry: The entry as decoded from the report.

    Returns:
        The entry; missing fields become None, a missing level ``error``.
    """
    message = " ".join((_text(entry, "message") or "").split()).rstrip(" :")
    return SemgrepError(
        type=_type_name(entry.get("type")),
        level=_text(entry, "level") or _LEVEL_ERROR,
        message=quote_first_line(message, limit=_MESSAGE_LIMIT),
        path=_text(entry, "path"),
        rule_id=_text(entry, "rule_id"),
    )


def parse_core_error(entry: Mapping[str, Any]) -> SemgrepError:
    """Read one ``core_error`` entry, the shape of ``time.fixpoint_timeouts``.

    A ``core_error`` names its fields differently from an ``errors`` entry:
    ``error_type`` for ``type``, ``severity`` for ``level``, and the file
    under ``location.path``.

    Args:
        entry: The entry as decoded from the report.

    Returns:
        The entry, read with the same defaults as :func:`parse_semgrep_error`.
    """
    location = entry.get("location")
    return parse_semgrep_error(
        {
            "type": entry.get("error_type"),
            "level": entry.get("severity"),
            "message": entry.get("message"),
            "path": (
                _text(location, "path") if isinstance(location, Mapping) else None
            ),
            "rule_id": entry.get("rule_id"),
        },
    )


def profiling_errors(data: Mapping[str, Any]) -> tuple[list[SemgrepError], int]:
    """Read the fixpoint timeouts Semgrep reports only in its profiling data.

    Args:
        data: The decoded report.

    Returns:
        The parsed entries and how many parts of ``time.fixpoint_timeouts``
        were malformed; a report without either field has none of both.
    """
    profile = data.get("time")
    if profile is None:
        return [], 0
    if not isinstance(profile, Mapping):
        return [], 1
    raw = profile.get("fixpoint_timeouts")
    if raw is None:
        return [], 0
    if not isinstance(raw, list):
        return [], 1
    entries = [parse_core_error(entry) for entry in raw if isinstance(entry, Mapping)]
    return entries, len(raw) - len(entries)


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


def coverage_lines(losses: Sequence[SemgrepError]) -> list[str]:
    """Name each part Semgrep did not analyse, one line each.

    Args:
        losses: The coverage-loss entries.

    Returns:
        ``<path>: <type> [rule <id>]: <message>`` per entry, indented and
        capped as :func:`diagnostic_lines` caps them.
    """
    entries = [loss.diagnostic() for loss in losses]
    return [
        f"  {line}"
        for line in diagnostic_lines(
            tool_diagnostics(with_tool_diagnostics({}, entries)),
        )
    ]


def apply_coverage(
    result: ToolResult,
    *,
    errors: Sequence[SemgrepError],
    mode: SemgrepIncompleteMode,
) -> ToolResult:
    """Attach Semgrep's errors to a result and act on lost coverage.

    Every ``error`` and ``warn`` entry becomes a diagnostic. When any entry is
    a coverage loss the result is never baselined: ``fail`` makes it an
    incomplete execution failure that keeps its findings and leads its output
    with the reason and the per-file lines; ``warn`` leaves pass or fail to the
    result as it was and adds a note carrying the same text.

    Args:
        result: The result built from the report.
        errors: The report's parsed error entries.
        mode: The ``incomplete`` option.

    Returns:
        The result with diagnostics, and failed or noted as ``mode`` says.
    """
    diagnostics = [error.diagnostic() for error in errors if error.level != _LEVEL_INFO]
    result = replace(
        result,
        metadata=with_tool_diagnostics(result.metadata, diagnostics),
    )
    losses = [error for error in errors if error.coverage_loss]
    if not losses:
        return result
    reason = "\n".join([coverage_reason(losses), *coverage_lines(losses)])
    if mode is SemgrepIncompleteMode.FAIL:
        return with_unread_paths(result=result, reason=reason)
    outcome = result.outcome
    if isinstance(outcome.execution, Checked):
        # Pass or fail stays with the findings, but the scan is not a
        # complete verdict, so the baseline must refuse it.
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
    note = ToolNote(
        summary=(
            f"coverage warning: {len(losses)} part(s) not fully analysed "
            "(semgrep:incomplete=warn)"
        ),
        message=reason,
    )
    return replace(
        result,
        findings_complete=False,
        metadata=with_tool_notes(result.metadata, [note]),
    )
