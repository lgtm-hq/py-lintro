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
or unreadable file (``F0001``/``F0010``) or a checker crash (``F0002``). It
also means a native gate failed: when ``fail-under`` or ``fail-on`` triggers,
pylint exits with its message status, or 1 when no message set a status bit.
Status 1 is therefore read as a gate only when nothing else could explain it:
a valid report, no fatal message or count, and only ``info`` messages (a
``fail-on`` gate) or none and a score (a ``fail-under`` gate). Bit 32 is a
usage error. A negative status is a signal and anything above 63 is not a
pylint status at all; both mean the process did not finish normally.

A report is also incomplete when pylint's own per-category counts
(``statistics.messageTypeCount``) name more messages than it carries, and
when a file pylint was handed cannot be read: native configuration can
disable the fatal message that would otherwise say so.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence

from lintro.parsers.pylint.pylint_issue import PylintIssue
from lintro.parsers.pylint.pylint_parser import PylintReport
from lintro.tools.core.incomplete_run import malformed_report_reason

#: Exit-status bit pylint sets when it issued a fatal message.
PYLINT_FATAL_BIT: int = 1

#: Exit status pylint uses for a failed ``fail-under``/``fail-on`` gate when no
#: message set a status bit (``msg_status or 1``).
PYLINT_GATE_STATUS: int = 1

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

#: Category of the messages that set no exit-status bit.
_INFO_CATEGORY: str = "info"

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


def unreadable_paths(paths: Iterable[tuple[str, str]]) -> list[str]:
    """Return the handed files that cannot be opened for reading.

    The check opens each file rather than trusting pylint's messages or
    ``modulesLinted``: native configuration can disable the fatal message
    that reports an unreadable file, and the module count is not a file
    count.

    Args:
        paths: ``(path to open, path to name)`` pairs for every file pylint
            was handed.

    Returns:
        The names of the files that are missing or cannot be read.
    """
    unreadable: list[str] = []
    for path, name in paths:
        try:
            with open(path, "rb"):
                pass
        except OSError:
            unreadable.append(name)
    return unreadable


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


def _count_shortfall_reason(report: PylintReport) -> str | None:
    """Name a category whose reported count exceeds the messages carried.

    pylint counts every message it issues. A report carrying fewer messages
    of a category than pylint counted has lost findings, even when one of
    the messages it does carry explains the exit status.

    Args:
        report: The parsed json2 report.

    Returns:
        A reason naming the first short category, or None when no category
        is short.
    """
    parsed = Counter(message_category(issue) for issue in report.issues)
    for category, counted in sorted(report.type_counts.items()):
        if counted > parsed[category]:
            return (
                f"pylint counted {counted} {category} message(s) but its report "
                f"contains {parsed[category]}; its findings are incomplete."
            )
    return None


def is_native_gate(returncode: int, report: PylintReport) -> bool:
    """Report whether status 1 is pylint's own ``fail-under``/``fail-on`` gate.

    The caller has already ruled out fatal messages, fatal counts and lost
    messages. A gate exits ``msg_status or 1``, so status 1 is a gate only
    when no carried message sets a status bit: only ``info`` messages (a
    ``fail-on`` gate such as ``locally-disabled``), or none at all with a
    score (a ``fail-under`` gate).

    Args:
        returncode: pylint's exit status.
        report: The parsed json2 report.

    Returns:
        True for a confirmed native gate failure.
    """
    if returncode != PYLINT_GATE_STATUS:
        return False
    if report.issues:
        return all(message_category(issue) == _INFO_CATEGORY for issue in report.issues)
    return report.score is not None


def status_reason(returncode: int, report: PylintReport) -> str | None:
    """Decode pylint's exit status against the messages it reported.

    Args:
        returncode: pylint's exit status.
        report: The parsed json2 report.

    Returns:
        Why the status shows an incomplete run, or None when the status is
        fully explained by the reported findings or a native gate.
    """
    prefix = f"pylint exited with status {returncode}"
    if returncode < 0:
        return f"{prefix}: it was stopped by signal {-returncode} before finishing."
    if returncode & ~PYLINT_STATUS_MASK:
        return f"{prefix}, which is not a pylint status: the process crashed."
    if returncode & PYLINT_USAGE_ERROR_BIT:
        return f"{prefix}: pylint reported a usage error."
    if returncode & PYLINT_FATAL_BIT and not is_native_gate(returncode, report):
        return (
            f"{prefix}: pylint flagged a fatal condition that neither its "
            "report nor a fail-under or fail-on gate explains; check the "
            "native pylint configuration."
        )
    explained = 0
    for issue in report.issues:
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
    unreadable: Sequence[str] = (),
) -> str | None:
    """Explain why a parsed pylint report does not certify complete findings.

    Args:
        returncode: pylint's exit status.
        report: The parsed json2 report.
        stderr: What pylint printed to standard error.
        unreadable: Handed files that could not be opened for reading.

    Returns:
        The first reason the findings are incomplete, or None when pylint
        finished and analysed every file it was handed.
    """
    if report.dropped:
        return malformed_report_reason("pylint", report.dropped)
    fatal = _fatal_reason(report.issues)
    if fatal is not None:
        return fatal
    shortfall = _count_shortfall_reason(report)
    if shortfall is not None:
        return shortfall
    if _TRACEBACK_HEADER in stderr:
        return "pylint printed a Python traceback; its findings are incomplete."
    if unreadable:
        return (
            f"pylint was handed {len(unreadable)} file(s) that cannot be read, "
            f"such as {unreadable[0]!r}; those files were not analysed."
        )
    return status_reason(returncode, report)
