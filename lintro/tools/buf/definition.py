"""Buf tool definition.

Buf is a modern Protocol Buffer toolkit. Lintro uses two of its capabilities:

- ``buf lint`` — an extensive set of protobuf lint rules (naming conventions,
  package layout, RPC/enum best practices) emitted as newline-delimited JSON.
- ``buf format`` — a deterministic protobuf formatter, used both to detect
  unformatted files (``--diff --exit-code``) and to rewrite them (``--write``).

buf works with or without a ``buf.yaml``: when no module configuration is
present it lints against its ``STANDARD`` default rule set with the current
directory as the module root, so lintro can run it against bare ``.proto``
files without requiring project scaffolding.
"""

from __future__ import annotations

import subprocess  # nosec B404 - used safely with shell disabled
from dataclasses import dataclass
from typing import Any

from loguru import logger

from lintro._tool_versions import get_min_version
from lintro.enums.capability import Cap
from lintro.enums.doc_url_template import DocUrlTemplate
from lintro.enums.tool_name import ToolName
from lintro.enums.tool_type import ToolType
from lintro.models.core.claim import Claim
from lintro.models.core.tool_outcome import (
    Checked,
    FixMeasured,
    FixUnmeasured,
    TimedOut,
    ToolOutcome,
)
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.buf.buf_issue import BufIssue
from lintro.parsers.buf.buf_parser import (
    parse_buf_format_output,
    parse_buf_output,
)
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.protocol import RUN, ToolDefinition
from lintro.plugins.registry import register_tool
from lintro.plugins.subprocess_executor import SubprocessResult
from lintro.tools.core.option_validators import (
    filter_none_options,
    validate_bool,
    validate_str,
)
from lintro.tools.core.timeout_utils import create_timeout_result

# Constants for Buf configuration
BUF_DEFAULT_TIMEOUT: int = 30
BUF_FILE_PATTERNS: list[str] = ["*.proto"]

# Rule ids that are not part of the lint rule catalog and therefore have no
# per-rule documentation anchor on the buf lint rules page.
_NON_RULE_CODES: frozenset[str] = frozenset({"COMPILE", "FORMAT", "TIMEOUT"})


