"""Canned taplo subprocess results with stdout and stderr kept apart."""

from __future__ import annotations

from lintro.models.core.subprocess_result import SubprocessResult


def taplo_run(success: bool, stderr: str = "", *, stdout: str = "") -> SubprocessResult:
    """Build one taplo invocation's result.

    Taplo writes its logs and diagnostics to stderr; only the ``fmt --diff``
    patch goes to stdout.

    Args:
        success: Whether the invocation exited zero.
        stderr: Logs and diagnostics.
        stdout: The ``--diff`` patch, if any.

    Returns:
        A result exiting 0 or 1 with the combined display output.
    """
    return SubprocessResult(0 if success else 1, stdout, stderr, stdout + stderr)
