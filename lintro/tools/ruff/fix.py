"""Ruff fix execution logic.

Functions for running ruff fix commands and processing results.

Since #1743 the remaining count this module computes is **not** the run's
residual: ``lintro fmt`` discards it and takes the residual from the run-level
verify pass, which alone can see a later tool (black, prettier) undoing ruff's
work. What survives here is the pre-fix measurement — ``initial_issues_count``
and ``initial_issues`` — which the verify pass subtracts from to report what
ruff actually fixed. The counts are still filled in for callers that invoke
``fix()`` directly, outside the executor.
"""

from __future__ import annotations

import subprocess  # nosec B404 - subprocess used safely to execute ruff commands with controlled input
from typing import TYPE_CHECKING

from loguru import logger

from lintro.models.core.tool_outcome import Checked, FixMeasured, TimedOut, ToolOutcome
from lintro.parsers.base_issue import BaseIssue
from lintro.parsers.base_parser import strip_ansi_codes
from lintro.parsers.ruff.ruff_format_issue import RuffFormatIssue
from lintro.parsers.ruff.ruff_parser import (
    parse_ruff_format_check_output,
    parse_ruff_output_with_stats,
)
from lintro.tools.core.incomplete_run import (
    incomplete_run_result,
    tool_message_excerpt,
)
from lintro.tools.core.timeout_utils import create_timeout_result

# Re-exported so callers keep a single source of truth for the default Ruff
# timeout (defined in lintro.tools.ruff.definition). Importing here preserves
# the historical ``from ...ruff.fix import RUFF_DEFAULT_TIMEOUT`` entry point.
from lintro.tools.ruff.definition import RUFF_DEFAULT_TIMEOUT
from lintro.tools.ruff.paths import absolute_issue_paths

if TYPE_CHECKING:
    from lintro.models.core.tool_result import ToolResult
    from lintro.parsers.ruff.ruff_issue import RuffIssue
    from lintro.tools.ruff.definition import RuffPlugin

__all__ = ["RUFF_DEFAULT_TIMEOUT", "execute_ruff_fix"]

DEFAULT_REMAINING_ISSUES_DISPLAY: int = 5


def _lint_report_missing(*, success: bool, output: str) -> bool:
    """Whether a failed ``ruff check`` printed no JSON report at all.

    With ``--output-format json`` Ruff prints a JSON report on every
    completed run and exits 0 or 1. A configuration error, unknown flag or
    panic exits 2 with only its own message (``ruff failed`` ...). A failed
    run whose output does not open a JSON value is therefore Ruff failing to
    run, not a malformed report; the latter keeps its parse-failure count.

    Args:
        success: Whether the command exited 0.
        output: The command's combined output.

    Returns:
        True when the command failed without printing a report.
    """
    if success:
        return False
    return not strip_ansi_codes(output).lstrip().startswith(("[", "{"))


#: First line of Ruff's own message when it cannot run at all, such as a
#: configuration it cannot parse.
RUFF_FAILED_BANNER: str = "ruff failed"


def _format_check_failed_to_run(*, success: bool, output: str) -> bool:
    """Whether ``ruff format --check`` failed without checking any file.

    The exit status alone cannot tell: ``ruff format --check`` exits 2 for a
    file with invalid syntax too, printing an ``invalid-syntax`` diagnostic
    and, when no other file needs reformatting, naming no file. That is a
    normal outcome; the JSON ``ruff check`` stage reports the same syntax
    error as a finding. Only Ruff's own ``ruff failed`` banner, with nothing
    else before it, means Ruff could not run (#3388).

    Args:
        success: Whether the command exited 0.
        output: The command's combined output.

    Returns:
        True when the command failed with Ruff's own failure banner.
    """
    if success:
        return False
    first_line = next(
        (
            line.strip()
            for line in strip_ansi_codes(output).splitlines()
            if line.strip()
        ),
        "",
    )
    return first_line == RUFF_FAILED_BANNER