@register_tool
@dataclass
class BufPlugin(BaseToolPlugin):
    """Buf Protocol Buffer linter and formatter plugin.

    Integrates buf with Lintro for linting (``buf lint``) and formatting
    (``buf format``) of ``.proto`` files.
    """

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition.

        Returns:
            ToolDefinition containing tool metadata.
        """
        return ToolDefinition(
            name="buf",
            description="Protocol Buffer linter and formatter",
            can_fix=True,
            tool_type=ToolType.LINTER | ToolType.FORMATTER,
            file_patterns=BUF_FILE_PATTERNS,
            claims=[
                Claim(
                    patterns=BUF_FILE_PATTERNS,
                    capabilities={Cap.FORMAT, Cap.CHECK},
                ),
            ],
            reads_tree=True,
            partitionable=True,
            native_configs=["buf.yaml", "buf.work.yaml"],
            version_command=["buf", "--version"],
            min_version=get_min_version(ToolName.BUF),
            default_options={
                "timeout": BUF_DEFAULT_TIMEOUT,
                "config": None,
                "disable_symlinks": None,
            },
            default_timeout=BUF_DEFAULT_TIMEOUT,
            option_kinds={
                "timeout": RUN,
                "config": RUN.because("selects the native config file the tool loads"),
                "disable_symlinks": RUN.because(
                    "decides which sources buf reads, a scope setting",
                ),
            },
        )

    def set_options(
        self,
        config: str | None = None,
        disable_symlinks: bool | None = None,
        **kwargs: Any,
    ) -> None:
        """Set buf-specific options with validation.

        Args:
            config: Path to a ``buf.yaml`` file or inline config data.
            disable_symlinks: Do not follow symlinks when reading sources.
            **kwargs: Additional base options.
        """
        validate_str(config, "config")
        validate_bool(disable_symlinks, "disable_symlinks")

        options = filter_none_options(
            config=config,
            disable_symlinks=disable_symlinks,
        )
        super().set_options(**options, **kwargs)

    def _build_common_args(self, rel_files: list[str]) -> list[str]:
        """Build CLI arguments shared by lint and format invocations.

        buf takes a single positional input (the module root, ``.``) and
        restricts the operation to specific files via repeated ``--path``
        flags. This keeps the full module in scope (so imports resolve) while
        only reporting on the files lintro selected.

        Args:
            rel_files: File paths relative to the working directory.

        Returns:
            CLI arguments (``.`` input, optional config/symlink flags, and one
            ``--path`` pair per file).
        """
        args: list[str] = ["."]

        if self.options.get("config"):
            # Bind the value without rewriting inline YAML as a path (#3584).
            args.append(f"--config={self.options['config']}")
        if self.options.get("disable_symlinks"):
            args.append("--disable-symlinks")

        for rel_file in rel_files:
            args.extend(["--path", rel_file])

        return args

    def _handle_timeout_error(
        self,
        timeout_val: float,
        initial_count: int | None = None,
        initial_issues: list[BufIssue] | None = None,
    ) -> ToolResult:
        """Handle timeout errors using the shared timeout contract (#1768).

        A timeout is an execution failure, not a lint finding: it must not
        invent a ``TIMEOUT`` issue. Findings already parsed before the
        deadline are kept; ``timed_out`` carries the timeout signal.

        Args:
            timeout_val: The timeout value that was exceeded.
            initial_count: Optional initial issues count for fix operations.
            initial_issues: Optional list of initial issues found before timeout.

        Returns:
            Standardized timeout error result.
        """
        timeout_result = create_timeout_result(
            tool=self,
            timeout=timeout_val,
        )
        collected = list(initial_issues or [])
        if initial_count is not None:
            return ToolResult.from_outcome(
                ToolOutcome(
                    execution=TimedOut(timeout_result.output),
                    accounting=FixMeasured(
                        initial=initial_count,
                        fixed=0,
                        remaining=initial_count,
                    ),
                    issues_count=len(collected),
                ),
                name=self.definition.name,
                issues=collected,
            )
        return ToolResult.from_outcome(
            ToolOutcome(
                execution=TimedOut(timeout_result.output),
                issues_count=len(collected),
            ),
            name=self.definition.name,
            issues=collected,
        )

    def _pre_fix_failure(
        self,
        result: SubprocessResult,
        fallback: str,
        cwd: str | None,
        issues: list[BufIssue] | None = None,
    ) -> ToolResult:
        """Build a failure result for a failed pre-fix probe command.

        A probe (``buf format --diff --exit-code`` or ``buf lint``) that exits
        non-zero without producing anything parseable is a runtime error, not a
        clean run. Fixing must abort so a later clean pass cannot report
        success for a build that never validated.

        Args:
            result: The failed subprocess result.
            fallback: Message used when the command produced no output at all.
            cwd: Working directory the command ran in.
            issues: Issues parsed before the failure, if any.

        Returns:
            ToolResult describing the aborted fix run. The failed probe
            measured nothing, so the fix counts are unknown and the run is
            an execution failure a clean retry cannot replace (#3401).
        """
        collected = issues or []
        reason = result.stderr.strip() or result.stdout.strip() or fallback
        return ToolResult.from_outcome(
            ToolOutcome(
                execution=Checked(success=False),
                accounting=FixUnmeasured(reason=reason),
                issues_count=len(collected),
            ),
            name=self.definition.name,
            output=reason,
            issues=collected,
            cwd=cwd,
            execution_failed=True,
        )

    def doc_url(self, code: str) -> str | None:
        """Return the buf documentation URL for a rule code.

        Args:
            code: buf rule identifier (e.g. ``PACKAGE_LOWER_SNAKE_CASE``).

        Returns:
            URL to the buf lint rules documentation, or None when the code is
            empty or refers to a non-rule finding (compile/format).
        """
        if not code or code in _NON_RULE_CODES:
            return None
        return DocUrlTemplate.BUF

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Check ``.proto`` files using buf.

        Runs ``buf lint`` for rule violations and ``buf format --diff
        --exit-code`` for formatting problems.

        Args:
            paths: List of file or directory paths to check.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with check results.
        """
        ctx = self.prepare(paths, options)
        if isinstance(ctx, ToolResult):
            return ctx

        all_issues: list[BufIssue] = []
        all_outputs: list[str] = []

        buf_cmd = self._get_executable_command(tool_name="buf")
        common_args = self._build_common_args(ctx.rel_files)

        # buf lint — JSON violations on stdout.
        lint_cmd = buf_cmd + ["lint", *common_args, "--error-format", "json"]
        logger.debug(f"[BufPlugin] Running lint: {' '.join(lint_cmd)} (cwd={ctx.cwd})")
        try:
            lint_result = self._run_subprocess_result(
                cmd=lint_cmd,
                timeout=ctx.timeout,
                cwd=ctx.cwd,
            )
        except subprocess.TimeoutExpired:
            return self._handle_timeout_error(ctx.timeout)

        lint_issues = parse_buf_output(lint_result.stdout)
        all_issues.extend(lint_issues)
        if lint_result.stdout and lint_result.stdout.strip():
            all_outputs.append(lint_result.stdout)

        # buf lint exits non-zero for violations (which land on stdout as
        # JSON) but also for config/module/permission errors written only to
        # stderr. A failing exit with nothing parsed must not read as clean.
        if not lint_result.success and not lint_issues:
            return ToolResult.from_outcome(
                ToolOutcome(execution=Checked(success=False)),
                name=self.definition.name,
                output=(
                    lint_result.stderr.strip()
                    or lint_result.stdout.strip()
                    or "buf lint exited with an error and no results."
                ),
                cwd=ctx.cwd,
            )

        # buf format --diff --exit-code — unified diff of unformatted files.
        fmt_cmd = buf_cmd + ["format", *common_args, "--diff", "--exit-code"]
        logger.debug(
            f"[BufPlugin] Running format check: {' '.join(fmt_cmd)} (cwd={ctx.cwd})",
        )
        try:
            fmt_result = self._run_subprocess_result(
                cmd=fmt_cmd,
                timeout=ctx.timeout,
                cwd=ctx.cwd,
            )
        except subprocess.TimeoutExpired:
            return self._handle_timeout_error(
                ctx.timeout,
                initial_issues=all_issues,
            )

        fmt_issues = parse_buf_format_output(fmt_result.stdout)
        all_issues.extend(fmt_issues)
        if fmt_result.stdout and fmt_result.stdout.strip():
            all_outputs.append(fmt_result.stdout)

        # buf format --exit-code exits 1 when a diff exists (parsed above);
        # any other failure with no diff is a runtime error (unreadable module
        # root, invalid config) that must not read as clean.
        if not fmt_result.success and not fmt_issues:
            return ToolResult.from_outcome(
                ToolOutcome(
                    execution=Checked(success=False),
                    issues_count=len(all_issues),
                ),
                name=self.definition.name,
                output=(
                    fmt_result.stderr.strip()
                    or fmt_result.stdout.strip()
                    or "buf format exited with an error and no diff."
                ),
                issues=all_issues,
                cwd=ctx.cwd,
            )

        count = len(all_issues)
        output = "\n".join(all_outputs) if all_outputs else None

        return ToolResult.from_outcome(
            ToolOutcome(
                execution=Checked(success=count == 0, inspected_files=True),
                issues_count=count,
            ),
            name=self.definition.name,
            output=output if count > 0 else None,
            issues=all_issues,
            cwd=ctx.cwd,
        )

    def fix(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Format ``.proto`` files using ``buf format --write``.

        Lint violations are not auto-fixable and are reported as remaining
        issues; only formatting problems are resolved by this method.

        Args:
            paths: List of file or directory paths to format.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with fix results.
        """
        ctx = self.prepare(
            paths,
            options,
            no_files_message="No .proto files to format.",
        )
        if isinstance(ctx, ToolResult):
            return ctx

        buf_cmd = self._get_executable_command(tool_name="buf")
        common_args = self._build_common_args(ctx.rel_files)

        fmt_check_cmd = buf_cmd + ["format", *common_args, "--diff", "--exit-code"]
        lint_cmd = buf_cmd + ["lint", *common_args, "--error-format", "json"]

        # Count initial formatting + lint issues (before writing).
        try:
            initial_fmt = self._run_subprocess_result(
                cmd=fmt_check_cmd,
                timeout=ctx.timeout,
                cwd=ctx.cwd,
            )
        except subprocess.TimeoutExpired:
            return self._handle_timeout_error(timeout_val=ctx.timeout, initial_count=0)

        initial_issues = parse_buf_format_output(initial_fmt.stdout)

        # buf format --exit-code exits 1 when a diff exists (parsed above); any
        # other failure with no diff is a runtime error (invalid config,
        # unreadable module root, permission error). Continuing into
        # ``--write`` would let a later clean pass report success or "No fixes
        # applied" even though the pre-fix validation failed.
        if not initial_fmt.success and not initial_issues:
            return self._pre_fix_failure(
                result=initial_fmt,
                fallback="buf format exited with an error and no diff.",
                cwd=ctx.cwd,
            )

        try:
            initial_lint = self._run_subprocess_result(
                cmd=lint_cmd,
                timeout=ctx.timeout,
                cwd=ctx.cwd,
            )
        except subprocess.TimeoutExpired:
            return self._handle_timeout_error(
                timeout_val=ctx.timeout,
                initial_count=len(initial_issues),
                initial_issues=initial_issues,
            )

        initial_lint_issues = parse_buf_output(initial_lint.stdout)

        # Same guard for the lint probe: a failing exit with nothing parseable
        # is a runtime error, not "zero issues".
        if not initial_lint.success and not initial_lint_issues:
            return self._pre_fix_failure(
                result=initial_lint,
                fallback="buf lint exited with an error and no results.",
                cwd=ctx.cwd,
                issues=initial_issues,
            )

        initial_issues.extend(initial_lint_issues)
        initial_count = len(initial_issues)

        # Apply formatting in-place.
        fix_cmd = buf_cmd + ["format", *common_args, "--write"]
        logger.debug(f"[BufPlugin] Fixing: {' '.join(fix_cmd)} (cwd={ctx.cwd})")
        try:
            write_result = self._run_subprocess_result(
                cmd=fix_cmd,
                timeout=ctx.timeout,
                cwd=ctx.cwd,
            )
        except subprocess.TimeoutExpired:
            return self._handle_timeout_error(
                timeout_val=ctx.timeout,
                initial_count=initial_count,
                initial_issues=initial_issues,
            )

        # A failed --write (permission error, invalid config) must surface:
        # silently rechecking would report the write failure only as
        # mysteriously-remaining issues, hiding the actual cause. It may have
        # written some files first, so what remains is unknown (#3401).
        if not write_result.success:
            write_error = (
                write_result.stderr.strip()
                or write_result.stdout.strip()
                or "buf format --write exited with an error."
            )
            return ToolResult.from_outcome(
                ToolOutcome(
                    execution=Checked(success=False),
                    accounting=FixUnmeasured(
                        reason=write_error,
                        initial=initial_count,
                    ),
                    issues_count=initial_count,
                ),
                name=self.definition.name,
                output=write_error,
                issues=initial_issues,
                initial_issues=initial_issues,
                cwd=ctx.cwd,
                execution_failed=True,
            )

        # Re-check remaining formatting + lint issues.
        try:
            final_fmt = self._run_subprocess_result(
                cmd=fmt_check_cmd,
                timeout=ctx.timeout,
                cwd=ctx.cwd,
            )
        except subprocess.TimeoutExpired:
            return self._handle_timeout_error(
                timeout_val=ctx.timeout,
                initial_count=initial_count,
                initial_issues=initial_issues,
            )

        final_fmt_issues = parse_buf_format_output(final_fmt.stdout)
        remaining_issues = list(final_fmt_issues)

        try:
            final_lint = self._run_subprocess_result(
                cmd=lint_cmd,
                timeout=ctx.timeout,
                cwd=ctx.cwd,
            )
        except subprocess.TimeoutExpired:
            return self._handle_timeout_error(
                timeout_val=ctx.timeout,
                initial_count=initial_count,
                initial_issues=initial_issues,
            )

        final_lint_issues = parse_buf_output(final_lint.stdout)
        remaining_issues.extend(final_lint_issues)

        # A failed verification pass (format re-check or lint) that produced
        # nothing parseable must not read as "all fixed" — surface the
        # stderr-only failure and retain usable findings without claiming a
        # complete residual or crediting fixes from an incomplete measurement.
        fmt_verification_failed = not final_fmt.success and not final_fmt_issues
        lint_verification_failed = not final_lint.success and not final_lint_issues
        if fmt_verification_failed or lint_verification_failed:
            # Report the error(s) from the command(s) that actually failed —
            # never the stderr of a command that merely emitted warnings
            # alongside parseable issues. When both verification passes fail,
            # both errors are surfaced.
            issues = remaining_issues if remaining_issues else initial_issues
            count = len(issues)
            errors: list[str] = []
            if fmt_verification_failed:
                errors.append(
                    final_fmt.stderr.strip()
                    or final_fmt.stdout.strip()
                    or "buf format verification exited with an error after fixing.",
                )
            if lint_verification_failed:
                errors.append(
                    final_lint.stderr.strip()
                    or final_lint.stdout.strip()
                    or "buf lint verification exited with an error after fixing.",
                )
            verification_error = "\n".join(e for e in errors if e)
            detail = ""
            if remaining_issues:
                detail = f" Found {count} remaining issue(s)."
            return ToolResult.from_outcome(
                ToolOutcome(
                    execution=Checked(success=False),
                    accounting=FixUnmeasured(
                        reason=verification_error,
                        initial=initial_count,
                    ),
                    issues_count=count,
                ),
                name=self.definition.name,
                output=f"{verification_error}{detail}".strip(),
                issues=issues,
                initial_issues=initial_issues,
                cwd=ctx.cwd,
                execution_failed=True,
            )

        remaining_count = len(remaining_issues)
        fixed_count = max(0, initial_count - remaining_count)
        # The write can expose lint findings absent from the initial probes.
        initial_count = max(initial_count, fixed_count + remaining_count)

        summary: list[str] = []
        if fixed_count > 0:
            summary.append(f"Fixed {fixed_count} issue(s)")
        if remaining_count > 0:
            summary.append(
                f"Found {remaining_count} issue(s) that cannot be auto-fixed",
            )
        elif fixed_count > 0:
            summary.append("All issues were successfully auto-fixed")
        final_summary = "\n".join(summary) if summary else "No fixes applied."

        return ToolResult.from_outcome(
            ToolOutcome(
                execution=Checked(success=remaining_count == 0, inspected_files=True),
                accounting=FixMeasured(
                    initial=initial_count,
                    fixed=fixed_count,
                    remaining=remaining_count,
                ),
                issues_count=remaining_count,
            ),
            name=self.definition.name,
            output=final_summary,
            issues=remaining_issues,
            initial_issues=initial_issues,
            cwd=ctx.cwd,
        )
