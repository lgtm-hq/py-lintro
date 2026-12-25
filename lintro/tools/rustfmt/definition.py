"""Rustfmt tool definition.

Rustfmt is Rust's official code formatter. It enforces a consistent style
by parsing Rust code and re-printing it with its own rules. It runs via
`cargo fmt` and requires a Cargo.toml file in the project.
"""

from __future__ import annotations

import subprocess  # nosec B404 - used safely with shell disabled
from dataclasses import dataclass
from typing import Any

from lintro._tool_versions import get_min_version
from lintro.enums.capability import Cap
from lintro.enums.tool_name import ToolName
from lintro.enums.tool_type import ToolType
from lintro.models.core.claim import Claim
from lintro.models.core.tool_outcome import (
    Checked,
    FixMeasured,
    FixUnmeasured,
    NoFiles,
    TimedOut,
    ToolOutcome,
)
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.rustfmt.rustfmt_parser import parse_rustfmt_output
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.protocol import RUN, ToolDefinition
from lintro.plugins.registry import register_tool
from lintro.tools.core.batch_runner import (
    BatchCheckPolicy,
    BatchOutput,
    batch_fix_timeout_result,
    run_batch_check,
)
from lintro.tools.core.cargo import resolve_cargo_root
from lintro.tools.core.option_validators import (
    filter_none_options,
    validate_positive_int,
)
from lintro.tools.core.timeout_utils import (
    run_subprocess_with_timeout,
)

# Constants for Rustfmt configuration
RUSTFMT_DEFAULT_TIMEOUT: int = 60
RUSTFMT_FILE_PATTERNS: list[str] = ["*.rs"]


def _build_rustfmt_check_command() -> list[str]:
    """Build the cargo fmt check command.

    Returns:
        List of command arguments.
    """
    return ["cargo", "fmt", "--all", "--", "--check"]


def _build_rustfmt_fix_command() -> list[str]:
    """Build the cargo fmt fix command.

    Returns:
        List of command arguments.
    """
    return ["cargo", "fmt", "--all"]


