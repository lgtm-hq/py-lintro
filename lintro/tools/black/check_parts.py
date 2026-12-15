"""Result pieces Black's check and fix share across configuration groups."""

from __future__ import annotations

from dataclasses import dataclass

from lintro.models.core.subprocess_result import SubprocessResult
from lintro.parsers.black.black_issue import BlackIssue

BLACK_SILENT_EXIT_NOTE: str = (
    "Black exited with code 1 but printed no report. Black prints nothing "
    "when `quiet = true` is set in [tool.black]; lintro reads Black's "
    "per-file report, so remove that setting to check or format with lintro."
)


def report_output(process: SubprocessResult) -> str:
    """Return Black's report, explaining a verdict that came without one.

    Args:
        process: Native Black result.

    Returns:
        Display output, with a note when exit 1 carried no report at all.
    """
    if process.returncode == 1 and not (process.stdout + process.stderr).strip():
        return f"{process.output.rstrip()}\n{BLACK_SILENT_EXIT_NOTE}"
    return process.output


@dataclass
class LineLengthResult:
    """E501 findings or an explicit reason the supplement was not measured."""

    issues: list[BlackIssue]
    note: str = ""
    failed: bool = False
    timed_out: bool = False
    #: The supplement could not run (ruff missing): E501 was not checked.
    skipped: bool = False


def merge_supplements(parts: list[LineLengthResult]) -> LineLengthResult:
    """Combine the E501 supplements of every configuration group.

    Args:
        parts: One supplement result per group, at least one.

    Returns:
        The only part, or all findings with every note once and a failure,
        timeout or skip if any group had one.
    """
    if len(parts) == 1:
        return parts[0]
    return LineLengthResult(
        issues=[issue for part in parts for issue in part.issues],
        note="\n".join(dict.fromkeys(part.note for part in parts if part.note)),
        failed=any(part.failed for part in parts),
        timed_out=any(part.timed_out for part in parts),
        skipped=any(part.skipped for part in parts),
    )


def joined_output(parts: list[str]) -> str:
    """Join Black's reports of every configuration group.

    Args:
        parts: One native report per group, at least one.

    Returns:
        The only report unchanged, or the non-empty reports one per line.
    """
    if len(parts) == 1:
        return parts[0]
    return "\n".join(part.rstrip() for part in parts if part.strip())


def union_inspected(parts: list[frozenset[str] | None]) -> frozenset[str] | None:
    """Combine per-group inspection evidence.

    Args:
        parts: Each group's confirmed files, or None when it was unknown.

    Returns:
        All confirmed files, or None when any group's evidence is unknown.
    """
    if any(part is None for part in parts):
        return None
    return frozenset().union(*(part for part in parts if part))


@dataclass
class GroupCheck:
    """Black's check of one configuration group and its E501 supplement."""

    success: bool
    output: str
    issues: list[BlackIssue]
    parse_failures: int
    execution_failed: bool
    supplement: LineLengthResult
    inspected: frozenset[str] | None
