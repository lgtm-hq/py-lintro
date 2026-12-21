"""Per-tool run observations and timeout-budget warnings.

Both are read off finished :class:`~lintro.models.core.tool_result.ToolResult`
objects and are reporting only. A warning never changes a timeout, retries a
tool or alters the run's exit code, and it keeps no state between runs.

The run renderer adds them to the ``--profile`` payload and the JSON summary.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from lintro.enums.cache_state import CacheState
from lintro.models.core.run_observation import BudgetWarning, ToolObservation
from lintro.models.core.tool_outcome import TimedOut
from lintro.utils.json_output import status_for_tool_result

if TYPE_CHECKING:
    from lintro.models.core.tool_result import ToolResult

# Version of the observation entry schema. Adding a key does not change it.
OBSERVATIONS_VERSION: int = 1

# Percentage of the timeout budget at which a run is reported. The measured
# seconds are compared with it, never the rounded ``pct_of_budget``.
BUDGET_WARNING_PCT: float = 80.0

# Decimal places of ``pct_of_budget``, which is rounded for display only.
_PCT_PRECISION: int = 1

# Outcome of a run that hit its deadline; any other is the result's status.
TIMED_OUT_OUTCOME: str = "timed_out"


def pct_of_budget(
    duration_seconds: float | None,
    timeout_budget_seconds: float | None,
) -> float | None:
    """Express a duration as a percentage of a timeout budget.

    Args:
        duration_seconds: Elapsed seconds, or ``None`` when not measured.
        timeout_budget_seconds: Configured timeout in seconds, or ``None``.

    Returns:
        The percentage to one decimal place, or ``None`` without a duration
        or without a positive budget. It is rounded for display: use
        :func:`reaches_budget_warning` to decide whether a run is reported.
    """
    if duration_seconds is None or timeout_budget_seconds is None:
        return None
    if timeout_budget_seconds <= 0:
        return None
    return round(duration_seconds / timeout_budget_seconds * 100, _PCT_PRECISION)


def reaches_budget_warning(
    duration_seconds: float | None,
    timeout_budget_seconds: float | None,
) -> bool:
    """Tell whether a duration is at least the warning share of a budget.

    The measured seconds are compared, before any rounding. 47.976 seconds of
    a 60 second budget is 79.96%: it displays as ``80.0`` and is not reported.

    Args:
        duration_seconds: Elapsed seconds, or ``None`` when not measured.
        timeout_budget_seconds: Configured timeout in seconds, or ``None``.

    Returns:
        ``True`` at or above the share, ``False`` below it, without a
        duration or without a positive budget.
    """
    if duration_seconds is None or timeout_budget_seconds is None:
        return False
    if timeout_budget_seconds <= 0:
        return False
    # Cross-multiplied so a whole-second boundary needs no division.
    return duration_seconds * 100 >= timeout_budget_seconds * BUDGET_WARNING_PCT


def _timeout_budget(result: ToolResult) -> float | None:
    """Read the configured timeout recorded on a result.

    Args:
        result: A finished tool result.

    Returns:
        The timeout in seconds, or ``None`` when none was recorded.
    """
    facts = result.run_facts
    if facts is None or facts.timeout_budget_seconds is None:
        return None
    return float(facts.timeout_budget_seconds)


def build_observation(result: ToolResult) -> ToolObservation:
    """Build the observation of one tool result.

    Args:
        result: A finished tool result.

    Returns:
        The observation. Facts lintro did not record are ``None`` and the
        cache state is ``unknown``; nothing is estimated.
    """
    facts = result.run_facts
    duration = result.measured_duration_seconds
    budget = _timeout_budget(result)
    timed_out = isinstance(result.outcome.execution, TimedOut)
    return {
        "tool": result.name,
        "version": facts.tool_version if facts is not None else None,
        "duration_ms": None if duration is None else round(duration * 1000),
        "timeout_budget_s": budget,
        "pct_of_budget": pct_of_budget(duration, budget),
        "file_count": facts.file_count if facts is not None else None,
        "outcome": (
            TIMED_OUT_OUTCOME if timed_out else str(status_for_tool_result(result))
        ),
        "cache_state": str(
            facts.cache_state if facts is not None else CacheState.UNKNOWN,
        ),
    }


def build_observations(results: list[ToolResult]) -> list[ToolObservation]:
    """Build one observation per tool result, in the order given.

    Args:
        results: Finished tool results from a run.

    Returns:
        The observations, including tools that were skipped or did not run.
    """
    return [build_observation(result) for result in results]


def build_budget_warnings(results: list[ToolResult]) -> list[BudgetWarning]:
    """List the runs that used at least the warning share of their budget.

    The measured seconds decide, not the rounded values a warning displays.
    A run just under the share can therefore show ``pct_of_budget`` 80.0 in
    its observation and have no warning.

    Args:
        results: Finished tool results from a run.

    Returns:
        One warning per such run, in the order given.
    """
    warnings: list[BudgetWarning] = []
    for result in results:
        if not reaches_budget_warning(
            result.measured_duration_seconds,
            _timeout_budget(result),
        ):
            continue
        observation = build_observation(result)
        pct = observation["pct_of_budget"]
        duration_ms = observation["duration_ms"]
        budget = observation["timeout_budget_s"]
        if pct is None or duration_ms is None or budget is None:
            continue
        tool = observation["tool"]
        warnings.append(
            {
                "tool": tool,
                "duration_ms": duration_ms,
                "timeout_budget_s": budget,
                "pct_of_budget": pct,
                "message": (
                    f"{tool} took {duration_ms / 1000:.2f}s, {pct:.1f}% of its "
                    f"{budget:g}s timeout budget"
                ),
            },
        )
    return warnings


def render_budget_warning_lines(results: list[ToolResult]) -> list[str]:
    """Render the budget warnings as console lines.

    Args:
        results: Finished tool results from a run.

    Returns:
        One ``Timeout budget warning: ...`` line per warning.
    """
    return [
        f"Timeout budget warning: {warning['message']}"
        for warning in build_budget_warnings(results)
    ]
