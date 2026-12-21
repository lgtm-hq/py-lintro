"""Shapes of the per-tool run observations and timeout-budget warnings."""

from __future__ import annotations

from typing import TypedDict


class ToolObservation(TypedDict):
    """One tool run in the ``--profile`` payload's ``observations`` list.

    Attributes:
        tool: Name of the tool.
        version: Version the version gate read, or ``None``.
        duration_ms: Elapsed milliseconds, or ``None`` for a tool that did
            not run or was not timed.
        timeout_budget_s: Configured timeout of one tool command in seconds,
            or ``None`` when unknown. Reported as configured; never adjusted.
        pct_of_budget: ``duration_ms`` as a percentage of the budget, to one
            decimal place, or ``None`` without a duration or positive budget.
        file_count: Files discovery handed the tool, or ``None``.
        outcome: ``timed_out`` for a timeout, otherwise the ``status`` value
            of the same tool in ``results[]``.
        cache_state: ``cold``, ``warm`` or ``unknown``.
    """

    tool: str
    version: str | None
    duration_ms: int | None
    timeout_budget_s: float | None
    pct_of_budget: float | None
    file_count: int | None
    outcome: str
    cache_state: str


class BudgetWarning(TypedDict):
    """A tool run that used most of its timeout budget.

    Attributes:
        tool: Name of the tool.
        duration_ms: Elapsed milliseconds.
        timeout_budget_s: Configured timeout in seconds.
        pct_of_budget: Percentage of the budget used.
        message: The same facts as one readable line.
    """

    tool: str
    duration_ms: int
    timeout_budget_s: float
    pct_of_budget: float
    message: str
