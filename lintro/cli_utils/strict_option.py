"""Shared missing-tool options for ``lintro chk`` and ``lintro fmt``.

``--strict-missing-tools`` fails a run when a selected tool is not installed or
too old. ``--fail-if-no-tool-could-run`` fails only a run in which no tool ran.
The second also counts a tool whose ``node_modules`` are missing; neither
counts a tool that has no project config.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

import click

_F = TypeVar("_F", bound=Callable[..., object])

_HELP: str = (
    "Fail the run (exit 1) when a selected tool is not installed or is below "
    "lintro's minimum version, instead of skipping it. The failing row names "
    "the tool, the reason and an install hint. Tools skipped because no files "
    "matched, or disabled in config, never fail. Overrides "
    "execution.strict_missing_tools for this run."
)


def strict_missing_tools_option(func: _F) -> _F:
    """Attach ``--strict-missing-tools/--no-strict-missing-tools`` to a command.

    The default is ``None`` so an absent flag leaves the configured
    ``execution.strict_missing_tools`` value in charge.

    Args:
        func: Click command callback to decorate.

    Returns:
        The decorated callback, receiving ``strict_missing_tools``.
    """
    decorator = click.option(
        "--strict-missing-tools/--no-strict-missing-tools",
        "strict_missing_tools",
        default=None,
        help=_HELP,
    )
    return decorator(func)


def fail_if_no_tool_could_run_option(func: _F) -> _F:
    """Attach ``--fail-if-no-tool-could-run`` and its negation to a command.

    The default is ``None`` so an absent flag leaves the configured
    ``execution.fail_if_no_tool_could_run`` value in charge.

    Args:
        func: Click command callback to decorate.

    Returns:
        The decorated callback, receiving ``fail_if_no_tool_could_run``.
    """
    decorator = click.option(
        "--fail-if-no-tool-could-run/--no-fail-if-no-tool-could-run",
        "fail_if_no_tool_could_run",
        default=None,
        help=(
            "Fail the run when no tool ran although at least one could not "
            "start (not installed, too old or missing node_modules). A run "
            "with nothing to check still passes. Overrides "
            "execution.fail_if_no_tool_could_run for this run."
        ),
    )
    return decorator(func)
