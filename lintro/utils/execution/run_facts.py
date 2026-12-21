"""Attach the facts of a tool run to its result."""

from __future__ import annotations

import math
from dataclasses import replace

from lintro.models.core.run_facts import RunFacts
from lintro.models.core.tool_result import ToolResult


def _configured_timeout(tool: object) -> float | None:
    """Read the timeout a configured tool will run its commands with.

    Args:
        tool: The configured tool instance, possibly a third-party plugin.

    Returns:
        The ``timeout`` option, or the definition default when the option is
        unset; ``None`` when neither is a finite positive number.
    """
    options = getattr(tool, "options", None)
    raw = options.get("timeout") if isinstance(options, dict) else None
    if raw is None:
        raw = getattr(getattr(tool, "definition", None), "default_timeout", None)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    value = float(raw)
    return value if math.isfinite(value) and value > 0 else None


def with_run_facts(tool: object, result: ToolResult) -> ToolResult:
    """Return ``result`` carrying the facts of the run that produced it.

    A tool that went through execution preparation recorded its own facts.
    Any other tool reports the timeout it was configured with and nothing
    else. A result that already carries facts keeps them.

    Args:
        tool: The configured instance that ran, or ``None`` when the tool
            could not be configured.
        result: The result of the run.

    Returns:
        The result with ``run_facts`` set, or unchanged when nothing is known.
    """
    if result.run_facts is not None or tool is None:
        return result
    facts = getattr(tool, "run_facts", None)
    if not isinstance(facts, RunFacts):
        timeout = _configured_timeout(tool)
        if timeout is None:
            return result
        facts = RunFacts(timeout_budget_seconds=timeout)
    return replace(result, run_facts=facts)
