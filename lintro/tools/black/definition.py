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
from lintro.models.core.tool_outcome import (
    Checked,
    FixMeasured,
    FixPartial,
    TimedOut,
    ToolOutcome,
)
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.black.black_issue import BlackIssue
from lintro.parsers.black.black_parser import (
    black_inspected_paths,
    black_recheck_report,
    black_report_parse_failures,
    parse_black_output,
)
from lintro.plugins.base import BaseToolPlugin, PreparedExecution
from lintro.plugins.protocol import RULE, RUN, ToolDefinition
from lintro.plugins.registry import register_tool
from lintro.tools.black.check_parts import (
    GroupCheck,
    LineLengthResult,
    config_failure_result,
    joined_output,
    merge_supplements,
    report_output,
    supplement_failure_result,
    union_inspected,
    unmeasured_e501,
)
from lintro.tools.black.config_groups import (
    BlackConfigError,
    BlackConfigGroup,
    group_by_black_config,
)
from lintro.tools.black.fix_pass import FixPassEnv, run_fix_pass
from lintro.tools.core.line_length_checker import (
    LineLengthCheckUnavailableError,
    RuffNotFoundError,
    check_line_length_violations,
)
from lintro.tools.core.line_length_resolution import (
    inherited_line_length,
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
from lintro.utils.config import _find_pyproject

# Constants for Black configuration
BLACK_DEFAULT_TIMEOUT: int = 30
BLACK_FILE_PATTERNS: list[str] = ["*.py", "*.pyi"]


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
            option_kinds={
                "timeout": RUN,
                "line_length": RULE,
                "target_version": RULE,
                "fast": RUN.because(
                    "skips black's safety check: how it runs, not the style",
                ),
                "preview": RULE,
                "diff": RUN,
            },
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
        ``line-length`` and the E501 supplement lets Ruff read its own.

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
        line_length: int | None,
    ) -> list[BlackIssue]:
        """Check for line length violations using the shared line-length checker.

        Args:
            files: List of file paths to check.
            cwd: Working directory for the check.
            line_length: The explicit line length Black was given, or None
                to let Ruff read its own configuration.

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
        line_length: int | None,
    ) -> LineLengthResult:
        """Collect E501 issues while preserving execution failures and skips.

        Args:
            files: Files included in the Black run.
            cwd: Working directory for the supplement.
            line_length: The explicit line length Black was given, or None
                to let Ruff read its own configuration.

        Returns:
            Findings, a visible skip note, or an execution failure.
        """
        try:
            return LineLengthResult(
                self._check_line_length_violations(files, cwd, line_length),
            )
        except RuffNotFoundError as e:
            return LineLengthResult(
                [],
                note=f"E501 supplement skipped: {e}",
                skipped=True,
            )
        except LineLengthCheckUnavailableError as e:
            return LineLengthResult(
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

    def _config_groups(
        self,
        ctx: PreparedExecution,
        *,
        fix: bool = False,
    ) -> list[BlackConfigGroup] | ToolResult:
        """Split the files by the configuration Black reads for each (#3079).

        An explicit length (``enforce`` or the option) overrides every
        configuration and leaves one group. Otherwise Black formats each
        project at the length it discovers, and so does the E501 supplement.

        Args:
            ctx: The prepared execution.
            fix: Whether the caller is a fix run, which reports unmeasured
                fix accounting on failure.

        Returns:
            The groups, or a failing result when a configuration Black would
            read is unusable: it is never replaced by a default length.
        """
        resolved = resolve_line_length(self)
        inherited = inherited_line_length(self)
        try:
            return group_by_black_config(
                ctx.files,
                ctx.rel_files,
                explicit_length=(
                    None if inherited is not None or not resolved else resolved.value
                ),
                inherited_length=inherited,
                loaded_pyproject=_find_pyproject(),
            )
        except BlackConfigError as error:
            return config_failure_result(
                name=self.definition.name,
                message=error.message(),
                cwd=ctx.cwd,
                fix=fix,
            )

    def _group_args(self, group: BlackConfigGroup) -> list[str]:
        """Build Black's common arguments for one group.

        Args:
            group: Files that share one Black configuration.

        Returns:
            The common arguments, without an inherited ``--line-length`` when
            the group's own nested configuration must decide the length.
        """
        args = self._build_common_args()
        if group.drop_length_flag and "--line-length" in args:
            at = args.index("--line-length")
            del args[at : at + 2]
        return args

    def _check_group(
        self,
        group: BlackConfigGroup,
        cwd: str,
        timeout: float,
    ) -> GroupCheck | ToolResult:
        """Run Black's check and the E501 supplement on one group's files.

        Args:
            group: Files that share one Black configuration.
            cwd: Working directory for both invocations.
            timeout: Subprocess deadline in seconds.

        Returns:
            The group's findings, or the timeout result.
        """
        cmd: list[str] = self._get_executable_command(tool_name="black") + ["--check"]
        if self.options.get("_baseline_coverage", False):
            cmd.append("--verbose")
        cmd.extend(self._group_args(group))
        cmd.extend(group.rel_files)

        logger.debug(f"[BlackPlugin] Running: {' '.join(cmd)} (cwd={cwd})")
        try:
            process = self._run_subprocess_result(cmd=cmd, timeout=timeout, cwd=cwd)
        except subprocess.TimeoutExpired:
            return self._handle_timeout_error(timeout, cwd=cwd)

        output = report_output(process)
        if self.options.get("_ai_coverage"):
            output = black_recheck_report(output)
        issues = parse_black_output(output=output)
        return GroupCheck(
            success=process.success,
            output=output,
            issues=issues,
            parse_failures=black_report_parse_failures(
                output,
                issues,
                files=group.rel_files,
                cwd=cwd,
            ),
            execution_failed=process.returncode not in (0, 1)
            or (process.returncode == 1 and not issues),
            # Check for line length violations that Black cannot wrap
            supplement=self._line_length_result(
                files=group.rel_files,
                cwd=cwd,
                line_length=group.line_length,
            ),
            inspected=(
                black_inspected_paths(output, files=group.rel_files, cwd=cwd)
                if self.options.get("_baseline_coverage", False)
                else None
            ),
        )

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
        groups = self._config_groups(ctx)
        if isinstance(groups, ToolResult):
            return groups
        checks: list[GroupCheck] = []
        for group in groups:
            check = self._check_group(group, ctx.cwd, ctx.timeout)
            if isinstance(check, ToolResult):
                # Completed groups' findings are real; keep them (#3079).
                done = [i for c in checks for i in (*c.issues, *c.supplement.issues)]
                return replace(check, issues=done, issues_count=len(done))
            checks.append(check)
        output = joined_output([check.output for check in checks])
        black_issues = [issue for check in checks for issue in check.issues]
        parse_failures = sum(check.parse_failures for check in checks)
        execution_failed = any(check.execution_failed for check in checks)
        supplement = merge_supplements([check.supplement for check in checks])

        all_issues = black_issues + supplement.issues
        count = len(all_issues)
        result_output = output if count or execution_failed or parse_failures else None
        if supplement.note:
            result_output = "\n".join(filter(None, (output.rstrip(), supplement.note)))
        complete = not (execution_failed or parse_failures or supplement.failed)
        # A skipped E501 supplement is not a failure, but E501 was not checked.
        measured = complete and not supplement.skipped
        if measured:
            # Every group's invocations were handed its files and finished
            # (#3578); together they cover all of ctx.files.
            self._record_checked(ctx.files)

        return ToolResult.from_outcome(
            ToolOutcome(
                execution=(
                    TimedOut(result_output)
                    if supplement.timed_out
                    else Checked(
                        success=all(check.success for check in checks)
                        and count == 0
                        and complete,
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
                union_inspected([check.inspected for check in checks])
                if self.options.get("_baseline_coverage", False) and complete
                else None
            ),
            # The separate E501 subprocess has its own native exclusions.
            uninspected_codes=frozenset({"E501"}),
            # A skipped supplement measured no E501, so the verify fold must
            # keep the E501s found before the fix as remaining (#3079).
            unmeasured_findings=unmeasured_e501([g.files for g in groups], checks),
            output=result_output,
            issues=all_issues,
            cwd=ctx.cwd,
        )

    def _fix_env(self, ctx: PreparedExecution, group: BlackConfigGroup) -> FixPassEnv:
        """Describe how to run and report one native pass over a group.

        Args:
            ctx: The prepared execution.
            group: Files that share one Black configuration.

        Returns:
            The callables and values a fix pass needs.
        """
        return FixPassEnv(
            name=self.definition.name,
            cwd=ctx.cwd,
            files=group.rel_files,
            run=lambda cmd: self._run_subprocess_result(
                cmd=cmd,
                timeout=ctx.timeout,
                cwd=ctx.cwd,
            ),
            on_timeout=lambda count: self._handle_timeout_error(
                ctx.timeout,
                count,
                ctx.cwd,
            ),
        )

    def _check_cmd(self, group: BlackConfigGroup) -> list[str]:
        """Build Black's ``--check`` argv for one group.

        Args:
            group: Files that share one Black configuration.

        Returns:
            The native command.
        """
        cmd = self._get_executable_command(tool_name="black") + ["--check"]
        return [*cmd, *self._group_args(group), *group.rel_files]

    def _initial_fix_check(
        self,
        ctx: PreparedExecution,
        groups: list[BlackConfigGroup],
    ) -> tuple[list[BlackIssue], LineLengthResult] | ToolResult:
        """Measure the findings before formatting, one group at a time.

        Pre-fix findings describe proposed changes. They are retained
        unchanged whenever a later pass fails, so they never claim a write.

        Args:
            ctx: The prepared execution.
            groups: Files grouped by the configuration Black reads.

        Returns:
            Black's and the E501 supplement's findings with the merged
            supplement, or the result that aborts before any mutation.
        """
        outputs: list[str] = []
        black_issues: list[BlackIssue] = []
        supplements: list[LineLengthResult] = []
        for group in groups:
            check = run_fix_pass(
                self._fix_env(ctx, group),
                self._check_cmd(group),
                # Earlier groups' findings stay in an unmeasured result.
                initial_issues=black_issues
                + [issue for done in supplements for issue in done.issues],
                initial_count=None,
            )
            if isinstance(check, ToolResult):
                return check
            outputs.append(check.output)
            black_issues.extend(parse_black_output(output=check.output))
            supplements.append(
                self._line_length_result(
                    files=group.rel_files,
                    cwd=ctx.cwd,
                    line_length=group.line_length,
                ),
            )
        supplement = merge_supplements(supplements)
        issues = black_issues + supplement.issues
        if not supplement.failed:
            return issues, supplement
        return supplement_failure_result(
            name=self.definition.name,
            output="\n".join(
                filter(None, (joined_output(outputs).rstrip(), supplement.note)),
            ),
            issues=issues,
            supplement=supplement,
            cwd=ctx.cwd,
        )

    def _format_and_recheck(
        self,
        ctx: PreparedExecution,
        groups: list[BlackConfigGroup],
        initial_issues: list[BlackIssue],
        initial_count: int | None,
    ) -> tuple[list[BlackIssue], list[BlackIssue]] | ToolResult:
        """Apply formatting to each group, then check each group again.

        A completed diff preview is a measurement in its own right, so it is
        kept if the final check fails.

        Args:
            ctx: The prepared execution.
            groups: Files grouped by the configuration Black reads.
            initial_issues: Findings measured before formatting.
            initial_count: Their count, or None for a diff preview.

        Returns:
            What formatting reported and what remains, or an unmeasured
            failure naming the pass that did not complete.
        """
        diff = bool(self.options.get("diff"))
        fixed: list[BlackIssue] = []
        for group in groups:
            fix_cmd: list[str] = list(self._get_executable_command(tool_name="black"))
            if diff:
                fix_cmd.append("--diff")
            fix_cmd.extend([*self._group_args(group), *group.rel_files])
            logger.debug(f"[BlackPlugin] Fixing: {' '.join(fix_cmd)} (cwd={ctx.cwd})")
            fix_process = run_fix_pass(
                self._fix_env(ctx, group),
                fix_cmd,
                initial_issues=initial_issues,
                initial_count=initial_count,
                check=False,
                retained=fixed if diff else None,
            )
            if isinstance(fix_process, ToolResult):
                return fix_process
            fixed.extend(parse_black_output(output=fix_process.output))
        remaining: list[BlackIssue] = []
        for group in groups:
            final_process = run_fix_pass(
                self._fix_env(ctx, group),
                self._check_cmd(group),
                initial_issues=initial_issues,
                initial_count=initial_count,
                retained=fixed if diff else None,
            )
            if isinstance(final_process, ToolResult):
                return final_process
            remaining.extend(parse_black_output(output=final_process.output))
        return fixed, remaining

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
        # Every Black pass and both E501 supplements of a group share one
        # length (#3068); each configuration group has its own (#3079).
        groups = self._config_groups(ctx, fix=True)
        if isinstance(groups, ToolResult):
            return groups

        diff = bool(self.options.get("diff"))
        if diff:
            initial_issues: list[BlackIssue] = []
            initial_supplement = LineLengthResult([])
            initial_count = 0
        else:
            initial = self._initial_fix_check(ctx, groups)
            if isinstance(initial, ToolResult):
                return initial
            initial_issues, initial_supplement = initial
            initial_count = len(initial_issues)

        passes = self._format_and_recheck(
            ctx,
            groups,
            initial_issues,
            None if diff else initial_count,
        )
        if isinstance(passes, ToolResult):
            return passes
        fixed_issues_parsed, remaining_issues = passes

        # Check for line length violations that Black cannot wrap
        supplement = merge_supplements(
            [
                self._line_length_result(
                    files=group.rel_files,
                    cwd=ctx.cwd,
                    line_length=group.line_length,
                )
                for group in groups
            ],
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
