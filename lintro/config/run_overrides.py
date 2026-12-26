"""Per-invocation overrides of loaded configuration values.

A CLI flag that mirrors a config key has to reach code that reads the loaded
configuration directly, such as the version gate reading
``execution.strict_missing_tools`` while it runs inside a worker thread. The
override is applied to the loaded singleton for the length of one run and
restored afterwards, so an in-process caller (tests, ``lintro fmt , chk``
chaining, the MCP server) never inherits a previous command's flag.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal

from lintro.config.config_loader import get_config

_ExecutionFlag = Literal[
    "strict_missing_tools",
    "exit_code_detail",
    "fail_if_no_tool_could_run",
]


@contextmanager
def _execution_flag_override(
    *,
    name: _ExecutionFlag,
    value: bool | None,
) -> Iterator[None]:
    """Set one boolean ``execution`` key for the length of a run.

    Args:
        name: The ``execution`` key the flag mirrors.
        value: The flag value, or None when the flag was not given, in which
            case configuration decides and nothing is changed.

    Yields:
        None: The run executes inside the override.
    """
    if value is None:
        yield
        return
    execution = get_config().execution
    previous = getattr(execution, name)
    setattr(execution, name, value)
    try:
        yield
    finally:
        setattr(execution, name, previous)


@contextmanager
def strict_missing_tools_override(value: bool | None) -> Iterator[None]:
    """Apply ``--strict-missing-tools`` / ``--no-strict-missing-tools`` to one run.

    Args:
        value: The flag value, or None when neither flag was given, in which
            case configuration decides and nothing is changed.

    Yields:
        None: The run executes inside the override.
    """
    with _execution_flag_override(name="strict_missing_tools", value=value):
        yield


@contextmanager
def exit_code_detail_override(value: bool | None) -> Iterator[None]:
    """Apply ``--exit-code-detail`` / ``--no-exit-code-detail`` to one run.

    Args:
        value: The flag value, or None when neither flag was given, in which
            case ``execution.exit_code_detail`` decides and nothing is changed.

    Yields:
        None: The run executes inside the override.
    """
    with _execution_flag_override(name="exit_code_detail", value=value):
        yield


@contextmanager
def fail_if_no_tool_could_run_override(value: bool | None) -> Iterator[None]:
    """Apply ``--fail-if-no-tool-could-run`` (or its negation) to one run.

    Args:
        value: The flag value, or None when neither flag was given, in which
            case ``execution.fail_if_no_tool_could_run`` decides.

    Yields:
        None: The run executes inside the override.
    """
    with _execution_flag_override(name="fail_if_no_tool_could_run", value=value):
        yield
