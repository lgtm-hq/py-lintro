"""Custom exception types for Lintro."""

from __future__ import annotations


class LintroError(Exception):
    """Base exception for all Lintro-related errors."""


class InvalidToolConfigError(LintroError):
    """Raised when a tool's configuration is invalid."""


class InvalidToolOptionError(LintroError):
    """Raised when invalid options are provided to a tool."""


class ToolExecutionError(LintroError):
    """Raised when a tool fails to execute properly."""


class ToolTimeoutError(LintroError):
    """Raised when a tool execution times out."""


class ParserError(LintroError):
    """Raised when parsing tool output fails."""


class ConfigurationError(LintroError, ValueError):
    """Raised when configuration loading or validation fails.

    Also a ``ValueError`` so existing ``except ValueError`` handlers and
    tests keep working, while CLI commands can catch this type without
    swallowing unrelated runtime ``ValueError``s.
    """


class ToolOptionError(ConfigurationError):
    """Raised when a tool's lintro options fail validation before it runs.

    Covers a ``--tool-options`` value or a ``[tool.lintro.<tool>]`` entry that
    lintro rejects, such as a non-integer ``line_length``. The user's input is
    wrong, so under the detailed exit-code contract the run is a usage error
    (2), not a tool crash (3).
    """


class ToolSelectionError(LintroError, ValueError):
    """Raised when the requested tool selection is not a valid invocation.

    Covers an unknown ``--tools`` name, an advisory tool named for ``chk`` or
    ``fmt``, ``pytest`` named outside ``lintro test`` and a non-fixing tool
    named for ``fmt``: the user's argument is wrong, so under the detailed
    exit-code contract the run is a usage error (2), not a missing verdict
    (#3611). Also a ``ValueError`` so every existing handler still catches it.
    """


class RunAbortedError(LintroError):
    """Raised when a run aborts after its exit code was already decided.

    The AI layer raises it when ``ai.fail_on_ai_error`` re-raises a provider
    failure for a run whose detailed exit code is already 3, so the abort
    does not lower that code to the generic 1 (#3611). The command chainer
    reads :attr:`exit_code` from any exception, and ``lintro check`` exits
    with it.

    Attributes:
        exit_code: The process exit code the aborted run had reached.
    """

    exit_code: int

    def __init__(self, message: str, *, exit_code: int) -> None:
        """Record the message and the exit code to keep.

        Args:
            message: Description of the failure that aborted the run.
            exit_code: The process exit code the run had already reached.
        """
        super().__init__(message)
        self.exit_code = exit_code


class FileAccessError(LintroError):
    """Raised when file access operations fail."""


class UnsafeCommandError(LintroError, ValueError):
    """Raised when lintro refuses to spawn a command it cannot run safely.

    Raised by :func:`lintro.plugins.subprocess_executor.validate_subprocess_command`
    before anything is spawned, for example when ``cmd.exe`` would interpret
    an argument passed to a ``.cmd`` or ``.bat`` tool (#3486). Also a
    ``ValueError`` so every existing ``except ValueError`` handler still
    catches it; the tool executor recognises it and reports the tool run as
    an execution failure rather than a verdict.
    """