@register_tool
@dataclass
class RustfmtPlugin(BaseToolPlugin):
    """Rustfmt Rust formatter plugin.

    This plugin integrates Rust's rustfmt formatter with Lintro for formatting
    Rust code consistently.
    """

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition.

        Returns:
            ToolDefinition containing tool metadata.
        """
        return ToolDefinition(
            name="rustfmt",
            description="Rust's official code formatter",
            can_fix=True,
            tool_type=ToolType.FORMATTER,
            file_patterns=RUSTFMT_FILE_PATTERNS,
            claims=[
                Claim(
                    patterns=RUSTFMT_FILE_PATTERNS,
                    capabilities={Cap.FORMAT, Cap.CHECK},
                ),
            ],
            reads_tree=True,
            partitionable=False,
            native_configs=["rustfmt.toml", ".rustfmt.toml"],
            version_command=["rustfmt", "--version"],
            min_version=get_min_version(ToolName.RUSTFMT),
            default_options={
                "timeout": RUSTFMT_DEFAULT_TIMEOUT,
            },
            default_timeout=RUSTFMT_DEFAULT_TIMEOUT,
            option_kinds={
                "timeout": RUN,
            },
        )

    def set_options(
        self,
        timeout: int | None = None,
        **kwargs: Any,
    ) -> None:
        """Set Rustfmt-specific options.

        Args:
            timeout: Timeout in seconds (default: 60).
            **kwargs: Additional options.
        """
        validate_positive_int(timeout, "timeout")

        options = filter_none_options(timeout=timeout)
        super().set_options(**options, **kwargs)

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Run `cargo fmt -- --check` and parse formatting issues.

        Args:
            paths: List of file or directory paths to check.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with check results.
        """
        # Use shared preparation for version check, path validation, file discovery
        ctx = self.prepare(
            paths,
            options,
            no_files_message="No Rust files found to check.",
        )
        if isinstance(ctx, ToolResult):
            return ctx

        resolved = resolve_cargo_root(ctx.files, tool_label="rustfmt")
        cargo_root = resolved.root
        if cargo_root is None:
            return ToolResult.from_outcome(
                ToolOutcome(execution=NoFiles()),
                name=self.definition.name,
                output=resolved.skip_message("rustfmt"),
            )

        cmd = _build_rustfmt_check_command()

        # `cargo fmt --check` exits non-zero both for diffs and for real
        # failures, so keep the raw output whenever anything went wrong.
        return run_batch_check(
            ctx,
            plugin=self,
            cmd=cmd,
            parse=lambda output: parse_rustfmt_output(output=output),
            policy=BatchCheckPolicy(
                output=BatchOutput.ON_ISSUES_OR_EXIT_FAILURE,
                tool_name="rustfmt",
            ),
            cwd=str(cargo_root),
        )

    def fix(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Run `cargo fmt --all` and report what the pre-fix check found as fixed.

        Args:
            paths: List of file or directory paths to fix.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with fix results.
        """
        # Use shared preparation for version check, path validation, file discovery
        ctx = self.prepare(
            paths,
            options,
            no_files_message="No Rust files found to fix.",
        )
        if isinstance(ctx, ToolResult):
            return ctx

        resolved = resolve_cargo_root(ctx.files, tool_label="rustfmt")
        cargo_root = resolved.root
        if cargo_root is None:
            return ToolResult.from_outcome(
                ToolOutcome(
                    execution=NoFiles(),
                    accounting=FixMeasured(initial=0, fixed=0, remaining=0),
                ),
                name=self.definition.name,
                output=resolved.skip_message("rustfmt"),
            )

        check_cmd = _build_rustfmt_check_command()

        # First, count issues before fixing
        try:
            check_success, output_check = run_subprocess_with_timeout(
                tool=self,
                cmd=check_cmd,
                timeout=ctx.timeout,
                cwd=str(cargo_root),
                tool_name="rustfmt",
            )
        except subprocess.TimeoutExpired:
            # Timeout on initial check - can't determine issue counts
            return batch_fix_timeout_result(
                plugin=self,
                timeout=ctx.timeout,
                initial_issues=[],
                cmd=check_cmd,
                tool_name="rustfmt",
                cwd=str(cargo_root),
            )

        initial_issues = parse_rustfmt_output(output=output_check)
        initial_count = len(initial_issues)
        # A failing check that lists no diff failed for another reason, so it
        # measured nothing: its zero must not become a measured count.
        probe_failed = not check_success and not initial_issues

        # Run fix
        fix_cmd = _build_rustfmt_fix_command()
        try:
            fix_success, fix_output = run_subprocess_with_timeout(
                tool=self,
                cmd=fix_cmd,
                timeout=ctx.timeout,
                cwd=str(cargo_root),
                tool_name="rustfmt",
            )
        except subprocess.TimeoutExpired:
            timeout_result = batch_fix_timeout_result(
                plugin=self,
                timeout=ctx.timeout,
                initial_issues=initial_issues,
                cmd=fix_cmd,
                tool_name="rustfmt",
                cwd=str(cargo_root),
            )
            if not probe_failed:
                return timeout_result
            return timeout_result.with_outcome(
                ToolOutcome(
                    execution=TimedOut(timeout_result.output),
                    accounting=FixUnmeasured(
                        "cargo fmt timed out after cargo fmt --check failed "
                        "without reporting a diff.",
                    ),
                ),
            )

        # A failed fix may have rewritten some files before it stopped, so
        # what remains is unknown, not "everything". It is an execution
        # failure a clean convergence retry cannot replace (#3401).
        if not fix_success:
            if probe_failed and not fix_output.strip():
                fix_output = output_check
            return ToolResult.from_outcome(
                ToolOutcome(
                    execution=Checked(success=False),
                    accounting=FixUnmeasured(
                        "cargo fmt failed before what remains was measured.",
                        initial=None if probe_failed else initial_count,
                    ),
                    issues_count=initial_count,
                ),
                name=self.definition.name,
                output=fix_output,
                issues=initial_issues,
                initial_issues=initial_issues,
                cwd=str(cargo_root),
                execution_failed=True,
            )

        if probe_failed:
            return ToolResult.from_outcome(
                ToolOutcome(
                    execution=Checked(success=False),
                    accounting=FixUnmeasured(
                        "cargo fmt --check failed without reporting a diff.",
                    ),
                ),
                name=self.definition.name,
                output=(
                    "cargo fmt --check failed before formatting, so what "
                    f"cargo fmt fixed is unknown.\n{output_check}"
                ).strip(),
                issues=[],
                cwd=str(cargo_root),
                execution_failed=True,
            )

        # No private recheck: a successful `cargo fmt` resolved every diff the
        # pre-fix check found, and the run-level verify pass (#1743) measures
        # the residual once, after every mutating tool has run (#2607).
        return ToolResult.from_outcome(
            ToolOutcome(
                execution=Checked(success=True, inspected_files=True),
                accounting=FixMeasured(
                    initial=initial_count,
                    fixed=initial_count,
                    remaining=0,
                ),
            ),
            name=self.definition.name,
            output=None,
            issues=[],
            initial_issues=initial_issues,
            # rustfmt runs from the crate root and its parser can report paths
            # relative to it. The run-level verify pass (#1743) resolves each
            # issue's file against this directory to decide whether the file
            # was rewritten, so dropping it would overstate the residual.
            cwd=str(cargo_root),
        )
