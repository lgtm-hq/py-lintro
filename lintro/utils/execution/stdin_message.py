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
    commitlint_options: Mapping[str, object],
    stream: BinaryIO | None = None,
) -> StdinMessage:
    """Decide whether this run lints a message from stdin, and read it.

    Stdin is read only when stdin mode is on and the selection is valid, and
    then exactly once, to its end.

    Args:
        action: The run's action; only ``chk`` runs commitlint.
        tools_to_run: Tools the run will execute.
        commitlint_options: commitlint's effective tool options (config
            values overlaid with ``--tool-options``).
        stream: Binary stream to read; defaults to lintro's own stdin.

    Returns:
        The message, a usage error, or neither when stdin mode is off.
    """
    raw = commitlint_options.get(MESSAGE_FROM_OPTION)
    if action != Action.CHECK or raw is None:
        return StdinMessage()
    try:
        source = parse_message_source(raw)
    except ValueError as exc:
        return StdinMessage(error=str(exc))
    if source is not CommitlintMessageSource.STDIN:
        return StdinMessage()

    commitlint = ToolName.COMMITLINT.value
    if list(tools_to_run) != [commitlint]:
        selected = ", ".join(tools_to_run) or "none"
        return StdinMessage(
            error=(
                f"commitlint:{MESSAGE_FROM_OPTION}=stdin needs commitlint to be "
                f"the only tool in the run (selected: {selected}). "
                f"Run: {STDIN_USAGE}"
            ),
        )

    if stream is None:
        stream = sys.stdin.buffer if sys.stdin is not None else None
    if stream is None or stream.isatty():
        return StdinMessage(
            error=(
                f"commitlint:{MESSAGE_FROM_OPTION}=stdin reads the commit message "
                "from stdin, but nothing is piped to it. "
                f"Run: {STDIN_USAGE}"
            ),
        )
    message = stream.read()
    if not message.strip():
        return StdinMessage(
            error=(
                f"commitlint:{MESSAGE_FROM_OPTION}=stdin received an empty commit "
                f"message on stdin. Run: {STDIN_USAGE}"
            ),
        )
    return StdinMessage(message=message)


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
