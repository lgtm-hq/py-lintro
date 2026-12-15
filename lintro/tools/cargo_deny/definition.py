"""cargo-deny tool definition.

cargo-deny is a Rust tool that checks licenses, advisories, bans, and duplicate
dependencies in Cargo projects. It requires a Cargo.toml file and optionally
uses deny.toml for configuration.
"""

from __future__ import annotations

import subprocess  # nosec B404 - used safely with shell disabled
from dataclasses import dataclass
from typing import Any

from lintro._tool_versions import get_min_version
from lintro.enums.capability import Cap
from lintro.enums.doc_url_template import DocUrlTemplate
from lintro.enums.tool_name import ToolName
from lintro.enums.tool_type import ToolType
from lintro.models.core.claim import Claim
from lintro.models.core.tool_outcome import Checked, NoFiles, TimedOut, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.cargo_deny.cargo_deny_parser import (
    parse_cargo_deny_output_with_stats,
)
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.protocol import RUN, ToolDefinition
from lintro.plugins.registry import register_tool
from lintro.tools.core.cargo import resolve_cargo_root
from lintro.tools.core.option_validators import (
    filter_none_options,
    validate_positive_int,
)
from lintro.tools.core.timeout_utils import (
    create_timeout_result,
    run_subprocess_with_timeout,
)

# Constants for cargo-deny configuration
CARGO_DENY_DEFAULT_TIMEOUT: int = 60
CARGO_DENY_FILE_PATTERNS: list[str] = ["Cargo.toml", "deny.toml"]


def _build_cargo_deny_command() -> list[str]:
    """Build the cargo deny check command.

    Returns:
        List of command arguments.
    """
    return [
        "cargo",
        "deny",
        "--format",
        "json",
        "check",
    ]


@register_tool
@dataclass
class CargoDenyPlugin(BaseToolPlugin):
    """cargo-deny security and compliance checker plugin.

    This plugin integrates cargo-deny with Lintro for checking Rust projects
    for license compliance, security advisories, banned dependencies, and
    duplicate dependencies.
    """

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition.

        Returns:
            ToolDefinition containing tool metadata.
        """
        return ToolDefinition(
            name="cargo_deny",
            description=(
                "Checks licenses, advisories, bans, and duplicate dependencies"
            ),
            can_fix=False,
            tool_type=ToolType.SECURITY | ToolType.INFRASTRUCTURE,
            file_patterns=CARGO_DENY_FILE_PATTERNS,
            claims=[
                Claim(
                    patterns=CARGO_DENY_FILE_PATTERNS,
                    capabilities={Cap.CHECK},
                ),
            ],
            reads_tree=True,
            partitionable=False,
            # The verdict follows the RustSec advisory database, not only the lockfile.
            incremental_cacheable=False,
            native_configs=["deny.toml"],
            version_command=["cargo", "deny", "--version"],
            min_version=get_min_version(ToolName.CARGO_DENY),
            default_options={
                "timeout": CARGO_DENY_DEFAULT_TIMEOUT,
            },
            default_timeout=CARGO_DENY_DEFAULT_TIMEOUT,
            option_kinds={
                "timeout": RUN,
            },
        )

    def set_options(
        self,
        timeout: int | None = None,
        **kwargs: Any,
    ) -> None:
        """Set cargo-deny-specific options.

        Args:
            timeout: Timeout in seconds (default: 60).
            **kwargs: Additional options.
        """
        validate_positive_int(timeout, "timeout")

        options = filter_none_options(timeout=timeout)
        super().set_options(**options, **kwargs)

    def doc_url(self, code: str) -> str | None:
        """Return cargo-deny documentation URL.

        Args:
            code: cargo-deny code (e.g., "L001", "A001").

        Returns:
            URL to the cargo-deny documentation, or None if code is empty.
        """
        if not code:
            return None
        return DocUrlTemplate.CARGO_DENY

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Run `cargo deny check` and parse results.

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
            no_files_message="No Cargo files found to check.",
        )
        if isinstance(ctx, ToolResult):
            return ctx

        resolved = resolve_cargo_root(ctx.files, tool_label="cargo-deny")
        cargo_root = resolved.root
        if cargo_root is None:
            return ToolResult.from_outcome(
                ToolOutcome(execution=NoFiles()),
                name=self.definition.name,
                output=resolved.skip_message("cargo-deny"),
            )

        cmd = _build_cargo_deny_command()

        try:
            process_success, output = run_subprocess_with_timeout(
                tool=self,
                cmd=cmd,
                timeout=ctx.timeout,
                cwd=str(cargo_root),
                tool_name="cargo-deny",
            )
        except subprocess.TimeoutExpired:
            timeout_result = create_timeout_result(
                tool=self,
                timeout=ctx.timeout,
                cmd=cmd,
                tool_name="cargo-deny",
            )
            return ToolResult.from_outcome(
                ToolOutcome(
                    execution=TimedOut(timeout_result.output),
                    issues_count=timeout_result.issues_count,
                ),
                name=self.definition.name,
                issues=timeout_result.issues,
            )

        issues, parse_failures_count = parse_cargo_deny_output_with_stats(output=output)
        issues_count = len(issues)
        # Failed invocations may mix parsed findings with plain-text execution errors.
        preserve_output = not process_success or parse_failures_count > 0

        # A non-zero exit can mean findings or an execution error. Zero parsed
        # findings must never turn a failed invocation into a clean check.
        # Any parsed finding still fails the check, including warnings on exit 0.
        return ToolResult.from_outcome(
            ToolOutcome(
                execution=Checked(
                    success=process_success
                    and issues_count == 0
                    and (parse_failures_count == 0),
                    inspected_files=True,
                ),
                issues_count=issues_count,
            ),
            name=self.definition.name,
            output=output if preserve_output else None,
            issues=issues,
            parse_failures_count=parse_failures_count,
        )

    def fix(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """cargo-deny cannot fix issues, only report them.

        Args:
            paths: List of file or directory paths to fix.
            options: Tool-specific options.

        Returns:
            Never returns; always raises.

        Raises:
            NotImplementedError: cargo-deny does not support fixing issues.
        """
        raise NotImplementedError(
            "cargo-deny cannot automatically fix issues. Run 'lintro check' to "
            "see issues and resolve them manually.",
        )
