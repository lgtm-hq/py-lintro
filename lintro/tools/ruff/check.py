"""Ruff check execution logic.

Functions for running ruff check commands and processing results.
"""

import json
import re
import subprocess  # nosec B404 - subprocess used safely to execute ruff commands with controlled input
from typing import TYPE_CHECKING, Any

from loguru import logger

from lintro.models.core.subprocess_result import SubprocessResult
from lintro.models.core.tool_outcome import Checked, TimedOut, ToolOutcome
from lintro.parsers.base_parser import strip_ansi_codes
from lintro.parsers.ruff.ruff_format_coverage import (
    format_inspected_paths,
    format_report_parse_failures,
    reported_inspected_paths,
)
from lintro.parsers.ruff.ruff_format_issue import RuffFormatIssue
from lintro.parsers.ruff.ruff_issue import RuffIssue
from lintro.parsers.ruff.ruff_parser import (
    parse_ruff_format_check_output,
    parse_ruff_output_with_stats,
)
from lintro.tools.core.timeout_utils import (
    create_timeout_result,
    run_subprocess_result_with_timeout,
)

# Re-exported so callers keep a single source of truth for the default Ruff
# timeout (defined in lintro.tools.ruff.definition). Importing here preserves
# the historical ``from ...ruff.check import RUFF_DEFAULT_TIMEOUT`` entry point.
from lintro.tools.ruff.definition import RUFF_DEFAULT_TIMEOUT
from lintro.tools.ruff.paths import absolute_issue_paths

if TYPE_CHECKING:
    from lintro.models.core.check_plan import PlannedCommand
    from lintro.models.core.tool_result import ToolResult
    from lintro.tools.ruff.definition import RuffPlugin

__all__ = ["RUFF_DEFAULT_TIMEOUT", "execute_ruff_check", "prepare_ruff_check"]


def prepare_ruff_check(
    tool: "RuffPlugin",
    paths: list[str],
) -> "tuple[Any, tuple[PlannedCommand, ...]] | ToolResult":
    """Prepare a Ruff check and build the commands it runs.

    :func:`execute_ruff_check` runs exactly these commands, and
    ``RuffPlugin.plan_check`` reports them for ``lintro config explain``
    (#3677).

    Args:
        tool: Configured Ruff plugin.
        paths: Paths to check.

    Returns:
        The prepared execution and its commands, or the early result the
        check returns instead of running (no files, version too old).
    """
    from lintro.models.core.tool_result import ToolResult
    from lintro.tools.ruff.commands import ruff_check_commands

    # Delegate file discovery, version checking, cwd/rel-path computation, and
    # timeout resolution to the shared preparation pipeline so ruff behaves
    # consistently with every other tool plugin.
    ctx = tool.prepare(
        paths=paths,
        options={},
        no_files_message="No files to check.",
    )
    if isinstance(ctx, ToolResult):
        return ctx
    return ctx, ruff_check_commands(tool, ctx.rel_files, ctx.cwd)


def _lint_parse_failures(output: str, issues: list[RuffIssue]) -> int:
    """Account for the entire native JSON array before certifying coverage.

    Args:
        output: Ruff's stdout, excluding stderr diagnostics.
        issues: Findings recovered by the tolerant display parser.

    Returns:
        Number of missing or malformed diagnostic records.
    """
    try:
        records = json.loads(output)
    except (ValueError, TypeError):
        return 1
    if not isinstance(records, list):
        return 1
    invalid = sum(
        not issue.file or not issue.message or issue.line <= 0 or issue.column <= 0
        for issue in issues
    )
    return abs(len(records) - len(issues)) + invalid


#: Ruff's stderr warning for an input it could not read; it still exits 0.
_FAILED_TO_LINT = re.compile(r"^\s*warning: Failed to lint ")


def _unlinted(process: SubprocessResult) -> bool:
    """Report whether ``ruff check`` warned that it could not lint a file.

    Ruff reports an unreadable or vanished input only as a stderr warning and
    still exits 0 (``[]`` when E902 is not selected). Such a run did not
    inspect every file it was handed, so it is not complete (#3578).

    Args:
        process: Result of the ``ruff check`` subprocess.

    Returns:
        True when stderr names a file Ruff failed to lint.
    """
    return any(
        _FAILED_TO_LINT.match(strip_ansi_codes(line))
        for line in process.stderr.splitlines()
    )


