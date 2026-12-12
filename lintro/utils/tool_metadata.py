"""Core helpers for the tool metadata attached to results.

:attr:`lintro.models.core.tool_result.ToolResult.metadata` carries a plain
JSON-serializable dict. Most of its keys are produced by the AI layer, but the
container itself is not AI-specific — osv-scanner stores its suppression
classifications there with AI fully disabled — so the accessors and the
whitelist normalizer live in core and never import :mod:`lintro.ai`
(issue #724).
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from lintro.models.core.tool_result import ToolResult

#: ``ToolResult.metadata`` key for notes about a complete result: things the
#: reader should know that are neither findings nor a failure, such as
#: osv-scanner's unresolved indirect dependencies. Each entry is a dict with
#: ``summary`` (a few words, for a summary table) and ``message``.
NOTES_KEY: str = "notes"

#: ``ToolResult.metadata`` key naming a below-minimum version that
#: ``LINTRO_ALLOW_VERSION_LAG`` let run (#3556): ``version``, ``minimum`` and
#: ``allowed_by``, so a JSON reader need not parse the note text.
VERSION_LAG_KEY: str = "version_lag"

#: ``ToolResult.metadata`` key for what a tool reported about the parts it
#: could not fully analyse (#3612): each entry has ``type`` and ``message``,
#: plus ``path``, ``line`` and ``rule_id`` when the tool names them. A rule or
#: config error has no path. The JSON output lifts them to a per-tool
#: ``diagnostics`` list.
DIAGNOSTICS_KEY: str = "diagnostics"

#: Most diagnostics a text report lists, one per line, before it says how
#: many it left out; the JSON and SARIF outputs keep every one (#3613).
DIAGNOSTIC_LINE_LIMIT: int = 20


@dataclass(frozen=True)
class ToolNote:
    """One note about a tool's result.

    Attributes:
        summary: A few words for a summary table's Notes column.
        message: The full note.
    """

    summary: str
    message: str


@dataclass(frozen=True)
class ToolDiagnostic:
    """One thing a tool reported about a part it could not fully analyse.

    Attributes:
        type: The tool's name for the problem, such as ``Timeout``.
        message: The tool's message.
        path: The file it concerns, when it concerns one.
        rule_id: The rule it concerns, when it concerns one.
        line: The 1-based line in ``path`` it concerns, when the tool names
            one.
    """

    type: str
    message: str
    path: str | None = None
    rule_id: str | None = None
    line: int | None = None


def with_tool_notes(
    metadata: Mapping[str, Any],
    notes: Sequence[ToolNote],
) -> dict[str, Any]:
    """Return metadata with notes added under :data:`NOTES_KEY`.

    Args:
        metadata: The result's metadata.
        notes: Notes to add; none leaves the metadata unchanged.

    Returns:
        A new metadata dict.
    """
    merged = dict(metadata)
    if notes:
        merged[NOTES_KEY] = [
            *tool_notes(metadata),
            *({"summary": n.summary, "message": n.message} for n in notes),
        ]
    return merged


def tool_notes(metadata: Mapping[str, Any] | None) -> list[dict[str, str]]:
    """Return the well-formed notes in a result's metadata.

    Args:
        metadata: The result's metadata, if any.

    Returns:
        Each note as ``{"summary": ..., "message": ...}``, in order.
    """
    raw = metadata.get(NOTES_KEY) if isinstance(metadata, Mapping) else None
    if not isinstance(raw, list):
        return []
    return [
        {"summary": note["summary"], "message": note["message"]}
        for note in raw
        if isinstance(note, Mapping)
        and isinstance(note.get("summary"), str)
        and isinstance(note.get("message"), str)
        and note["message"].strip()
    ]


def with_tool_diagnostics(
    metadata: Mapping[str, Any],
    diagnostics: Sequence[ToolDiagnostic],
) -> dict[str, Any]:
    """Return metadata with diagnostics added under :data:`DIAGNOSTICS_KEY`.

    Args:
        metadata: The result's metadata.
        diagnostics: Diagnostics to add; none leaves the metadata unchanged.

    Returns:
        A new metadata dict.
    """
    merged = dict(metadata)
    if diagnostics:
        merged[DIAGNOSTICS_KEY] = [
            *tool_diagnostics(metadata),
            *(_diagnostic_dict(diagnostic) for diagnostic in diagnostics),
        ]
    return merged


def _diagnostic_dict(diagnostic: ToolDiagnostic) -> dict[str, str | int]:
    """Serialize a diagnostic, leaving out the fields it does not have.

    Args:
        diagnostic: The diagnostic.

    Returns:
        ``type`` and ``message``, plus ``path``, ``line`` and ``rule_id``
        when set.
    """
    data: dict[str, str | int] = {}
    if diagnostic.path:
        data["path"] = diagnostic.path
    if diagnostic.line is not None:
        data["line"] = diagnostic.line
    if diagnostic.rule_id:
        data["rule_id"] = diagnostic.rule_id
    data["type"] = diagnostic.type
    data["message"] = diagnostic.message
    return data


def tool_diagnostics(
    metadata: Mapping[str, Any] | None,
) -> list[dict[str, str | int]]:
    """Return the well-formed diagnostics in a result's metadata.

    Args:
        metadata: The result's metadata, if any.

    Returns:
        Each diagnostic with string ``type`` and ``message``, plus ``path``
        and ``rule_id`` when they are non-empty strings and ``line`` when it
        is a positive integer, in order.
    """
    raw = metadata.get(DIAGNOSTICS_KEY) if isinstance(metadata, Mapping) else None
    if not isinstance(raw, list):
        return []
    return [
        _diagnostic_dict(
            ToolDiagnostic(
                type=entry["type"],
                message=entry["message"],
                path=_optional_text(entry, "path"),
                rule_id=_optional_text(entry, "rule_id"),
                line=positive_line(entry.get("line")),
            ),
        )
        for entry in raw
        if isinstance(entry, Mapping)
        and isinstance(entry.get("type"), str)
        and isinstance(entry.get("message"), str)
    ]


def positive_line(value: object) -> int | None:
    """Read a 1-based line number.

    Args:
        value: The candidate value.

    Returns:
        The value when it is a positive integer (not a bool), else None.
    """
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def diagnostic_location(diagnostic: Mapping[str, str | int]) -> str:
    """Word where a diagnostic points, as a prefix of a report line.

    Args:
        diagnostic: A diagnostic as :func:`tool_diagnostics` returns it.

    Returns:
        ``<path>:<line>: ``, ``<path>: `` or ``line <line>: ``, or an empty
        string when the diagnostic names neither.
    """
    path = diagnostic.get("path")
    line = diagnostic.get("line")
    if path is not None:
        return f"{path}:{line}: " if line is not None else f"{path}: "
    return f"line {line}: " if line is not None else ""


def diagnostic_text(diagnostic: Mapping[str, str | int]) -> str:
    """Word one tool diagnostic as a line of a report.

    Args:
        diagnostic: A diagnostic as :func:`tool_diagnostics` returns it.

    Returns:
        ``<path>:<line>: <type> [rule <id>]: <message>``, leaving out what it
        lacks.
    """
    rule = f" [rule {diagnostic['rule_id']}]" if "rule_id" in diagnostic else ""
    where = diagnostic_location(diagnostic)
    return f"{where}{diagnostic['type']}{rule}: {diagnostic['message']}"


def diagnostic_lines(
    diagnostics: Sequence[Mapping[str, str | int]],
    *,
    text: Callable[[Mapping[str, str | int]], str] = diagnostic_text,
) -> list[str]:
    """Word diagnostics one per line, capped for a text report.

    Args:
        diagnostics: Diagnostics as :func:`tool_diagnostics` returns them.
        text: How to word one diagnostic; :func:`diagnostic_text` by default.

    Returns:
        ``text`` for the first :data:`DIAGNOSTIC_LINE_LIMIT` entries, then
        one line saying how many were left out, if any.
    """
    lines = [text(entry) for entry in diagnostics[:DIAGNOSTIC_LINE_LIMIT]]
    omitted = len(diagnostics) - DIAGNOSTIC_LINE_LIMIT
    if omitted > 0:
        lines.append(f"... and {omitted} more; the JSON output lists every one")
    return lines


def _optional_text(entry: Mapping[str, Any], key: str) -> str | None:
    """Read an optional string field of a metadata entry.

    Args:
        entry: The metadata entry.
        key: The field to read.

    Returns:
        The field when it is a string, else None.
    """
    value = entry.get(key)
    return value if isinstance(value, str) else None


def get_ai_count(result: ToolResult, key: str) -> int:
    """Get an integer AI metadata count from a result object.

    Falls back from ``applied_count`` to ``fixed_count`` for
    backward compatibility with older metadata.

    Args:
        result: Tool result carrying metadata.
        key: Metadata key to read (e.g. ``"applied_count"``).

    Returns:
        Non-negative integer count, or ``0`` when absent/invalid.
    """
    metadata = result.metadata
    value = metadata.get(key)
    if value is None and key == "applied_count":
        value = metadata.get("fixed_count", 0)
    if value is None:
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def normalize_tool_metadata(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize legacy and current tool metadata into one stable shape.

    A pure ``dict`` -> ``dict`` whitelist: it constructs no AI objects and
    imports nothing from :mod:`lintro.ai`, which is what keeps the JSON
    output path free of AI imports.

    Args:
        raw: Raw metadata dict as attached to a tool result.

    Returns:
        A new dict containing only recognized keys, in their current shape.
    """
    normalized: dict[str, Any] = {}

    summary = raw.get("summary")
    if isinstance(summary, dict):
        normalized["summary"] = summary

    fix_suggestions = raw.get("fix_suggestions")
    if fix_suggestions is None:
        fix_suggestions = raw.get("suggestions")
    if isinstance(fix_suggestions, list):
        normalized["fix_suggestions"] = [
            item for item in fix_suggestions if isinstance(item, dict)
        ]

    fixed_count = raw.get("fixed_count")
    if isinstance(fixed_count, int):
        normalized["fixed_count"] = fixed_count

    applied_count = raw.get("applied_count")
    if isinstance(applied_count, int):
        normalized["applied_count"] = applied_count
    elif isinstance(fixed_count, int):
        normalized["applied_count"] = fixed_count

    verified_count = raw.get("verified_count")
    if isinstance(verified_count, int):
        normalized["verified_count"] = verified_count

    unverified_count = raw.get("unverified_count")
    if isinstance(unverified_count, int):
        normalized["unverified_count"] = unverified_count

    ai_metrics = raw.get("ai_metrics")
    if isinstance(ai_metrics, dict):
        normalized["ai_metrics"] = copy.deepcopy(ai_metrics)

    # Pass through tool-specific metadata (e.g. osv-scanner suppressions)
    suppressions = raw.get("suppressions")
    if isinstance(suppressions, list):
        normalized["suppressions"] = [s for s in suppressions if isinstance(s, dict)]

    notes = tool_notes(raw)
    if notes:
        normalized[NOTES_KEY] = notes

    version_lag = raw.get(VERSION_LAG_KEY)
    if isinstance(version_lag, dict):
        normalized[VERSION_LAG_KEY] = dict(version_lag)

    return normalized
