"""Reading the commit message for ``commitlint:message_from=stdin`` (#3620)."""

from __future__ import annotations

import io

import pytest
from assertpy import assert_that

from lintro.enums.action import Action
from lintro.enums.commitlint_message_source import STDIN_MESSAGE_OPTION
from lintro.utils.execution.stdin_message import (
    StdinMessage,
    read_stdin_message,
    with_stdin_message,
)
from lintro.utils.tool_options import merge_private_tool_options


class _Stream(io.BytesIO):
    """In-memory stdin that counts reads and can claim to be a terminal."""

    def __init__(self, data: bytes, *, tty: bool = False) -> None:
        """Hold the bytes a run would find on stdin.

        Args:
            data: Bytes to serve.
            tty: Whether the stream claims to be a terminal.
        """
        super().__init__(data)
        self.tty = tty
        self.reads = 0

    def isatty(self) -> bool:
        """Report whether the stream is a terminal.

        Returns:
            The configured answer.
        """
        return self.tty

    def read(self, size: int | None = -1, /) -> bytes:
        """Count the read, then serve the bytes.

        Args:
            size: Bytes to read; -1 or None reads to the end.

        Returns:
            The bytes read.
        """
        self.reads += 1
        return super().read(size)


def _read(
    stream: _Stream,
    *,
    tools: list[str] | None = None,
    message_from: object = "stdin",
    action: Action = Action.CHECK,
) -> StdinMessage:
    """Run the stdin decision for one invocation.

    Args:
        stream: The fake stdin.
        tools: Tools the run will execute; commitlint alone by default.
        message_from: The ``message_from`` value, or None for unset.
        action: The run's action.

    Returns:
        The decision.
    """
    options = {} if message_from is None else {"message_from": message_from}
    return read_stdin_message(
        action=action,
        tools_to_run=["commitlint"] if tools is None else tools,
        commitlint_options=options,
        stream=stream,
    )


def test_message_is_read_once_and_kept_byte_for_byte() -> None:
    """Multiline text, CRLF, a ``#`` line and the trailing newline survive."""
    payload = b"feat: add x\r\n\r\n# not a comment\r\n\r\nBREAKING CHANGE: y\r\n"
    stream = _Stream(payload)

    decision = _read(stream)

    assert_that(decision.message).is_equal_to(payload)
    assert_that(decision.error).is_none()
    assert_that(stream.reads).is_equal_to(1)


@pytest.mark.parametrize(
    ("message_from", "action"),
    [(None, Action.CHECK), ("last", Action.CHECK), ("stdin", Action.FIX)],
    ids=["unset", "last", "fmt-run"],
)
def test_stdin_is_left_alone_outside_stdin_mode(
    message_from: object,
    action: Action,
) -> None:
    """Without stdin mode on a ``chk`` run, lintro never touches its stdin.

    Args:
        message_from: The configured message source.
        action: The run's action.
    """
    stream = _Stream(b"feat: x")

    decision = _read(stream, message_from=message_from, action=action)

    assert_that(decision).is_equal_to(StdinMessage())
    assert_that(stream.reads).is_zero()


def test_mode_value_is_case_insensitive() -> None:
    """``STDIN`` selects stdin mode like ``stdin``."""
    assert_that(_read(_Stream(b"feat: x"), message_from="STDIN").message).is_equal_to(
        b"feat: x",
    )


@pytest.mark.parametrize(
    ("tools", "selected"),
    [
        (["commitlint", "ruff"], "commitlint, ruff"),
        (["ruff"], "ruff"),
        ([], "none"),
    ],
)
def test_other_selection_is_a_usage_error_before_reading(
    tools: list[str],
    selected: str,
) -> None:
    """Stdin mode lints one message, so commitlint must run alone.

    Args:
        tools: The run's tools.
        selected: How the error names them.
    """
    stream = _Stream(b"feat: x")

    decision = _read(stream, tools=tools)

    assert_that(decision.message).is_none()
    assert_that(decision.error).contains("only tool", f"selected: {selected}")
    assert_that(stream.reads).is_zero()


def test_terminal_stdin_fails_without_reading() -> None:
    """A terminal on stdin means nothing was piped; reading would block."""
    stream = _Stream(b"never read", tty=True)

    decision = _read(stream)

    assert_that(decision.error).contains("nothing is piped", "printf")
    assert_that(stream.reads).is_zero()


@pytest.mark.parametrize("payload", [b"", b"\n", b" \r\n\t"])
def test_empty_message_is_a_usage_error(payload: bytes) -> None:
    """An empty or blank message is no commit message to lint.

    Args:
        payload: What was piped.
    """
    decision = _read(_Stream(payload))

    assert_that(decision.message).is_none()
    assert_that(decision.error).contains("empty commit message")


def test_unknown_mode_is_a_usage_error() -> None:
    """A ``message_from`` value that is neither ``last`` nor ``stdin``."""
    decision = _read(_Stream(b"feat: x"), message_from="file")

    assert_that(decision.error).is_equal_to(
        "commitlint:message_from must be one of: last, stdin (got 'file')",
    )


def test_message_reaches_commitlint_as_an_internal_option() -> None:
    """The bytes ride on a key ``--tool-options`` cannot set."""
    options: dict[str, dict[str, object]] = {"commitlint": {"timeout": 5}}

    with_stdin_message(options, b"feat: x\n")
    _, dropped = merge_private_tool_options(
        {"commitlint": {STDIN_MESSAGE_OPTION: "forged"}},
        None,
    )

    assert_that(options["commitlint"]).is_equal_to(
        {"timeout": 5, STDIN_MESSAGE_OPTION: b"feat: x\n"},
    )
    assert_that(dropped).is_equal_to([f"commitlint:{STDIN_MESSAGE_OPTION}"])