def _not_run_result(
    *,
    stage: str,
    output: str,
    issues: list[BaseIssue],
    cwd: str | None,
) -> ToolResult:
    """Build the result for a fix run Ruff could not complete.

    Args:
        stage: The Ruff command that failed, e.g. ``ruff check``.
        output: What that command printed.
        issues: Findings an earlier stage really reported.
        cwd: Working directory Ruff ran in.

    Returns:
        An execution failure with unknown inspection quoting Ruff's message.
    """
    reason = (
        f"Ruff could not run ({stage} printed no report): "
        f"{tool_message_excerpt(output)}"
    )
    logger.debug(reason)
    return incomplete_run_result(name="ruff", reason=reason, issues=issues, cwd=cwd)


def execute_ruff_fix(
    tool: RuffPlugin,
    paths: list[str],
) -> ToolResult:
    """Execute ruff fix command and process results.

    Args:
        tool: RuffTool instance
        paths: list[str]: List of file or directory paths to fix.

    Returns:
        ToolResult: ToolResult instance.
    """
    from lintro.models.core.tool_result import ToolResult
    from lintro.tools.ruff.commands import (
        build_ruff_check_command,
        build_ruff_format_command,
    )

    # Delegate file discovery, version checking, cwd computation, and timeout
    # resolution to the shared preparation pipeline so ruff behaves
    # consistently with every other tool plugin. Every ruff subprocess below
    # runs in ``ctx.cwd`` -- the files' project root -- exactly as the check
    # path does: ruff resolves its default ``src`` (and therefore first-party
    # import classification for I001) against its working directory when no
    # ``[tool.ruff]`` config anchors it, so running in the process cwd would
    # make ``lintro fmt`` sort imports differently per invocation directory
    # (#2349).
    ctx = tool.prepare(
        paths=paths,
        options={},
        no_files_message="No files to fix.",
    )
    if isinstance(ctx, ToolResult):
        return ctx

    python_files: list[str] = ctx.files
    timeout: int = int(ctx.timeout)
    overall_success: bool = True
    parse_failures: int = 0

    # First, count issues before fixing
    cmd_check: list[str] = build_ruff_check_command(
        tool=tool,
        files=python_files,
        fix=False,
    )
    success_check: bool = False
    output_check: str = ""
    try:
        success_check, output_check = tool._run_subprocess(
            cmd=cmd_check,
            timeout=timeout,
            cwd=ctx.cwd,
        )
    except subprocess.TimeoutExpired:
        timeout_result = create_timeout_result(
            tool=tool,
            timeout=timeout,
            cmd=cmd_check,
        )
        return ToolResult.from_outcome(
            ToolOutcome(
                execution=TimedOut(timeout_result.output),
                issues_count=timeout_result.issues_count,
            ),
            name=tool.definition.name,
            issues=timeout_result.issues,
            parse_failures_count=parse_failures,
            cwd=ctx.cwd,
        )
    if _lint_report_missing(success=success_check, output=output_check):
        # A broken config fails every stage the same way; nothing was fixed
        # and no file was inspected (#3388).
        return _not_run_result(
            stage="ruff check",
            output=output_check,
            issues=[],
            cwd=ctx.cwd,
        )
    initial_lint_issues, parse_failures = parse_ruff_output_with_stats(
        output=output_check,
    )
    initial_issues: list[BaseIssue] = list(initial_lint_issues)
    initial_count: int = len(initial_issues)

    # Also check formatting issues before fixing
    initial_format_count: int = 0
    format_files: list[str] = []
    if tool.options.get("format", False):
        format_cmd_check: list[str] = build_ruff_format_command(
            tool=tool,
            files=python_files,
            check_only=True,
        )
        success_format_check: bool = False
        output_format_check: str = ""
        try:
            success_format_check, output_format_check = tool._run_subprocess(
                cmd=format_cmd_check,
                timeout=timeout,
                cwd=ctx.cwd,
            )
        except subprocess.TimeoutExpired:
            timeout_msg = (
                f"Ruff execution timed out ({timeout}s limit exceeded).\n\n"
                "This may indicate:\n"
                "  - Large codebase taking too long to process\n"
                "  - Need to increase timeout via --tool-options ruff:timeout=N"
            )
            return ToolResult.from_outcome(
                ToolOutcome(
                    execution=TimedOut(timeout_msg),
                    accounting=FixMeasured(
                        initial=initial_count,
                        fixed=0,
                        remaining=initial_count,
                    ),
                    issues_count=initial_count,
                ),
                name=tool.definition.name,
                # A timeout is an execution failure, not a finding: only
                # genuine pre-timeout issues are counted.
                # Include any lint issues found before timeout
                issues=initial_issues,
                parse_failures_count=parse_failures,
                cwd=ctx.cwd,
            )
        format_files = parse_ruff_format_check_output(output=output_format_check)
        if not format_files and _format_check_failed_to_run(
            success=success_format_check,
            output=output_format_check,
        ):
            return _not_run_result(
                stage="ruff format --check",
                output=output_format_check,
                issues=initial_issues,
                cwd=ctx.cwd,
            )
        initial_format_count = len(format_files)
        # Record the formatting findings as issues, not just as a count. The
        # run-level verify pass (#1743) derives its residual from
        # ``initial_issues`` for every file it did not re-check, so a finding
        # that exists only as a number would silently become "fixed" whenever
        # the pass cannot run.
        initial_issues.extend(
            RuffFormatIssue(file=path)
            for path in absolute_issue_paths(files=format_files, cwd=ctx.cwd)
        )

    # Track initial totals separately for accurate fixed/remaining math
    total_initial_count: int = initial_count + initial_format_count

    # Optionally run ruff check --fix (lint fixes)
    remaining_issues: list[RuffIssue] = []
    remaining_count = 0
    success: bool = True  # Default to True when lint_fix is disabled
    if tool.options.get("lint_fix", True):
        cmd: list[str] = build_ruff_check_command(
            tool=tool,
            files=python_files,
            fix=True,
        )
        output: str = ""
        try:
            success, output = tool._run_subprocess(
                cmd=cmd,
                timeout=timeout,
                cwd=ctx.cwd,
            )
        except subprocess.TimeoutExpired:
            timeout_msg = (
                f"Ruff execution timed out ({timeout}s limit exceeded).\n\n"
                "This may indicate:\n"
                "  - Large codebase taking too long to process\n"
                "  - Need to increase timeout via --tool-options ruff:timeout=N"
            )
            return ToolResult.from_outcome(
                ToolOutcome(
                    execution=TimedOut(timeout_msg),
                    accounting=FixMeasured(
                        initial=total_initial_count,
                        fixed=0,
                        remaining=total_initial_count,
                    ),
                    issues_count=total_initial_count,
                ),
                name=tool.definition.name,
                # A timeout is an execution failure, not a finding: only
                # genuine pre-timeout issues are counted.
                issues=initial_issues,  # Include initial issues found
                parse_failures_count=parse_failures,
                cwd=ctx.cwd,
            )
        if _lint_report_missing(success=success, output=output):
            return _not_run_result(
                stage="ruff check --fix",
                output=output,
                issues=initial_issues,
                cwd=ctx.cwd,
            )
        remaining_issues, final_parse_failures = parse_ruff_output_with_stats(
            output=output,
        )
        parse_failures += final_parse_failures
        remaining_count = len(remaining_issues)
        # The fix pass left these, so this run cannot auto-fix them, whatever
        # fix Ruff offers: an unsafe fix without the opt-in, or one that
        # conflicts with another. The verify fold applies the same rule (#3745).
        for issue in remaining_issues:
            issue.fixable = False

    # Compute fixed lint issues by diffing initial vs remaining (internal only)
    # Not used for display; summary counts reflect totals.

    # Calculate how many lint issues were actually fixed
    fixed_lint_count: int = max(0, initial_count - remaining_count)
    fixed_count: int = fixed_lint_count
    # Fixes can expose new lint findings. Widen lint accounting before adding
    # formatting so later format timeouts also retain the full lint residual.
    total_initial_count = (
        max(initial_count, fixed_lint_count + remaining_count) + initial_format_count
    )

    # Ruff's JSON report keeps each remaining finding's fix and its
    # applicability, so the fix pass's own report says which findings only an
    # unsafe fix would remove. Never probe by re-running ``--fix
    # --unsafe-fixes``: that writes the unsafe fixes to disk (#3745).
    unsafe_fixable_count: int = 0
    if tool.options.get("unsafe_fixes") is not True:
        unsafe_fixable_count = sum(
            issue.fix_applicability == "unsafe" for issue in remaining_issues
        )

    if not (success and remaining_count == 0 and parse_failures == 0):
        overall_success = False

    # Run ruff format if enabled (default: True)
    if tool.options.get("format", False):
        format_cmd: list[str] = build_ruff_format_command(
            tool=tool,
            files=python_files,
            check_only=False,
        )
        format_success: bool = False
        format_output: str = ""
        try:
            format_success, format_output = tool._run_subprocess(
                cmd=format_cmd,
                timeout=timeout,
                cwd=ctx.cwd,
            )
            # For ruff format, exit code 1 means files were formatted (success)
            # Only consider it a failure if there were no initial format issues
            if not format_success and initial_format_count > 0:
                format_success = True
        except subprocess.TimeoutExpired:
            timeout_msg = (
                f"Ruff execution timed out ({timeout}s limit exceeded).\n\n"
                "This may indicate:\n"
                "  - Large codebase taking too long to process\n"
                "  - Need to increase timeout via --tool-options ruff:timeout=N"
            )
            return ToolResult.from_outcome(
                ToolOutcome(
                    execution=TimedOut(timeout_msg),
                    accounting=FixMeasured(
                        initial=total_initial_count,
                        fixed=fixed_lint_count,
                        remaining=total_initial_count - fixed_lint_count,
                    ),
                    issues_count=total_initial_count - fixed_lint_count,
                ),
                name=tool.definition.name,
                # A timeout is an execution failure, not a finding: only
                # genuine pre-timeout issues are counted.
                issues=remaining_issues,  # Include any issues found before timeout
                parse_failures_count=parse_failures,
                cwd=ctx.cwd,
            )
        # Formatting fixes are counted separately from lint fixes
        if initial_format_count > 0:
            fixed_count = fixed_lint_count + initial_format_count
        # Only consider formatting failure if there are actual formatting
        # issues. Don't fail the overall operation just because formatting
        # failed when there are no issues
        if not format_success and total_initial_count > 0:
            overall_success = False

    # Build concise, unified summary output for fmt runs
    summary_lines: list[str] = []
    if fixed_count > 0:
        summary_lines.append(f"Fixed {fixed_count} issue(s)")
    if remaining_count > 0:
        summary_lines.append(
            f"Found {remaining_count} issue(s) that cannot be auto-fixed",
        )
    if unsafe_fixable_count > 0:
        # In the summary rather than a log line: the convergence retry runs
        # this fix up to three times, and only the last pass's output shows.
        summary_lines.append(
            f"Ruff has an unsafe fix for {unsafe_fixable_count} of them; "
            "opt in with --tool-options ruff:unsafe_fixes=True",
        )
    final_output: str = (
        "\n".join(summary_lines) if summary_lines else "No fixes applied."
    )

    return ToolResult.from_outcome(
        ToolOutcome(
            execution=Checked(success=overall_success, inspected_files=True),
            accounting=FixMeasured(
                initial=total_initial_count,
                fixed=fixed_count,
                remaining=remaining_count,
            ),
            issues_count=remaining_count,
        ),
        name=tool.definition.name,
        output=final_output,
        # For fix operations, issues_count represents remaining issues
        # that couldn't be fixed
        # Only include remaining issues that couldn't be fixed
        # (not successful format operations)
        issues=remaining_issues,
        parse_failures_count=parse_failures,
        # Store pre-fix issues so the display layer can show what was fixed
        initial_issues=initial_issues,
        # The run-level verify pass resolves each issue's file against this
        # directory to decide whether the file was rewritten (#1743).
        cwd=ctx.cwd,
    )