def _lint_execution_error(process: SubprocessResult) -> bool:
    """Whether ``ruff check`` failed to run rather than printing a bad report.

    Ruff always prints a JSON array with ``--output-format json`` (``[]`` on a
    clean run) and exits 0 or 1. A configuration error, unknown flag or panic
    exits 2 with nothing on stdout. Empty stdout, or non-JSON stdout behind an
    abnormal exit, is therefore an execution error, not a malformed report.
    Truncated or malformed JSON at a normal exit stays a parse failure.

    Args:
        process: Result of the ``ruff check`` subprocess.

    Returns:
        True when the run produced no report to parse.
    """
    if not process.stdout.strip():
        return True
    if process.returncode in (0, 1):
        return False
    try:
        json.loads(process.stdout)
    except (ValueError, TypeError):
        return True
    return False


def _execution_error_detail(process: SubprocessResult) -> str:
    """Summarise what Ruff printed when it failed to run.

    Args:
        process: Result of the failed ``ruff check`` subprocess.

    Returns:
        The first lines of stderr (or stdout), or a placeholder when empty.
    """
    text = process.stderr.strip() or process.stdout.strip()
    if not text:
        return "no output"
    return " | ".join(line.strip() for line in text.splitlines()[:3])


def _baseline_coverage(
    tool: "RuffPlugin",
    *,
    cmd: list[str],
    files: list[str],
    cwd: str | None,
    timeout: int,
) -> frozenset[str] | None:
    """Ask Ruff which explicit inputs survived its native exclusions.

    Args:
        tool: Configured Ruff plugin.
        cmd: Original check command with identical configuration and inputs.
        files: Exact file arguments passed to the original check command.
        cwd: Original working directory.
        timeout: Subprocess deadline.

    Returns:
        Exact native discovery coverage, or None if it cannot be measured.
    """
    if not tool.options.get("_baseline_coverage", False):
        return None
    try:
        process = run_subprocess_result_with_timeout(
            tool=tool,
            cmd=[*cmd, "--show-files"],
            timeout=timeout,
            cwd=cwd,
        )
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        return None
    if not process.success:
        return None
    return reported_inspected_paths(process.stdout.splitlines(), files=files, cwd=cwd)


