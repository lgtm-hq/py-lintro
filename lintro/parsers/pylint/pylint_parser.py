"""Parser for pylint ``--output-format=json2`` output.

pylint's ``json2`` reporter emits a single JSON object with a ``messages``
array and a ``statistics`` object. Each message carries the source location
(``path``/``line``/``column``), the message id (``messageId``), the symbolic
name (``symbol``) and the human-readable ``message`` body.

The ``message`` body is preserved verbatim. That matters for
``duplicate-code`` (``R0801``), whose body is a multi-line block naming every
file in the clone set and quoting the duplicated source; rewriting or
collapsing it would throw away the only description of what is duplicated.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

from lintro.parsers.base_parser import extract_int_field, extract_str_field
from lintro.parsers.pylint.pylint_issue import PylintIssue


def _parse_pylint_message(item: dict[str, Any]) -> PylintIssue | None:
    """Convert one pylint ``json2`` message into a :class:`PylintIssue`.

    Args:
        item: One entry of the reporter's ``messages`` array.

    Returns:
        The parsed issue, or None when the entry names no file (pylint never
        emits such a message, so it signals a malformed payload).
    """
    path = extract_str_field(item, ["path", "absolutePath"])
    if not path:
        logger.debug(f"Skipping pylint message without a path: {item!r}")
        return None

    return PylintIssue(
        file=path,
        line=extract_int_field(item, ["line"], default=0) or 0,
        column=extract_int_field(item, ["column"], default=0) or 0,
        # Verbatim: R0801 bodies are multi-line clone reports.
        message=extract_str_field(item, ["message"]),
        code=extract_str_field(item, ["messageId"]),
        symbol=extract_str_field(item, ["symbol"]),
        message_type=extract_str_field(item, ["type"]),
    )


@dataclass(frozen=True)
class PylintReport:
    """A parsed json2 report, with what it takes to judge its completeness.

    Attributes:
        issues: One issue per message that could be parsed.
        dropped: Entries of the ``messages`` array that could not be parsed
            (not an object, or naming no file). Each is a finding lost.
        type_counts: ``statistics.messageTypeCount`` as pylint counted it,
            by category (``fatal``, ``error``, ``warning``, ``refactor``,
            ``convention``, ``info``). Only usable non-negative integer counts
            are kept; a category pylint did not count is absent.
        score: ``statistics.score``, or None when the report carries no
            numeric score.
    """

    issues: list[PylintIssue] = field(default_factory=list)
    dropped: int = 0
    type_counts: dict[str, int] = field(default_factory=dict)
    score: float | None = None


def _statistics(document: dict[str, Any]) -> dict[str, Any]:
    """Return a json2 report's ``statistics`` object.

    Args:
        document: The decoded json2 report.

    Returns:
        The statistics, or an empty mapping when the report carries none.
    """
    statistics = document.get("statistics")
    return statistics if isinstance(statistics, dict) else {}


def _reported_type_counts(statistics: dict[str, Any]) -> dict[str, int]:
    """Read pylint's own count of messages per category.

    Args:
        statistics: The report's ``statistics`` object.

    Returns:
        Each category with a usable non-negative integer count.
    """
    counts = statistics.get("messageTypeCount")
    if not isinstance(counts, dict):
        return {}
    return {
        str(category).lower(): count
        for category, count in counts.items()
        if isinstance(count, int) and not isinstance(count, bool) and count >= 0
    }


def _reported_score(statistics: dict[str, Any]) -> float | None:
    """Read pylint's score from a json2 report.

    Args:
        statistics: The report's ``statistics`` object.

    Returns:
        The score, or None when it is missing or not a number.
    """
    score = statistics.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        return None
    return float(score)


def parse_pylint_report(output: str | None) -> PylintReport:
    """Parse pylint ``json2`` output, counting the records it had to drop.

    Args:
        output: Raw stdout from ``pylint --output-format=json2``.

    Returns:
        The parsed report. Empty output yields an empty report; callers that
        need a report on every run must check for empty output themselves.

    Raises:
        json.JSONDecodeError: If non-empty output is not valid JSON, or is
            JSON that is not a json2 report (no object, or no ``messages``
            array). Callers must surface this rather than reporting a clean
            pass, because an unreadable report is not the same as no findings.
    """
    if not output or not output.strip():
        return PylintReport()

    document = json.loads(output)
    if not isinstance(document, dict):
        raise json.JSONDecodeError(
            "pylint json2 output is not a JSON object",
            output,
            0,
        )

    messages = document.get("messages")
    if not isinstance(messages, list):
        # Every json2 report carries a ``messages`` array, empty on a clean
        # run. A JSON object without one is therefore not a pylint report at
        # all, and treating it as "no findings" would turn an unreadable run
        # into a green result.
        raise json.JSONDecodeError(
            "pylint json2 output has no 'messages' array",
            output,
            0,
        )

    issues: list[PylintIssue] = []
    for item in messages:
        if not isinstance(item, dict):
            logger.debug(f"Skipping non-object pylint message: {item!r}")
            continue
        issue = _parse_pylint_message(item)
        if issue is not None:
            issues.append(issue)
    statistics = _statistics(document)
    return PylintReport(
        issues=issues,
        dropped=len(messages) - len(issues),
        type_counts=_reported_type_counts(statistics),
        score=_reported_score(statistics),
    )


def parse_pylint_output(output: str | None) -> list[PylintIssue]:
    """Parse pylint ``json2`` output into issue objects.

    Args:
        output: Raw stdout from ``pylint --output-format=json2``.

    Returns:
        One :class:`PylintIssue` per reported message; empty when the run was
        clean or produced no output.
    """
    return parse_pylint_report(output).issues
