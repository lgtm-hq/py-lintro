"""Decide whether a pylint run's findings are complete (#3699).

``lintro baseline`` acknowledges a tool's findings only when the tool
certifies them as complete (``findings_complete``). A pylint run qualifies
only when pylint finished and analysed every file it was handed: a clean
report, or a report whose findings explain pylint's exit status.

pylint's exit status is a bit field (``pylint.lint.run``,
``MSG_TYPES_STATUS``)::

    1   fatal message issued
    2   error message issued
    4   warning message issued
    8   refactor message issued
    16  convention message issued
    32  usage error

Bits 2 to 16 are findings and are only trusted when the report carries a
message of that category. Bit 1 means pylint stopped on something: a missing
or unreadable file (``F0001``/``F0010``), a checker crash (``F0002``), or a
``fail-under``/``fail-on`` gate pylint reports with status 1 when no other bit
is set. Bit 32 is a usage error. A negative status is a signal and anything
above 63 is not a pylint status at all; both mean the process did not finish
normally. Every one of those leaves the findings incomplete.
"""

from __future__ import annotations

from collections.abc import Sequence

from lintro.parsers.pylint.pylint_issue import PylintIssue
from lintro.parsers.pylint.pylint_parser import PylintReport
from lintro.tools.core.incomplete_run import malformed_report_reason

#: Exit-status bit pylint sets when it issued a fatal message.
PYLINT_FATAL_BIT: int = 1

#: Exit-status bit pylint sets for a usage error.
PYLINT_USAGE_ERROR_BIT: int = 32

#: Every bit a pylint exit status can carry.
PYLINT_STATUS_MASK: int = 63

#: Exit-status bit pylint sets for each finding category it issued.
PYLINT_FINDING_BITS: dict[str, int] = {
    "error": 2,
    "warning": 4,
    "refactor": 8,
    "convention": 16,
}

#: Message category for each message-id prefix, used when a message carries
#: no ``type``.
_CATEGORY_BY_PREFIX: dict[str, str] = {
    "F": "fatal",
    "E": "error",
    "W": "warning",
    "R": "refactor",
    "C": "convention",
    "I": "info",
}

#: Python's own traceback header. pylint prints it to stderr when it crashes
#: outside a checker, sometimes after a report has already been written.
_TRACEBACK_HEADER: str = "Traceback (most recent call last):"


def message_category(issue: PylintIssue) -> str:
    """Return the pylint category of a message.

    Args:
        issue: A parsed pylint message.

    Returns:
        The lower-case category (``"fatal"``, ``"error"``, ...), taken from
        the message's ``type`` or, when that is missing, from the first letter
        of its message id. Empty when neither identifies one.
    """
    category = issue.message_type.strip().lower()
    if category:
        return category
    return _CATEGORY_BY_PREFIX.get(issue.code.strip()[:1].upper(), "")


def _fatal_reason(issues: Sequence[PylintIssue]) -> str | None:
    """Name the fatal messages in a report, if any.

    Args:
        issues: Parsed pylint messages.

    Returns:
        A reason quoting the first fatal message, or None when there is none.
    """
    fatal = [issue for issue in issues if message_category(issue) == "fatal"]
    if not fatal:
        return None
    first = fatal[0]
    location = f" in {first.file}" if first.file else ""
    lines = first.message.strip().splitlines()
    detail = f": {lines[0]}" if lines else ""
    return (
        f"pylint issued {len(fatal)} fatal message(s) and did not analyse "
        f"every file, such as {first.code or 'a fatal message'}{location}{detail}"
    )


def status_reason(returncode: int, issues: Sequence[PylintIssue]) -> str | None:
    """Decode pylint's exit status against the messages it reported.

    Args:
        returncode: pylint's exit status.
        issues: Parsed pylint messages.

    Returns:
        Why the status shows an incomplete run, or None when the status is
        fully explained by the reported findings.
    """
    prefix = f"pylint exited with status {returncode}"
    if returncode < 0:
        return f"{prefix}: it was stopped by signal {-returncode} before finishing."
    if returncode & ~PYLINT_STATUS_MASK:
        return f"{prefix}, which is not a pylint status: the process crashed."
    if returncode & PYLINT_USAGE_ERROR_BIT:
        return f"{prefix}: pylint reported a usage error."
    if returncode & PYLINT_FATAL_BIT:
        return (
            f"{prefix}: pylint flagged a fatal condition without naming it in "
            "its report. A fail-under or fail-on gate also exits this way; "
            "check the native pylint configuration (including fail-under)."
        )
    explained = 0
    for issue in issues:
        explained |= PYLINT_FINDING_BITS.get(message_category(issue), 0)
    missing = sorted(
        category
        for category, bit in PYLINT_FINDING_BITS.items()
        if returncode & bit and not explained & bit
    )
    if missing:
        return (
            f"{prefix}, which signals {', '.join(missing)} message(s) the report "
            "does not contain. Check the native pylint configuration "
            "(including fail-under)."
        )
    return None


def incomplete_reason(
    *,
    returncode: int,
    report: PylintReport,
    stderr: str,
) -> str | None:
    """Explain why a parsed pylint report does not certify complete findings.

    Args:
        returncode: pylint's exit status.
        report: The parsed json2 report.
        stderr: What pylint printed to standard error.

    Returns:
        The first reason the findings are incomplete, or None when pylint
        finished and analysed every file it was handed.
    """
    if report.dropped:
        return malformed_report_reason("pylint", report.dropped)
    fatal = _fatal_reason(report.issues)
    if fatal is not None:
        return fatal
    if report.fatal_count:
        return (
            f"pylint counted {report.fatal_count} fatal message(s) that its "
            "report does not contain; its findings are incomplete."
        )
    status = status_reason(returncode, report.issues)
    if status is not None:
        return status
    if _TRACEBACK_HEADER in stderr:
        return "pylint printed a Python traceback; its findings are incomplete."
    return None
