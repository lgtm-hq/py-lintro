r"""Piping exact bytes to a tool's stdin through both subprocess layers (#3620).

The child echoes what it read as hex, so a newline, ``\r\n`` or byte the
pipe altered would show up in the comparison.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass

import pytest
from assertpy import assert_that

from lintro.enums.tool_type import ToolType
from lintro.models.core.tool_result import ToolResult
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.protocol import ToolDefinition
from lintro.plugins.subprocess_executor import run_subprocess

#: Child that prints the hex of everything on its stdin.
_ECHO_HEX = "import sys; sys.stdout.write(sys.stdin.buffer.read().hex())"


@dataclass
class _EchoPlugin(BaseToolPlugin):
    """Minimal plugin exposing the protected subprocess wrapper."""

    @property
    def definition(self) -> ToolDefinition:
        """Describe the test plugin.

        Returns:
            A minimal linter definition.
        """
        return ToolDefinition(
            name="echo-stdin",
            description="test plugin",
            can_fix=False,
            tool_type=ToolType.LINTER,
            file_patterns=["*"],
            in_process=False,
        )

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Unused.

        Args:
            paths: Ignored.
            options: Ignored.

        Returns:
            ToolResult: Never returns.

        Raises:
            NotImplementedError: Always.
        """
        raise NotImplementedError


@pytest.mark.parametrize(
    "payload",
    [
        b"feat: add x\n\nbody line one\nbody line two\n",
        b"feat: add x\r\n\r\nbody\r\n",
        b"feat: add x\n\n# not a comment\n",
        b"fix: no trailing newline",
        "feat: café ✓\n".encode(),
    ],
    ids=["multiline", "crlf", "hash-line", "no-trailing-newline", "utf-8"],
)
def test_run_subprocess_pipes_input_bytes_unchanged(payload: bytes) -> None:
    """The child reads exactly the bytes given, line endings included.

    Args:
        payload: Bytes to pipe to the child.
    """
    result = run_subprocess(
        [sys.executable, "-c", _ECHO_HEX],
        timeout=30,
        input_bytes=payload,
    )

    assert_that(bytes.fromhex(result.stdout)).is_equal_to(payload)
    assert_that(result.success).is_true()


def test_run_subprocess_decodes_output_like_text_mode() -> None:
    """With input bytes the output is still text, newlines translated."""
    script = "import sys; sys.stdin.buffer.read(); sys.stdout.buffer.write(b'a\\r\\nb')"

    result = run_subprocess(
        [sys.executable, "-c", script],
        timeout=30,
        input_bytes=b"x",
    )

    assert_that(result.stdout).is_equal_to("a\nb")


def test_run_subprocess_rejects_stdin_handle_with_input_bytes() -> None:
    """A stdin handle and input bytes are two answers to one question."""
    assert_that(run_subprocess).raises(ValueError).when_called_with(
        [sys.executable, "-c", "pass"],
        30,
        None,
        None,
        -3,
        input_bytes=b"x",
    ).contains("stdin and input_bytes")


def test_plugin_wrapper_passes_input_bytes_through() -> None:
    """``_run_subprocess_result`` hands the bytes to the child unchanged."""
    payload = b"feat: add x\r\n\r\n# keep\r\n"

    result = _EchoPlugin()._run_subprocess_result(
        cmd=[sys.executable, "-c", _ECHO_HEX],
        timeout=30,
        input_bytes=payload,
    )

    assert_that(bytes.fromhex(result.stdout)).is_equal_to(payload)
