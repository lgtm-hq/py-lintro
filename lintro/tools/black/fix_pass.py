"""One native Black pass of a fix run, kept honest about what it measured."""

from __future__ import annotations

import subprocess  # nosec B404 - used safely with shell disabled
from dataclasses import replace
from typing import Protocol

from lintro.models.core.subprocess_result import SubprocessResult
from lintro.models.core.tool_outcome import Checked, FixUnmeasured, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.black.black_issue import BlackIssue
from lintro.parsers.black.black_parser import (
    black_report_parse_failures,
    parse_black_output,
)
from lintro.plugins.execution_preparation import PreparedExecution
from lintro.plugins.protocol import ToolDefinition
from lintro.tools.black.check_parts import report_output


class _BlackRunner(Protocol):
    """The part of the Black plugin a fix pass runs through."""

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition."""
        ...

    def _run_subprocess_result(
        self,
        cmd: list[str],
        timeout: float,
        cwd: str | None,
    ) -> SubprocessResult:
        """Run a native command."""
        ...

    def _handle_timeout_error(
        self,
        timeout_val: float,
        initial_count: int | None = None,
        cwd: str | None = None,
    ) -> ToolResult:
        """Build the timeout result."""
        ...


def run_fix_pass(
    plugin: _BlackRunner,
    cmd: list[str],
    *,
    ctx: PreparedExecution,
    files: list[str],
    initial_issues: list[BlackIssue],
    initial_count: int | None = None,
    check: bool = True,
    retained: list[BlackIssue] | None = None,
) -> SubprocessResult | ToolResult:
    """Keep incomplete Black passes from certifying inspection or fix counts.

    Args:
        plugin: The Black plugin that runs the command.
        cmd: Native Black command for this pass.
        ctx: The prepared execution: its timeout is the subprocess deadline and
            its cwd anchors the report's file identities.
        files: Exact file arguments passed to Black, relative to cwd.
        initial_issues: Findings retained from a completed initial check.
        initial_count: Initial count, only when its measurement completed.
        check: Whether exit 1 with findings is a legitimate check verdict.
        retained: Findings to keep if this pass fails, when they differ
            from ``initial_issues`` (a completed diff preview).

    Returns:
        An unmeasured failure retaining native diagnostics and findings,
        or the native result when this pass completed without losing entries.
    """
    kept = list(initial_issues if retained is None else retained)
    try:
        process = plugin._run_subprocess_result(
            cmd=cmd,
            timeout=ctx.timeout,
            cwd=ctx.cwd,
        )
    except subprocess.TimeoutExpired:
        return replace(
            plugin._handle_timeout_error(ctx.timeout, initial_count, ctx.cwd),
            issues_count=len(kept),
            issues=kept,
            initial_issues=initial_issues,
        )
    output = report_output(process)
    issues = parse_black_output(output)
    parse_failures = black_report_parse_failures(
        output,
        issues,
        files=files,
        cwd=ctx.cwd,
    )
    execution_failed = not (
        process.success or (check and process.returncode == 1 and bool(issues))
    )
    if not (execution_failed or parse_failures):
        return process
    # Unknown residuals still carry measured pre-fix findings. Mutation
    # reports describe applied changes, so only read-only reports can add
    # findings. Deduplicate formatting by file without collapsing E501s.
    if check or "--diff" in cmd:
        formatted = {issue.file for issue in kept if not issue.code}
        # A summary-only report names no files, so its entries may be the
        # retained ones. Count only what exceeds them: max(retained, N).
        unknown = [issue for issue in issues if issue.file == "<unknown>"]
        kept.extend(unknown[len(formatted) :])
        for issue in issues:
            if issue.file not in formatted and issue.file != "<unknown>":
                kept.append(issue)
                formatted.add(issue.file)
    return ToolResult.from_outcome(
        ToolOutcome(
            execution=Checked(success=False),
            accounting=FixUnmeasured(
                initial=initial_count,
                reason="Black report incomplete; fix counts unavailable",
            ),
            issues_count=len(kept),
        ),
        name=plugin.definition.name,
        execution_failed=execution_failed,
        parse_failures_count=parse_failures or None,
        output=output,
        issues=kept,
        initial_issues=initial_issues,
        cwd=ctx.cwd,
    )