def execute_ruff_check(
    tool: "RuffPlugin",
    paths: list[str],
) -> "ToolResult":
    """Execute ruff check command and process results.

    Args:
        tool: RuffTool instance
        paths: list[str]: List of file or directory paths to check.

    Returns:
        ToolResult: ToolResult instance.
    """
    from lintro.models.core.tool_result import ToolResult

    prepared = prepare_ruff_check(tool, paths)
    if isinstance(prepared, ToolResult):
        return prepared
    ctx, commands = prepared

    # Ruff runs from the target files' project root (``ctx.cwd``) and receives
    # file paths relative to it. That anchors config discovery and the default
    # ``src`` used for first-party import classification (I001) to the project
    # rather than the process cwd; the fix path uses the same anchor (#2349).
    cwd: str | None = ctx.cwd
    rel_files: list[str] = ctx.rel_files
    timeout: int = int(ctx.timeout)
    # Lint check
    cmd: list[str] = list(commands[0].argv)
    success_lint: bool
    output_lint: str
    try:
        lint_process = run_subprocess_result_with_timeout(
            tool=tool,
            cmd=cmd,
            timeout=timeout,
            cwd=cwd,
        )
    except subprocess.TimeoutExpired:
        timeout_result = create_timeout_result(
            tool=tool,
            timeout=timeout,
            cmd=cmd,
        )
        return ToolResult.from_outcome(
            ToolOutcome(
                execution=TimedOut(timeout_result.output),
                issues_count=timeout_result.issues_count,
            ),
            name=tool.definition.name,
            issues=timeout_result.issues,
        )

    success_lint, output_lint = lint_process.success, lint_process.output
    # Debug logging for CI diagnostics
    logger.debug(f"[ruff] check command: {' '.join(cmd)}")
    logger.debug(f"[ruff] check success: {success_lint}")
    if not success_lint:
        # Log full output to debug file only - raw JSON output is parsed and
        # formatted into tables, so no need to show it in console warnings
        logger.debug(f"[ruff] check full output:\n{output_lint}")

    lint_issues, parse_failures = parse_ruff_output_with_stats(
        output=lint_process.stdout,
    )
    lint_issues_count: int = len(lint_issues)
    parse_failures = max(
        parse_failures,
        _lint_parse_failures(lint_process.stdout, lint_issues),
    )
    lint_failed_to_run = _lint_execution_error(lint_process)
    # The failed verdict and failure count stay; only the diagnosis differs.
    absent_report_failures = parse_failures if lint_failed_to_run else 0
    lint_complete = (
        not parse_failures
        and not _unlinted(lint_process)
        and (success_lint or (lint_process.returncode == 1 and bool(lint_issues)))
    )

    # Optional format check via `format_check` flag
    format_issues_count: int = 0
    format_files: list[str] = []
    format_issues: list[RuffFormatIssue] = []
    success_format: bool = True  # Default to True when format check is skipped
    format_complete = True
    format_coverage: frozenset[str] | None = None
    output_format = ""
    if tool.options.get("format_check", False):
        format_cmd: list[str] = list(commands[1].argv)
        try:
            format_process = run_subprocess_result_with_timeout(
                tool=tool,
                cmd=format_cmd,
                timeout=timeout,
                cwd=cwd,
            )
        except subprocess.TimeoutExpired:
            timeout_result = create_timeout_result(
                tool=tool,
                timeout=timeout,
                cmd=format_cmd,
            )
            return ToolResult.from_outcome(
                ToolOutcome(
                    execution=TimedOut(timeout_result.output),
                    issues_count=lint_issues_count + timeout_result.issues_count,
                ),
                name=tool.definition.name,
                issues=lint_issues + timeout_result.issues,
                parse_failures_count=parse_failures,
            )

        success_format, output_format = format_process.success, format_process.output
        # Debug logging for CI diagnostics
        logger.debug(f"[ruff] format --check command: {' '.join(format_cmd)}")
        logger.debug(f"[ruff] format --check success: {success_format}")
        if not success_format:
            # Log full output to debug file only - output is parsed and
            # formatted into tables, so no need to show it in console warnings
            logger.debug(f"[ruff] format check full output:\n{output_format}")

        format_files = parse_ruff_format_check_output(output=output_format)
        format_failures = format_report_parse_failures(output_format, format_files)
        parse_failures += format_failures
        format_complete = not format_failures and (
            success_format or (format_process.returncode == 1 and bool(format_files))
        )
        if format_complete and tool.options.get("_baseline_coverage", False):
            format_coverage = format_inspected_paths(
                output_format,
                files=rel_files,
                cwd=cwd,
            )
        # Normalize files to absolute paths to keep behavior consistent with
        # direct CLI calls and stabilize tests that compare exact paths. The
        # fix flow canonicalises the same way through the same helper, so a
        # file cannot be keyed two ways across a mutate-then-verify run.
        normalized_files = absolute_issue_paths(files=format_files, cwd=cwd)
        format_issues_count = len(normalized_files)
        format_issues = [RuffFormatIssue(file=file) for file in normalized_files]

    # Combine results - respect subprocess exit codes and issue counts
    issues_count: int = lint_issues_count + format_issues_count
    complete = lint_complete and format_complete
    success: bool = success_lint and success_format and issues_count == 0 and complete

    if lint_failed_to_run:
        # No report at all is an execution or configuration error, not a
        # count of malformed records (#3352).
        logger.warning(
            f"ruff check did not produce a report (exit {lint_process.returncode}); "
            f"this indicates a ruff execution or configuration error: "
            f"{_execution_error_detail(lint_process)}",
        )
    record_failures = parse_failures - absent_report_failures
    if record_failures:
        logger.warning(
            f"ruff: {record_failures} diagnostic record(s) could not be parsed",
        )
    # A failed process with no findings needs an execution-error diagnostic.
    elif not lint_failed_to_run and not success and issues_count == 0:
        logger.warning(
            f"ruff subprocess failed (lint={success_lint}, format={success_format}) "
            f"but no issues were parsed - this indicates a ruff execution error",
        )

    # Suppress narrative blocks; rely on standardized tables and summary lines
    output_summary = (
        "\n".join(filter(None, (output_lint, output_format))) if not complete else None
    )

    # Combine linting and formatting issues for the formatters
    all_issues = lint_issues + format_issues

    coverage = (
        _baseline_coverage(tool, cmd=cmd, files=rel_files, cwd=cwd, timeout=timeout)
        if complete
        else None
    )
    ai_coverage = tool.options.get("_ai_coverage", False)
    if not ai_coverage and coverage is not None and format_coverage is not None:
        # A single file set can certify both capabilities only over their
        # intersection. Each native command can have different exclusions.
        coverage &= format_coverage
    # Every invocation was handed ctx.rel_files; state them once all of
    # them finished with a verdict (#3578).
    tool._record_checked(ctx.files if complete else ())

    return ToolResult.from_outcome(
        ToolOutcome(
            execution=Checked(
                success=success,
                inspected_files=True if complete else None,
            ),
            issues_count=issues_count,
        ),
        name=tool.definition.name,
        findings_complete=complete,
        execution_failed=not complete,
        parse_failures_count=parse_failures,
        inspected_paths=coverage,
        format_inspected_paths=format_coverage if ai_coverage else None,
        uninspected_codes=(
            frozenset({"FORMAT"}) if format_coverage is None else frozenset()
        ),
        output=output_summary,
        issues=all_issues,
        cwd=cwd,
    )
