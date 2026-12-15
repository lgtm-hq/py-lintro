"""Result pieces Black's check and fix share across configuration groups."""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass

from lintro.models.core.subprocess_result import SubprocessResult
from lintro.models.core.tool_outcome import (
    Checked,
    FixPartial,
    FixUnmeasured,
    TimedOut,
    ToolOutcome,
)
from lintro.models.core.tool_result import ToolResult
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


def config_failure_result(
    *,
    name: str,
    message: str,
    cwd: str | None,
    fix: bool,
) -> ToolResult:
    """Fail a run whose Black configuration cannot be used.

    Args:
        name: Tool name.
        message: What is wrong and which file it affects.
        cwd: Working directory of the run.
        fix: Whether this is a fix run, which reports unmeasured accounting.

    Returns:
        An execution failure; nothing was run or formatted.
    """
    accounting = (
        FixUnmeasured(
            initial=None,
            reason="Black configuration unusable; nothing formatted",
        )
        if fix
        else FixPartial()
    )
    return ToolResult.from_outcome(
        ToolOutcome(execution=Checked(success=False), accounting=accounting),
        name=name,
        execution_failed=True,
        output=message,
        cwd=cwd,
    )


def supplement_failure_result(
    *,
    name: str,
    output: str,
    issues: list[BlackIssue],
    supplement: LineLengthResult,
    cwd: str | None,
) -> ToolResult:
    """Abort a fix before any write because an E501 measurement failed.

    Args:
        name: Tool name.
        output: Black's reports joined with the supplement's note.
        issues: Findings measured so far, from every group.
        supplement: The merged supplement that failed.
        cwd: Working directory of the run.

    Returns:
        A failed or timed-out result keeping the pre-fix findings.
    """
    return ToolResult.from_outcome(
        ToolOutcome(
            execution=(
                TimedOut(output) if supplement.timed_out else Checked(success=False)
            ),
            accounting=FixPartial(initial=len(issues)),
            issues_count=len(issues),
        ),
        name=name,
        execution_failed=True,
        output=output,
        issues=issues,
        cwd=cwd,
    )


def unmeasured_e501(
    group_files: Sequence[Sequence[str]],
    checks: Sequence[GroupCheck],
) -> frozenset[tuple[str, str]]:
    """Name the files whose E501 pass did not run.

    Args:
        group_files: Absolute paths of each group's files, in group order.
        checks: Each group's check, in the same order.

    Returns:
        ``(path, "E501")`` for every file of a group whose supplement was
        skipped, so the verify fold keeps those files' earlier E501 findings
        as remaining and replaces every other file's with the measured ones.
    """
    return frozenset(
        (os.path.normpath(file), "E501")
        for files, check in zip(group_files, checks, strict=True)
        if check.supplement.skipped
        for file in files
    )
