"""Taplo tool definition.

Taplo is a TOML toolkit with linting and formatting capabilities.
It validates TOML syntax and can format TOML files consistently.
"""

from __future__ import annotations

import glob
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
from lintro.parsers.base_parser import strip_ansi_codes
from lintro.parsers.taplo.taplo_issue import TaploIssue
from lintro.parsers.taplo.taplo_parser import parse_taplo_output
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.protocol import ToolDefinition
from lintro.plugins.registry import register_tool
from lintro.tools.core.option_validators import (
    filter_none_options,
    validate_bool,
    validate_str,
)
from lintro.utils.option_paths import option_path_value

# Constants for Taplo configuration
TAPLO_DEFAULT_TIMEOUT: int = 30
TAPLO_FILE_PATTERNS: list[str] = ["*.toml"]


@register_tool
@dataclass
class TaploPlugin(BaseToolPlugin):
    """Taplo TOML linter and formatter plugin.

    This plugin integrates Taplo with Lintro for linting and formatting
    TOML files.
    """

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition.

        Returns:
            ToolDefinition containing tool metadata.
        """
        return ToolDefinition(
            name="taplo",
            description="TOML toolkit with linting and formatting capabilities",
            can_fix=True,
            tool_type=ToolType.LINTER | ToolType.FORMATTER,
            file_patterns=TAPLO_FILE_PATTERNS,
            claims=[
                Claim(
                    patterns=TAPLO_FILE_PATTERNS,
                    capabilities={Cap.FORMAT, Cap.CHECK},
                ),
            ],
            reads_tree=True,
            partitionable=True,
            native_configs=["taplo.toml", ".taplo.toml"],
            version_command=["taplo", "--version"],
            min_version=get_min_version(ToolName.TAPLO),
            default_options={
                "timeout": TAPLO_DEFAULT_TIMEOUT,
                "schema": None,
                "aligned_arrays": None,
                "aligned_entries": None,
                "array_trailing_comma": None,
                "indent_string": None,
                "reorder_keys": None,
            },
            default_timeout=TAPLO_DEFAULT_TIMEOUT,
        )

    def set_options(
        self,
        schema: str | None = None,
        aligned_arrays: bool | None = None,
        aligned_entries: bool | None = None,
        array_trailing_comma: bool | None = None,
        indent_string: str | None = None,
        reorder_keys: bool | None = None,
        **kwargs: Any,
    ) -> None:
        """Set Taplo-specific options with validation.

        Args:
            schema: Path or URL to JSON schema for validation.
            aligned_arrays: Align array entries.
            aligned_entries: Align table entries.
            array_trailing_comma: Add trailing comma in arrays.
            indent_string: Indentation string (default: 2 spaces).
            reorder_keys: Reorder keys alphabetically.
            **kwargs: Additional base options.
        """
        validate_str(schema, "schema")
        validate_bool(aligned_arrays, "aligned_arrays")
        validate_bool(aligned_entries, "aligned_entries")
        validate_bool(array_trailing_comma, "array_trailing_comma")
        validate_str(indent_string, "indent_string")
        validate_bool(reorder_keys, "reorder_keys")

        options = filter_none_options(
            schema=schema,
            aligned_arrays=aligned_arrays,
            aligned_entries=aligned_entries,
            array_trailing_comma=array_trailing_comma,
            indent_string=indent_string,
            reorder_keys=reorder_keys,
        )
        super().set_options(**options, **kwargs)

    def _build_format_args(self) -> list[str]:
        """Build formatting CLI arguments for Taplo.

        Returns:
            CLI arguments for Taplo formatting options.
        """
        args: list[str] = []

        if self.options.get("aligned_arrays"):
            args.append("--option=aligned_arrays=true")
        if self.options.get("aligned_entries"):
            args.append("--option=aligned_entries=true")
        if self.options.get("array_trailing_comma"):
            args.append("--option=array_trailing_comma=true")
        if self.options.get("indent_string"):
            args.append(f"--option=indent_string={self.options['indent_string']}")
        if self.options.get("reorder_keys"):
            args.append("--option=reorder_keys=true")

        return args

    def _build_fmt_check_cmd(self, targets: list[str]) -> list[str]:
        """Build the ``taplo fmt --check`` command that reports unformatted files.

        ``--diff`` is not for display. Taplo 0.10 sometimes exits before its
        log writer flushes, so the ``ERROR ... path=`` line naming an
        unformatted file can be lost while the exit code still says 1. The
        patch ``--diff`` prints on stdout is always complete, and its header
        names the file (#3709).

        Args:
            targets: Glob-escaped file arguments.

        Returns:
            The full command.
        """
        cmd: list[str] = self._get_executable_command(tool_name="taplo") + [
            "fmt",
            "--check",
            "--diff",
        ]
        cmd.extend(self._build_format_args())
        cmd.extend(targets)
        return cmd

    def _build_lint_args(self) -> list[str]:
        """Build linting CLI arguments for Taplo.

        Returns:
            CLI arguments for Taplo linting options.
        """
        args: list[str] = []

        if self.options.get("schema"):
            args.extend(["--schema", option_path_value(str(self.options["schema"]))])

        return args

    def _handle_timeout_error(
        self,
        timeout_val: float,
        initial_count: int | None = None,
        initial_issues: list[TaploIssue] | None = None,
    ) -> ToolResult:
        """Handle timeout errors consistently.

        Args:
            timeout_val: The timeout value that was exceeded.
            initial_count: Optional initial issues count for fix operations.
            initial_issues: Optional list of initial issues found before timeout.

        Follows the shared timeout accounting model (see
        :mod:`lintro.tools.core.timeout_utils`): a timeout is an execution
        failure reported via ``timed_out=True`` and ``success=False``, never a
        lint finding, so it does not contribute to the issue counts.

        Returns:
            Standardized timeout error result.
        """
        timeout_msg = (
            f"Taplo execution timed out ({timeout_val}s limit exceeded).\n\n"
            "This may indicate:\n"
            "  - Large codebase taking too long to process\n"
            "  - Need to increase timeout via --tool-options taplo:timeout=N"
        )
        if initial_count is not None and initial_count > 0:
            combined_issues = list(initial_issues or [])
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
                name=self.definition.name,
                issues=combined_issues,
            )
        return ToolResult.from_outcome(
            ToolOutcome(execution=TimedOut(timeout_msg)),
            name=self.definition.name,
            issues=[],
        )

    def doc_url(self, code: str) -> str | None:
        """Return Taplo documentation URL.

        Args:
            code: Taplo rule code (e.g., "invalid_value").

        Returns:
            URL to the Taplo documentation, or None if code is empty.
        """
        if not code:
            return None
        return DocUrlTemplate.TAPLO

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Check TOML files using Taplo.

        Runs both `taplo lint` for syntax errors and `taplo fmt --check`
        for formatting issues.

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

        all_issues: list[TaploIssue] = []
        all_outputs: list[str] = []
        all_success: bool = True

        # Taplo expands glob patterns even for existing literal file names.
        targets = [glob.escape(path) for path in ctx.rel_files]

        # Run taplo lint for syntax errors
        lint_cmd: list[str] = self._get_executable_command(tool_name="taplo") + ["lint"]
        lint_cmd.extend(self._build_lint_args())
        lint_cmd.extend(targets)

        logger.debug(
            f"[TaploPlugin] Running lint: {' '.join(lint_cmd)} (cwd={ctx.cwd})",
        )
        try:
            lint_success, lint_output = self._run_subprocess(
                cmd=lint_cmd,
                timeout=ctx.timeout,
                cwd=ctx.cwd,
            )
        except subprocess.TimeoutExpired:
            return self._handle_timeout_error(ctx.timeout)

        if not lint_success:
            all_success = False
        if lint_output:
            all_outputs.append(lint_output)
            lint_issues = parse_taplo_output(output=lint_output)
            all_issues.extend(lint_issues)

        # Run taplo fmt --check for formatting issues
        fmt_cmd = self._build_fmt_check_cmd(targets)

        logger.debug(
            f"[TaploPlugin] Running format check: {' '.join(fmt_cmd)} (cwd={ctx.cwd})",
        )
        try:
            fmt_success, fmt_output = self._run_subprocess(
                cmd=fmt_cmd,
                timeout=ctx.timeout,
                cwd=ctx.cwd,
            )
        except subprocess.TimeoutExpired:
            return self._handle_timeout_error(ctx.timeout)

        if not fmt_success:
            all_success = False
        if fmt_output:
            all_outputs.append(fmt_output)
            # Format check output may contain file paths of files that need formatting
            fmt_issues = parse_taplo_output(output=fmt_output)
            all_issues.extend(fmt_issues)

        count = len(all_issues)
        output = (
            strip_ansi_codes("\n".join(all_outputs)).strip() if all_outputs else None
        )
        if not all_success and count == 0:
            # A non-zero exit that names no finding is not a verdict. Say so
            # and keep what taplo printed, rather than a bare failure (#3709).
            # The files were not checked, so none is recorded as checked.
            return ToolResult.from_outcome(
                ToolOutcome(execution=Checked(success=False)),
                name=self.definition.name,
                output=(
                    "taplo exited non-zero without reporting a finding.\n"
                    f"{output or 'taplo printed nothing.'}"
                ),
                issues=[],
                cwd=ctx.cwd,
                execution_failed=True,
            )
        # Both invocations were handed ctx.rel_files and returned (#3578).
        self._record_checked(ctx.files)

        return ToolResult.from_outcome(
            ToolOutcome(
                execution=Checked(
                    success=all_success and count == 0,
                    inspected_files=True,
                ),
                issues_count=count,
            ),
            name=self.definition.name,
            output=output if count > 0 else None,
            issues=all_issues,
            cwd=ctx.cwd,
        )

    def fix(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Format TOML files using Taplo.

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
            no_files_message="No TOML files to format.",
        )
        if isinstance(ctx, ToolResult):
            return ctx

        # Build check command for before/after comparison
        targets = [glob.escape(path) for path in ctx.rel_files]
        check_cmd = self._build_fmt_check_cmd(targets)

        # Count initial formatting issues
        try:
            _, initial_output = self._run_subprocess(
                cmd=check_cmd,
                timeout=ctx.timeout,
                cwd=ctx.cwd,
            )
        except subprocess.TimeoutExpired:
            return self._handle_timeout_error(timeout_val=ctx.timeout, initial_count=0)

        initial_issues = parse_taplo_output(output=initial_output)
        initial_count = len(initial_issues)

        # Also check for lint errors (syntax issues that formatting won't fix)
        lint_cmd: list[str] = self._get_executable_command(tool_name="taplo") + ["lint"]
        lint_cmd.extend(self._build_lint_args())
        lint_cmd.extend(targets)

        try:
            _, lint_output = self._run_subprocess(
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

        lint_issues = parse_taplo_output(output=lint_output)
        initial_issues.extend(lint_issues)
        initial_count = len(initial_issues)

        # Apply formatting with taplo fmt
        fix_cmd: list[str] = self._get_executable_command(tool_name="taplo") + ["fmt"]
        fix_cmd.extend(self._build_format_args())
        fix_cmd.extend(targets)

        logger.debug(f"[TaploPlugin] Fixing: {' '.join(fix_cmd)} (cwd={ctx.cwd})")
        try:
            fix_success, fix_output = self._run_subprocess(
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

        # No post-fix re-lint here. Taplo used to re-run `fmt --check` and
        # `lint` in-process to count what survived; #1743 replaced that (and
        # the three other private implementations of the same idea) with the
        # run-level verify pass, which is the only place that can also see a
        # later tool undoing this one's work. What this method still owns is
        # the pre-fix measurement the verify pass subtracts from — and the exit
        # status of the mutation command itself, which no verify pass can
        # recover: a `taplo fmt` that could not write reports nothing to find
        # afterwards, so a dropped failure would read as a clean run. The
        # failed write may have formatted some files first, so what remains
        # is unknown, and a clean convergence retry must not replace the
        # failure (#3401).
        if not fix_success:
            failure_output = (fix_output or "").strip()
            return ToolResult.from_outcome(
                ToolOutcome(
                    execution=Checked(success=False),
                    accounting=FixUnmeasured(
                        "taplo fmt failed before what remains was measured.",
                        initial=initial_count,
                    ),
                    issues_count=initial_count,
                ),
                name=self.definition.name,
                output=f"taplo fmt failed.\n{failure_output}".strip(),
                issues=list(initial_issues),
                initial_issues=initial_issues,
                cwd=ctx.cwd,
                execution_failed=True,
            )

        fixed_count = initial_count
        final_summary = (
            f"Fixed {fixed_count} issue(s)" if fixed_count else "No fixes applied."
        )

        return ToolResult.from_outcome(
            ToolOutcome(
                execution=Checked(success=True, inspected_files=True),
                accounting=FixMeasured(
                    initial=initial_count,
                    fixed=fixed_count,
                    remaining=0,
                ),
            ),
            name=self.definition.name,
            output=final_summary,
            issues=[],
            initial_issues=initial_issues,
            cwd=ctx.cwd,
        )
