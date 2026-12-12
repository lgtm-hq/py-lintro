"""Read the commit message for ``commitlint:message_from=stdin`` (#3620).

In stdin mode ``lintro chk`` lints one commit message piped to lintro's own
stdin. The run reads that stdin here, once, before any tool starts, and hands
the bytes to the commitlint plugin as an internal tool option. Everything the
user got wrong is decided here too, so it is a usage error rather than a tool
failure: an invalid ``message_from`` value, another tool selected beside
commitlint, a terminal on stdin (nothing was piped, so reading would block) or
an empty message.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import BinaryIO

from lintro.enums.action import Action
from lintro.enums.commitlint_message_source import (
    MESSAGE_FROM_OPTION,
    STDIN_MESSAGE_OPTION,
    CommitlintMessageSource,
    parse_message_source,
)
from lintro.enums.tool_name import ToolName

#: How to call stdin mode, quoted in every usage error it raises.
STDIN_USAGE: str = (
    "printf '%s' \"$MESSAGE\" | lintro chk --tools commitlint "
    f"--tool-options commitlint:{MESSAGE_FROM_OPTION}=stdin"
)


@dataclass(frozen=True)
class StdinMessage:
    """What stdin mode decided for one run.

    Attributes:
        message: The bytes read from stdin, exactly as received, or None when
            stdin mode is off or the run is a usage error.
        error: Why the invocation is a usage error, or None.
    """

    message: bytes | None = None
    error: str | None = None


def read_stdin_message(
    *,
    action: Action,
    tools_to_run: Sequence[str],
    config_options: Mapping[str, object],
    cli_options: Mapping[str, object],
    stream: BinaryIO | None = None,
) -> StdinMessage:
    """Decide whether this run lints a message from stdin, and read it.

    Stdin is read only when stdin mode is on and the selection is valid, and
    then exactly once, to its end.

    Args:
        action: The run's action; only ``chk`` runs commitlint.
        tools_to_run: Tools the run will execute.
        config_options: commitlint's options from ``[tool.lintro.commitlint]``.
        cli_options: commitlint's options from ``--tool-options``, which win.
        stream: Binary stream to read; defaults to lintro's own stdin.

    Returns:
        The message, a usage error, or neither when stdin mode is off.
    """
    from_config = MESSAGE_FROM_OPTION not in cli_options
    raw = {**config_options, **cli_options}.get(MESSAGE_FROM_OPTION)
    if action != Action.CHECK or raw is None:
        return StdinMessage()
    try:
        source = parse_message_source(raw)
    except ValueError as exc:
        return StdinMessage(error=_with_cause(str(exc), from_config=from_config))
    if source is not CommitlintMessageSource.STDIN:
        return StdinMessage()
    error, message = _read_message(tools_to_run=tools_to_run, stream=stream)
    if error is not None:
        return StdinMessage(error=_with_cause(error, from_config=from_config))
    return StdinMessage(message=message)


def _with_cause(error: str, *, from_config: bool) -> str:
    """Name the lintro config as the cause when stdin mode came from it.

    Args:
        error: The usage error.
        from_config: Whether ``message_from`` was set in the config file.

    Returns:
        The error, with the cause appended when it came from the config.
    """
    if not from_config:
        return error
    return (
        f"{error} ({MESSAGE_FROM_OPTION} is set in [tool.lintro.commitlint]; "
        "it is meant for the command line, so remove it there and pass "
        f"--tool-options commitlint:{MESSAGE_FROM_OPTION}=stdin instead)"
    )


def _read_message(
    *,
    tools_to_run: Sequence[str],
    stream: BinaryIO | None,
) -> tuple[str | None, bytes | None]:
    """Check the invocation, then read the message from stdin.

    Args:
        tools_to_run: Tools the run will execute.
        stream: Binary stream to read; defaults to lintro's own stdin.

    Returns:
        A usage error and no message, or no error and the message.
    """
    commitlint = ToolName.COMMITLINT.value
    if list(tools_to_run) != [commitlint]:
        selected = ", ".join(tools_to_run) or "none"
        return (
            f"commitlint:{MESSAGE_FROM_OPTION}=stdin needs commitlint to be "
            f"the only tool in the run (selected: {selected}). "
            f"Run: {STDIN_USAGE}",
            None,
        )

    message = _read_piped(stream)
    if message is None:
        return (
            f"commitlint:{MESSAGE_FROM_OPTION}=stdin reads the commit message "
            "from stdin, but nothing is piped to it. "
            f"Run: {STDIN_USAGE}",
            None,
        )
    # Decode only to judge emptiness, so Unicode-only whitespace counts as
    # empty; the bytes go to commitlint unchanged.
    if not message.decode("utf-8", errors="replace").strip():
        return (
            f"commitlint:{MESSAGE_FROM_OPTION}=stdin received an empty commit "
            f"message on stdin. Run: {STDIN_USAGE}",
            None,
        )
    return None, message


def _read_piped(stream: BinaryIO | None) -> bytes | None:
    """Read everything piped to stdin, or nothing when nothing can be.

    A terminal is never read (that would wait for typing). A missing stdin,
    one replaced by an object without a binary ``buffer``, and a closed or
    detached stream all mean no message was piped, rather than a traceback.

    Args:
        stream: Binary stream to read; defaults to lintro's own stdin.

    Returns:
        The bytes read, or None when there is no readable piped stream.
    """
    if stream is None:
        stream = getattr(sys.stdin, "buffer", None)
    if stream is None:
        return None
    try:
        if stream.isatty():
            return None
        data = stream.read()
    except (OSError, ValueError):
        return None
    return data


def with_stdin_message(
    tool_option_dict: dict[str, dict[str, object]],
    message: bytes,
) -> None:
    """Hand the message read from stdin to the commitlint plugin.

    Args:
        tool_option_dict: The run's merged per-tool options, updated in place.
        message: The bytes read from stdin.
    """
    commitlint = ToolName.COMMITLINT.value
    tool_option_dict.setdefault(commitlint, {})[STDIN_MESSAGE_OPTION] = message
