"""Aggregation, severity tallying, and exit-code resolution for a run.

Turns raw tool results into the
:class:`~lintro.models.core.run_artifact.RunArtifact` the render phase
consumes, and re-derives that artifact when a post-execution consumer (today:
the AI layer) mutates the results in place. Split out of the executor as part
of issue #1823.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from lintro.enums.action import Action
from lintro.models.core.run_artifact import RunArtifact
from lintro.models.core.tool_outcome import FixMeasured, FixPartial, FixUnmeasured
from lintro.utils.execution.exit_codes import (
    DEFAULT_EXIT_CODE_FAILURE,
    aggregate_tool_results,
    determine_exit_code,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from lintro.models.core.tool_result import ToolResult
    from lintro.utils.execution.run_context import RunContext

__all__ = [
    "finalize_artifact",
    "refresh_artifact",
    "sequential_totals",
]


def finalize_artifact(
    *,
    ctx: RunContext,
    all_results: list[ToolResult],
    total_issues: int,
    total_fixed: int,
    total_remaining: int,
    paths: Sequence[str] = (".",),
    partial_scan: bool = False,
) -> RunArtifact:
    """Tally the run and resolve its exit code into a :class:`RunArtifact`.

    Args:
        ctx: Shared run context.
        all_results: Every tool result collected during the run.
        total_issues: Aggregated issue count.
        total_fixed: Aggregated fixed count.
        total_remaining: Aggregated remaining count.
        paths: Path arguments measured by this run.
        partial_scan: Whether ``--diff`` or ``--incremental`` was requested.

    Returns:
        RunArtifact: The completed artifact for the render phase.
    """
    from pathlib import Path

    from lintro.utils.meaningful_run import baseline_is_eligible
    from lintro.utils.severity_baseline import (
        read_severity_baseline,
        resolve_log_root,
        severity_baseline_scope,
    )
    from lintro.utils.severity_counts import count_severities

    exit_code = int(
        determine_exit_code(
            action=ctx.action,
            all_results=all_results,
            total_issues=total_issues,
            total_remaining=total_remaining,
            detail=ctx.exit_code_detail,
            fail_unchecked=ctx.fail_if_no_tool_could_run,
        ),
    )

    # Tally what the run actually found, and read the previous run's tally so
    # the renderer can report an exact count delta (issue #1739). The read side
    # uses the same eligibility rule as the write side in
    # ``run_renderer._record_severity_baseline``: a run that must not record a
    # baseline must not compare against one either, or the delta spans two
    # different populations.
    severity_counts = count_severities(all_results)
    eligible = baseline_is_eligible(
        action=ctx.action,
        dry_run_preview=ctx.dry_run_preview,
        tool_results=all_results,
        # Always False here: an early-exit run returns a bare RunArtifact
        # without reaching this function. Named anyway so both call sites pass
        # the same arguments and cannot drift apart.
        early_exit=False,
        partial_scan=partial_scan,
    )
    log_root = resolve_log_root(ctx.output_manager) if eligible else None
    previous_counts = None
    if log_root is not None:
        scope = severity_baseline_scope(paths=paths, tool_results=all_results)
        previous_counts = read_severity_baseline(log_root, scope)

    return RunArtifact(
        tool_results=all_results,
        action=ctx.action,
        workspace_root=Path.cwd(),
        severity_counts=severity_counts,
        previous_severity_counts=previous_counts,
        total_issues=total_issues,
        total_fixed=total_fixed,
        total_remaining=total_remaining,
        exit_code=exit_code,
        dry_run_preview=ctx.dry_run_preview,
        paths=tuple(paths),
        partial_scan=partial_scan,
        exit_code_detail=ctx.exit_code_detail,
        fail_if_no_tool_could_run=ctx.fail_if_no_tool_could_run,
    )


def refresh_artifact(
    artifact: RunArtifact,
    *,
    ctx: RunContext,
    fail_under: float | None = None,
    force_failure: bool = False,
) -> RunArtifact:
    """Re-aggregate and re-tally an artifact whose results were mutated.

    Used after a post-execution consumer (today: the AI layer) has changed the
    tool results in place. The exit code is recomputed from the fresh totals,
    then raised to at least 1 when the consumer demands failure. A detailed
    no-verdict code (3) is kept: a forced failure never lowers it.

    Args:
        artifact: The artifact whose results were mutated.
        ctx: Shared run context.
        fail_under: Ignored. Accepted only so the AI layer's
            :func:`lintro.ai.interface.enhance_artifact` keeps calling this
            without a signature break; the health-score gate it drove was
            deleted in issue #1739. Removed by issue #2360.
        force_failure: Whether the consumer requires a non-zero exit code.

    Returns:
        RunArtifact: A refreshed artifact carrying the new totals and exit code.
    """
    del fail_under
    total_issues, total_fixed, total_remaining = aggregate_tool_results(
        artifact.tool_results,
        ctx.action,
    )
    refreshed = finalize_artifact(
        ctx=ctx,
        all_results=artifact.tool_results,
        total_issues=total_issues,
        total_fixed=total_fixed,
        total_remaining=total_remaining,
        paths=artifact.paths,
        partial_scan=artifact.partial_scan,
    )
    refreshed.python_formatting = artifact.python_formatting
    refreshed.force_failure = artifact.force_failure or force_failure
    if refreshed.force_failure:
        refreshed.exit_code = max(refreshed.exit_code, DEFAULT_EXIT_CODE_FAILURE)
    return refreshed


def sequential_totals(
    all_results: list[ToolResult],
    action: Action,
) -> tuple[int, int, int]:
    """Accumulate totals the way the sequential execution path always has.

    Deliberately distinct from
    :func:`~lintro.utils.execution.exit_codes.aggregate_tool_results`: that
    helper mirrors ``total_issues`` into ``total_remaining`` outside FIX mode,
    which the sequential path has never done. Preserving the difference keeps
    the execute/render split (issue #1823) behaviour-identical.

    Args:
        all_results: Results collected by the sequential execution path.
        action: The action that was executed.

    Returns:
        tuple[int, int, int]: ``(total_issues, total_fixed, total_remaining)``.
    """
    total_issues = 0
    total_fixed = 0
    total_remaining = 0
    for result in all_results:
        outcome = result.outcome
        total_issues += outcome.issues_count
        if action == Action.FIX:
            match outcome.accounting:
                case FixUnmeasured():
                    # Nothing was measured for this tool (#1743).
                    continue
                case FixMeasured(fixed=fixed, remaining=remaining) | FixPartial(
                    fixed=fixed,
                    remaining=remaining,
                ):
                    total_fixed += fixed if fixed is not None else 0
                    total_remaining += remaining if remaining is not None else 0
    return total_issues, total_fixed, total_remaining
