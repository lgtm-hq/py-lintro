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
        fatal_count: ``statistics.messageTypeCount.fatal`` as pylint counted
            it, or None when the report does not carry a usable count.
    """

    issues: list[PylintIssue] = field(default_factory=list)
    dropped: int = 0
    fatal_count: int | None = None


def _reported_fatal_count(document: dict[str, Any]) -> int | None:
    """Read pylint's own count of fatal messages from a json2 report.

    Args:
        document: The decoded json2 report.

    Returns:
        The non-negative count, or None when the report carries none.
    """
    statistics = document.get("statistics")
    if not isinstance(statistics, dict):
        return None
    counts = statistics.get("messageTypeCount")
    if not isinstance(counts, dict):
        return None
    fatal = counts.get("fatal")
    if isinstance(fatal, bool) or not isinstance(fatal, int) or fatal < 0:
        return None
    return fatal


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
    return PylintReport(
        issues=issues,
        dropped=len(messages) - len(issues),
        fatal_count=_reported_fatal_count(document),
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
