"""Black tool definition.

Black is an opinionated Python code formatter. It enforces a consistent style
by parsing Python code and re-printing it with its own rules, ensuring uniformity
across projects.
"""

from __future__ import annotations

import subprocess  # nosec B404 - used safely with shell disabled
from dataclasses import dataclass, replace
from typing import Any

from loguru import logger

from lintro.enums.capability import Cap
from lintro.enums.tool_type import ToolType
from lintro.models.core.claim import Claim
from lintro.models.core.subprocess_result import SubprocessResult
from lintro.models.core.tool_outcome import (
    Checked,
    FixMeasured,
    FixPartial,
    FixUnmeasured,
    TimedOut,
    ToolOutcome,
)
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.black.black_issue import BlackIssue
from lintro.parsers.black.black_parser import (
    black_inspected_paths,
    black_report_parse_failures,
    parse_black_output,
)
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.protocol import ToolDefinition
from lintro.plugins.registry import register_tool
from lintro.tools.core.line_length_checker import (
    LineLengthCheckUnavailableError,
    RuffNotFoundError,
    check_line_length_violations,
)
from lintro.tools.core.line_length_resolution import (
    resolve_line_length,
    unenforced_option_args,
    with_line_length_conflict_note,
)
from lintro.tools.core.option_validators import (
    filter_none_options,
    validate_bool,
    validate_int,
    validate_str,
)

# Constants for Black configuration
BLACK_DEFAULT_TIMEOUT: int = 30
#: Black's built-in line length, used when no source sets one.
BLACK_DEFAULT_LINE_LENGTH: int = 88
BLACK_FILE_PATTERNS: list[str] = ["*.py", "*.pyi"]
BLACK_SILENT_EXIT_NOTE: str = (
    "Black exited with code 1 but printed no report. Black prints nothing "
    "when `quiet = true` is set in [tool.black]; lintro reads Black's "
    "per-file report, so remove that setting to check or format with lintro."
)


def _report_output(process: SubprocessResult) -> str:
    """Return Black's report, explaining a verdict that came without one.

    Args:
        process: Native Black result.

    Returns:
        Display output, with a note when exit 1 carried no report at all.
    """
    if process.returncode == 1 and not (process.stdout + process.stderr).strip():
        return f"{process.output.rstrip()}\n{BLACK_SILENT_EXIT_NOTE}"
    return process.output


@dataclass
class _LineLengthResult:
    """E501 findings or an explicit reason the supplement was not measured."""

    issues: list[BlackIssue]
    note: str = ""
    failed: bool = False
    timed_out: bool = False
    #: The supplement could not run (ruff missing): E501 was not checked.
    skipped: bool = False


