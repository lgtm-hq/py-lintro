"""Exit code determination and result aggregation utilities.

This module provides functions for determining exit codes and aggregating
tool results from linting operations.
"""

from __future__ import annotations

from collections.abc import Sequence

from lintro.enums.action import Action
from lintro.models.core.tool_outcome import (
    FixMeasured,
    FixPartial,
    FixUnmeasured,
    Skipped,
    Unavailable,
)
from lintro.models.core.tool_result import ToolResult
from lintro.utils.meaningful_run import tools_that_left_run_unchecked
from lintro.utils.result_reason import incomplete_reason

# Constants
DEFAULT_EXIT_CODE_SUCCESS: int = 0
DEFAULT_EXIT_CODE_FAILURE: int = 1
#: Exit code for "at least one tool produced no usable verdict", returned only
#: when ``execution.exit_code_detail`` / ``--exit-code-detail`` is on (#3611).
#: 2 stays Click's usage-error code, so the detailed contract skips it.
EXIT_CODE_NO_VERDICT: int = 3
#: Exit code for a bad invocation, matching Click's usage-error code. Under the
#: detailed contract lintro returns it itself for invalid input Click cannot
#: see: a ``--tools`` selection, the lintro config or a named baseline file.
EXIT_CODE_USAGE_ERROR: int = 2
DEFAULT_REMAINING_COUNT: str = "?"


def has_no_verdict(result: ToolResult) -> bool:
    """Whether *result* fails the run without a usable verdict.

    A result has no usable verdict when it blocks the run (its outcome is not
    a success) and either the tool was unavailable under the strict
    missing-tool policy or :func:`~lintro.utils.result_reason.incomplete_reason`
    names a gap: a timeout, an execution failure, an unparsed report, an
    unknown residual, or a failure with no findings to explain it. A gap the
    user downgraded to a warning leaves the result successful, so it never
    counts. ``findings_complete`` is not consulted; it is a legacy default.

    Args:
        result: One tool's result.

    Returns:
        True when the result is a failure that carries no usable verdict.
    """
    if result.outcome.success:
        return False
    return bool(result.unavailable) or incomplete_reason(result) is not None


def failure_exit_code(*, detail: bool) -> int:
    """Return the exit code for a run that stopped before any verdict.

    Args:
        detail: Whether the detailed exit-code contract is on.

    Returns:
        3 under the detailed contract, otherwise 1.
    """
    return EXIT_CODE_NO_VERDICT if detail else DEFAULT_EXIT_CODE_FAILURE


def usage_error_exit_code(*, detail: bool) -> int:
    """Return the exit code for a run stopped by invalid user input.

    Args:
        detail: Whether the detailed exit-code contract is on.

    Returns:
        2 under the detailed contract, otherwise 1.
    """
    return EXIT_CODE_USAGE_ERROR if detail else DEFAULT_EXIT_CODE_FAILURE


def determine_exit_code(
    action: Action,
    all_results: list[ToolResult],
    total_issues: int,
    total_remaining: int,
    *,
    detail: bool = False,
    fail_unchecked: bool = False,
) -> int:
    """Determine final exit code based on results.

    Args:
        action: The action performed (check/fix/test).
        all_results: List of all tool results.
        total_issues: Total issues found.
        total_remaining: Remaining issues after fix.
        detail: Whether the detailed contract is on. When it is, a run in
            which any tool has no usable verdict (see :func:`has_no_verdict`)
            exits 3, which wins over the findings code 1.
        fail_unchecked: Whether a run in which no tool ran although at least
            one could not start fails (#3859).

    Returns:
        Exit code: 0 success, 1 failure, and 3 for no usable verdict when
        ``detail`` is set.
    """
    if detail and any(has_no_verdict(result) for result in all_results):
        return EXIT_CODE_NO_VERDICT
    if fail_unchecked and tools_that_left_run_unchecked(all_results):
        return failure_exit_code(detail=detail)
    exit_code = DEFAULT_EXIT_CODE_SUCCESS

    # Check for tool failures first (applies to all actions)
    # Skipped and no-files outcomes already carry successful non-events.
    if any(not result.outcome.success for result in all_results):
        exit_code = DEFAULT_EXIT_CODE_FAILURE

    # Then check for issues based on action
    if action == Action.FIX:
        if total_remaining > 0:
            exit_code = DEFAULT_EXIT_CODE_FAILURE
    else:  # check
        if total_issues > 0:
            exit_code = DEFAULT_EXIT_CODE_FAILURE

    return exit_code


def aggregate_tool_results(
    results: list[ToolResult],
    action: Action,
) -> tuple[int, int, int]:
    """Aggregate results and compute totals.

    Args:
        results: List of tool results to aggregate.
        action: The action performed (determines which counts to aggregate).

    Returns:
        Tuple of (total_issues, total_fixed, total_remaining). In CHECK/TEST
        mode nothing is fixed, so ``total_remaining`` mirrors ``total_issues``
        rather than the misleading constant 0.

        In FIX mode the two derived totals cover only the tools whose residual
        the verify pass measured. A tool in the third state — residual unknown
        (#1743) — contributes nothing to either, because adding a zero for it
        would present an after-count nobody took. Its *pre-fix* findings still
        reach ``total_issues``: those were measured. Callers that render the
        totals must say how many tools were left out; see
        :func:`unknown_residual_tool_names`.
    """
    total_issues = 0
    total_fixed = 0
    total_remaining = 0

    for result in results:
        outcome = result.outcome
        # Exclude skipped tools from totals
        if isinstance(outcome.execution, (Skipped, Unavailable)):
            continue
        total_issues += outcome.issues_count

        if action == Action.FIX:
            match outcome.accounting:
                case FixUnmeasured():
                    # No measurement exists; the run reports this tool as unknown.
                    continue
                case FixMeasured(fixed=fixed, remaining=remaining) | FixPartial(
                    fixed=fixed,
                    remaining=remaining,
                ):
                    total_fixed += fixed if fixed is not None else 0
                    total_remaining += remaining if remaining is not None else 0

    # Outside FIX mode nothing is fixed; the remaining count is simply the
    # total issues found. Mirroring it here keeps the check-mode JSON summary
    # from reporting "total_remaining": 0 alongside a nonzero "total_issues".
    if action != Action.FIX:
        total_remaining = total_issues

    return total_issues, total_fixed, total_remaining


def unknown_residual_tool_names(results: Sequence[ToolResult]) -> list[str]:
    """Return the tools whose residual the verify pass could not measure.

    The run totals leave these tools out rather than folding a zero in for
    them (#1743), so every surface that renders those totals needs the list to
    say what the numbers do not cover. Without it the TOTALS table reads as a
    measured "0 remaining" for a tool whose own row says "unknown".

    Args:
        results: Every result in the run, in execution order.

    Returns:
        list[str]: Names of the tools in the third state, in run order.
    """
    return [
        result.name
        for result in results
        if isinstance(result.outcome.accounting, FixUnmeasured)
    ]