@register_tool
@dataclass
class BlackPlugin(BaseToolPlugin):
    """Black Python formatter plugin.

    This plugin integrates Black with Lintro for formatting Python files.
    """

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition.

        Returns:
            ToolDefinition containing tool metadata.
        """
        return ToolDefinition(
            name="black",
            description="Opinionated Python code formatter",
            can_fix=True,
            supports_stdin=True,
            tool_type=ToolType.FORMATTER,
            file_patterns=BLACK_FILE_PATTERNS,
            claims=[
                Claim(
                    patterns=BLACK_FILE_PATTERNS,
                    capabilities={Cap.FORMAT, Cap.CHECK},
                ),
            ],
            reads_tree=True,
            partitionable=True,
            native_configs=["pyproject.toml"],
            version_command=["black", "--version"],
            min_version="24.0.0",
            default_options={
                "timeout": BLACK_DEFAULT_TIMEOUT,
                "line_length": None,
                "target_version": None,
                "fast": False,
                "preview": False,
                "diff": False,
            },
            default_timeout=BLACK_DEFAULT_TIMEOUT,
        )

    def set_options(
        self,
        line_length: int | None = None,
        target_version: str | None = None,
        fast: bool | None = None,
        preview: bool | None = None,
        diff: bool | None = None,
        **kwargs: Any,
    ) -> None:
        """Set Black-specific options with validation.

        Args:
            line_length: Optional line length override.
            target_version: String per Black CLI (e.g., "py313").
            fast: Use --fast mode (skip safety checks).
            preview: Enable preview style.
            diff: Show diffs in output when formatting.
            **kwargs: Additional base options.
        """
        validate_int(line_length, "line_length")
        validate_str(target_version, "target_version")
        validate_bool(fast, "fast")
        validate_bool(preview, "preview")
        validate_bool(diff, "diff")

        options = filter_none_options(
            line_length=line_length,
            target_version=target_version,
            fast=fast,
            preview=preview,
            diff=diff,
        )
        super().set_options(**options, **kwargs)

    def _build_common_args(self) -> list[str]:
        """Build common CLI arguments for Black.

        ``enforce`` arguments come first; options fill in each setting
        ``enforce`` leaves unset (#3068). With neither, Black reads its own
        ``line-length``, which is what :func:`resolve_line_length` falls
        back to for the E501 supplement.

        Returns:
            CLI arguments for Black.
        """
        args = [*self._build_config_args(), *unenforced_option_args(self)]

        if self.options.get("fast"):
            args.append("--fast")
        if self.options.get("preview"):
            args.append("--preview")
        return args

    def _check_line_length_violations(
        self,
        files: list[str],
        cwd: str | None,
        line_length: int,
    ) -> list[BlackIssue]:
        """Check for line length violations using the shared line-length checker.

        Args:
            files: List of file paths to check.
            cwd: Working directory for the check.
            line_length: The line length Black was given for this execution.

        Returns:
            List of line length violations converted to BlackIssue objects.
        """
        if not files:
            return []

        timeout_opt = self.options.get("timeout", BLACK_DEFAULT_TIMEOUT)
        if isinstance(timeout_opt, bool) or timeout_opt is None:
            timeout_val = BLACK_DEFAULT_TIMEOUT
        elif isinstance(timeout_opt, (int, float)):
            # ``set_options`` normalises ``timeout`` to float, so an int()
            # round-trip through str() would raise on e.g. "120.0" (#2356).
            timeout_val = int(timeout_opt)
        else:
            timeout_val = int(float(str(timeout_opt)))

        violations = check_line_length_violations(
            files=files,
            cwd=cwd,
            line_length=line_length,
            timeout=timeout_val,
            validate_command=self._validate_subprocess_command,
        )

        black_issues: list[BlackIssue] = []
        for violation in violations:
            message = (
                f"Line {violation.line} exceeds line length limit ({violation.message})"
            )
            black_issues.append(
                BlackIssue(
                    file=violation.file,
                    line=violation.line,
                    column=violation.column,
                    code=violation.code,
                    message=message,
                    severity="error",
                    fixable=False,
                ),
            )

        return black_issues

    def _line_length_result(
        self,
        files: list[str],
        cwd: str | None,
        line_length: int,
    ) -> _LineLengthResult:
        """Collect E501 issues while preserving execution failures and skips.

        Args:
            files: Files included in the Black run.
            cwd: Working directory for the supplement.
            line_length: The line length Black was given for this execution.

        Returns:
            Findings, a visible skip note, or an execution failure.
        """
        try:
            return _LineLengthResult(
                self._check_line_length_violations(files, cwd, line_length),
            )
        except RuffNotFoundError as e:
            return _LineLengthResult(
                [],
                note=f"E501 supplement skipped: {e}",
                skipped=True,
            )
        except LineLengthCheckUnavailableError as e:
            return _LineLengthResult(
                [],
                note=f"E501 supplement failed: {e}",
                failed=True,
                timed_out=e.timed_out,
            )

    def _handle_timeout_error(
        self,
        timeout_val: float,
        initial_count: int | None = None,
        cwd: str | None = None,
    ) -> ToolResult:
        """Handle timeout errors consistently.

        Args:
            timeout_val: The timeout value that was exceeded.
            initial_count: Optional initial issues count for fix operations.
            cwd: Working directory for the tool result.

        Follows the shared timeout accounting model (see
        :mod:`lintro.tools.core.timeout_utils`): a timeout is an execution
        failure reported via ``timed_out=True`` and ``success=False``, never a
        lint finding, so it does not contribute to the issue counts.

        Returns:
            Standardized timeout error result.
        """
        timeout_msg = (
            f"Black execution timed out ({timeout_val}s limit exceeded).\n\n"
            "This may indicate:\n"
            "  - Large codebase taking too long to process\n"
            "  - Need to increase timeout via --tool-options black:timeout=N"
        )
        if initial_count is not None:
            return ToolResult.from_outcome(
                ToolOutcome(
                    execution=TimedOut(timeout_msg),
                    accounting=FixPartial(initial=initial_count),
                ),
                name=self.definition.name,
                issues=[],
                cwd=cwd,
            )
        return ToolResult.from_outcome(
            ToolOutcome(execution=TimedOut(timeout_msg)),
            name=self.definition.name,
            issues=[],
            cwd=cwd,
        )

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Check files using Black without applying changes.

        Args:
            paths: List of file or directory paths to check.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with check results.
        """
        return with_line_length_conflict_note(self, self._check(paths, options))

    def _check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Run Black's check and its E501 supplement at one line length.

        Args:
            paths: List of file or directory paths to check.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with check results.
        """
        # Use shared preparation for version check, path validation, file discovery
        ctx = self.prepare(paths, options)
        if isinstance(ctx, ToolResult):
            return ctx
        line_length = resolve_line_length(
            self,
            default=BLACK_DEFAULT_LINE_LENGTH,
        ).value

        cmd: list[str] = self._get_executable_command(tool_name="black") + ["--check"]
        if self.options.get("_baseline_coverage", False):
            cmd.append("--verbose")
        cmd.extend(self._build_common_args())
        cmd.extend(ctx.rel_files)

        logger.debug(f"[BlackPlugin] Running: {' '.join(cmd)} (cwd={ctx.cwd})")
        try:
            process = self._run_subprocess_result(
                cmd=cmd,
                timeout=ctx.timeout,
                cwd=ctx.cwd,
            )
        except subprocess.TimeoutExpired:
            return self._handle_timeout_error(ctx.timeout, cwd=ctx.cwd)

        output = _report_output(process)
        black_issues = parse_black_output(output=output)
        parse_failures = black_report_parse_failures(
            output,
            black_issues,
            files=ctx.rel_files,
            cwd=ctx.cwd,
        )
        execution_failed = process.returncode not in (0, 1) or (
            process.returncode == 1 and not black_issues
        )

        # Check for line length violations that Black cannot wrap
        supplement = self._line_length_result(
            files=ctx.rel_files,
            cwd=ctx.cwd,
            line_length=line_length,
        )

        all_issues = black_issues + supplement.issues
        count = len(all_issues)
        result_output = output if count or execution_failed or parse_failures else None
        if supplement.note:
            result_output = "\n".join(filter(None, (output.rstrip(), supplement.note)))
        complete = not (execution_failed or parse_failures or supplement.failed)
        # A skipped E501 supplement is not a failure, but E501 was not checked.
        measured = complete and not supplement.skipped
        if measured:
            # Both invocations were handed ctx.rel_files and finished (#3578).
            self._record_checked(ctx.files)

        return ToolResult.from_outcome(
            ToolOutcome(
                execution=(
                    TimedOut(result_output)
                    if supplement.timed_out
                    else Checked(
                        success=process.success and count == 0 and complete,
                        inspected_files=True if measured else None,
                    )
                ),
                issues_count=count,
            ),
            name=self.definition.name,
            findings_complete=measured,
            execution_failed=execution_failed or supplement.failed,
            parse_failures_count=parse_failures or None,
            inspected_paths=(
                black_inspected_paths(output, files=ctx.rel_files, cwd=ctx.cwd)
                if self.options.get("_baseline_coverage", False) and complete
                else None
            ),
            # The separate E501 subprocess has its own native exclusions.
            uninspected_codes=frozenset({"E501"}),
            output=result_output,
            issues=all_issues,
            cwd=ctx.cwd,
        )

    def _run_fix_pass(
        self,
        cmd: list[str],
        *,
        timeout: float,
        cwd: str | None,
        files: list[str],
        initial_issues: list[BlackIssue],
        initial_count: int | None = None,
        check: bool = True,
        retained: list[BlackIssue] | None = None,
    ) -> SubprocessResult | ToolResult:
        """Keep incomplete Black passes from certifying inspection or fix counts.

        Args:
            cmd: Native Black command for this pass.
            timeout: Subprocess deadline in seconds.
            cwd: Working directory for the report's file identities.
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
            process = self._run_subprocess_result(cmd=cmd, timeout=timeout, cwd=cwd)
        except subprocess.TimeoutExpired:
            return replace(
                self._handle_timeout_error(timeout, initial_count, cwd),
                issues_count=len(kept),
                issues=kept,
                initial_issues=initial_issues,
            )
        output = _report_output(process)
        issues = parse_black_output(output)
        parse_failures = black_report_parse_failures(
            output,
            issues,
            files=files,
            cwd=cwd,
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
            name=self.definition.name,
            execution_failed=execution_failed,
            parse_failures_count=parse_failures or None,
            output=output,
            issues=kept,
            initial_issues=initial_issues,
            cwd=cwd,
        )

    def fix(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Format files using Black, noting an overridden native line length.

        Args:
            paths: List of file or directory paths to format.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with fix results.
        """
        return with_line_length_conflict_note(self, self._fix(paths, options))

    def _fix(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Format files using Black.

        An incomplete Black pass cannot certify inspection or fix counts. An
        incomplete initial report conservatively aborts before any mutation,
        even if Black could format other files beside a syntax error. A failed
        initial E501 supplement also aborts before formatting. If the final
        supplement is unavailable, retain its earlier findings and credit only
        the measured reduction in Black's own formatting issues.

        Args:
            paths: List of file or directory paths to format.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with fix results.
        """
        # Use shared preparation for version check, path validation, file discovery
        ctx = self.prepare(
            paths,
            options,
            no_files_message="No files to format.",
        )
        if isinstance(ctx, ToolResult):
            return ctx
        # One value for every Black pass and both E501 supplements (#3068).
        line_length = resolve_line_length(
            self,
            default=BLACK_DEFAULT_LINE_LENGTH,
        ).value

        # Build reusable check command
        check_cmd: list[str] = self._get_executable_command(tool_name="black") + [
            "--check",
        ]
        check_cmd.extend(self._build_common_args())
        check_cmd.extend(ctx.rel_files)

        if self.options.get("diff"):
            initial_issues = []
            initial_supplement = _LineLengthResult([])
            initial_count = 0
        else:
            check_process = self._run_fix_pass(
                check_cmd,
                timeout=ctx.timeout,
                cwd=ctx.cwd,
                files=ctx.rel_files,
                initial_issues=[],
                initial_count=None,
            )
            if isinstance(check_process, ToolResult):
                return check_process
            check_output = check_process.output
            initial_supplement = self._line_length_result(
                files=ctx.rel_files,
                cwd=ctx.cwd,
                line_length=line_length,
            )
            # Pre-fix findings describe proposed changes. They are retained
            # unchanged whenever a later pass fails, so never claim a write.
            initial_issues = parse_black_output(output=check_output)
            initial_issues = initial_issues + initial_supplement.issues
            initial_count = len(initial_issues)
            if initial_supplement.failed:
                failure_output = "\n".join(
                    filter(None, (check_output.rstrip(), initial_supplement.note)),
                )
                return ToolResult.from_outcome(
                    ToolOutcome(
                        execution=(
                            TimedOut(failure_output)
                            if initial_supplement.timed_out
                            else Checked(success=False)
                        ),
                        accounting=FixPartial(initial=initial_count),
                        issues_count=initial_count,
                    ),
                    name=self.definition.name,
                    execution_failed=True,
                    output=failure_output,
                    issues=initial_issues,
                    cwd=ctx.cwd,
                )

        # Apply formatting
        fix_cmd: list[str] = list(self._get_executable_command(tool_name="black"))
        if self.options.get("diff"):
            fix_cmd.append("--diff")
        fix_cmd.extend(self._build_common_args())
        fix_cmd.extend(ctx.rel_files)

        logger.debug(f"[BlackPlugin] Fixing: {' '.join(fix_cmd)} (cwd={ctx.cwd})")
        fix_process = self._run_fix_pass(
            fix_cmd,
            timeout=ctx.timeout,
            cwd=ctx.cwd,
            files=ctx.rel_files,
            initial_issues=initial_issues,
            initial_count=None if self.options.get("diff") else initial_count,
            check=False,
        )
        if isinstance(fix_process, ToolResult):
            return fix_process
        fix_output = fix_process.output
        fixed_issues_parsed = parse_black_output(output=fix_output)

        # Final check for remaining differences. A completed diff preview is a
        # measurement in its own right, so keep it if the final check fails.
        final_process = self._run_fix_pass(
            check_cmd,
            timeout=ctx.timeout,
            cwd=ctx.cwd,
            files=ctx.rel_files,
            initial_issues=initial_issues,
            initial_count=None if self.options.get("diff") else initial_count,
            retained=fixed_issues_parsed if self.options.get("diff") else None,
        )
        if isinstance(final_process, ToolResult):
            return final_process
        final_output = final_process.output
        remaining_issues = parse_black_output(output=final_output)

        # Check for line length violations that Black cannot wrap
        supplement = self._line_length_result(
            files=ctx.rel_files,
            cwd=ctx.cwd,
            line_length=line_length,
        )

        # A failed or skipped measurement cannot prove earlier E501 findings
        # were fixed. Carry them forward so only measured Black fixes count.
        line_length_issues = (
            initial_supplement.issues if supplement.note else supplement.issues
        )
        all_remaining_issues = remaining_issues + line_length_issues
        remaining_count = len(all_remaining_issues)

        fixed_count = max(0, initial_count - remaining_count)

        # Build summary
        summary: list[str] = []
        if fixed_count > 0:
            summary.append(f"Fixed {fixed_count} issue(s)")
        if remaining_count > 0:
            summary.append(
                f"Found {remaining_count} issue(s) that cannot be auto-fixed",
            )
        final_summary = "\n".join(summary) if summary else "No fixes applied."
        notes = dict.fromkeys(
            note
            for note in (
                initial_supplement.note,
                supplement.note,
                (
                    "E501 findings retained from the initial check; "
                    "line and column positions may be stale after formatting."
                    if supplement.note and line_length_issues
                    else ""
                ),
            )
            if note
        )
        final_summary = "\n".join([final_summary, *notes])

        all_issues = (fixed_issues_parsed or []) + all_remaining_issues

        return ToolResult.from_outcome(
            ToolOutcome(
                execution=(
                    TimedOut(final_summary)
                    if supplement.timed_out
                    else Checked(
                        success=remaining_count == 0 and (not supplement.failed),
                        inspected_files=None if supplement.failed else True,
                    )
                ),
                accounting=FixMeasured(
                    # Include new post-format findings, as the batch runner does.
                    initial=max(initial_count, fixed_count + remaining_count),
                    fixed=fixed_count,
                    remaining=remaining_count,
                ),
                issues_count=remaining_count,
            ),
            name=self.definition.name,
            execution_failed=supplement.failed,
            output=final_summary,
            issues=all_issues,
            initial_issues=initial_issues,
            cwd=ctx.cwd,
        )
