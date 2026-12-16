"""Svelte-check tool definition.

Svelte-check is the official type checker and linter for Svelte components.
It provides TypeScript type checking, unused CSS detection, and accessibility
hints for `.svelte` files.

Example:
    # Check Svelte project
    lintro check src/ --tools svelte-check

    # Check with specific threshold
    lintro check src/ --tools svelte-check \
        --tool-options "svelte-check:threshold=warning"
"""

from __future__ import annotations

import subprocess  # nosec B404 - used safely with shell disabled
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

from loguru import logger

from lintro._tool_versions import get_min_version
from lintro.enums.capability import Cap
from lintro.enums.tool_name import ToolName
from lintro.enums.tool_type import ToolType
from lintro.models.core.claim import Claim
from lintro.models.core.tool_outcome import Checked, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.base_parser import strip_ansi_codes
from lintro.parsers.svelte_check.svelte_check_parser import parse_svelte_check_output
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.protocol import RUN, ToolDefinition
from lintro.plugins.registry import register_tool
from lintro.tools.core.batch_runner import batch_timeout_result
from lintro.tools.core.node_modules import ensure_node_modules
from lintro.tools.core.option_validators import (
    filter_none_options,
    validate_option_types,
)
from lintro.utils.option_paths import option_path_value

# Constants for Svelte-check configuration
SVELTE_CHECK_DEFAULT_TIMEOUT: int = 120
SVELTE_CHECK_FILE_PATTERNS: list[str] = ["*.svelte"]
SVELTE_CHECK_THRESHOLDS: tuple[str, ...] = ("error", "warning", "hint")


@register_tool
@dataclass
class SvelteCheckPlugin(BaseToolPlugin):
    """Svelte-check type checking plugin.

    This plugin integrates svelte-check with Lintro for static type checking
    and linting of Svelte components.
    """

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition.

        Returns:
            ToolDefinition containing tool metadata.
        """
        return ToolDefinition(
            name="svelte-check",
            description="Svelte type checker and linter for Svelte components",
            can_fix=False,
            tool_type=ToolType.LINTER | ToolType.TYPE_CHECKER,
            file_patterns=SVELTE_CHECK_FILE_PATTERNS,
            claims=[
                Claim(
                    patterns=SVELTE_CHECK_FILE_PATTERNS,
                    capabilities={Cap.CHECK},
                ),
            ],
            reads_tree=True,
            partitionable=False,
            native_configs=[
                "svelte.config.js",
                "svelte.config.ts",
                "svelte.config.mjs",
            ],
            # Static on purpose: resolving the command here would run the
            # Node chain (and print the registry-fallback notice) whenever the
            # registry is built. Version probing resolves the project-local
            # binary itself via ``resolve_version_command``.
            version_command=["svelte-check", "--version"],
            min_version=get_min_version(ToolName.SVELTE_CHECK),
            default_options={
                "timeout": SVELTE_CHECK_DEFAULT_TIMEOUT,
                "threshold": "error",  # error, warning, or hint
                "tsconfig": None,
            },
            default_timeout=SVELTE_CHECK_DEFAULT_TIMEOUT,
            option_kinds={
                "timeout": RUN,
                "threshold": RUN.because(
                    "a severity threshold that gates the run is lintro's policy",
                ),
                "tsconfig": RUN.because("selects the TypeScript project"),
            },
        )

    def set_options(
        self,
        threshold: str | None = None,
        tsconfig: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Set svelte-check-specific options.

        Args:
            threshold: Minimum severity to report ("error", "warning", "hint").
            tsconfig: Path to tsconfig.json file.
            **kwargs: Other tool options.

        Raises:
            ValueError: If any provided option is of an unexpected type.
        """
        options = filter_none_options(threshold=threshold, tsconfig=tsconfig)
        validate_option_types(
            options,
            {"threshold": str, "tsconfig": (str, "string path")},
        )
        if threshold is not None and threshold not in SVELTE_CHECK_THRESHOLDS:
            raise ValueError("threshold must be 'error', 'warning', or 'hint'")
        super().set_options(**options, **kwargs)

    def _get_svelte_check_command(self, cwd: Path | None = None) -> list[str]:
        """Get the command to run svelte-check.

        Delegates to the shared Node.js resolution chain: a project-local
        ``svelte-check`` install wins, then ``PATH``, then a version-pinned
        ``bunx``/``npx`` invocation (#1811). svelte-check is almost always a
        devDependency of the Svelte project it checks, so the local install is
        the one that matches the project's Svelte version.

        Args:
            cwd: Directory svelte-check will run in, when known.

        Returns:
            Command arguments for svelte-check.
        """
        return self._get_executable_command(tool_name="svelte-check", cwd=cwd)

    def _find_svelte_config(self, cwd: Path) -> Path | None:
        """Find svelte config file in the working directory.

        Args:
            cwd: Working directory to search for config.

        Returns:
            Path to svelte config if found, None otherwise.
        """
        config_names = ["svelte.config.js", "svelte.config.ts", "svelte.config.mjs"]
        for config_name in config_names:
            config_path = cwd / config_name
            if config_path.exists():
                return config_path
        return None

    def _build_command(
        self,
        options: dict[str, object] | None = None,
        cwd: Path | None = None,
    ) -> list[str]:
        """Build the svelte-check invocation command.

        Args:
            options: Options dict to use for flags. Defaults to self.options.
            cwd: Directory svelte-check will run in, used to resolve a
                project-local install.

        Returns:
            A list of command arguments ready to be executed.
        """
        if options is None:
            options = self.options

        cmd: list[str] = self._get_svelte_check_command(cwd=cwd)

        # Use machine-verbose output for parseable format
        cmd.extend(["--output", "machine-verbose"])

        # Threshold option
        threshold = options.get("threshold", "error")
        if threshold:
            cmd.extend(["--threshold", str(threshold)])

        # Tsconfig option
        tsconfig = options.get("tsconfig")
        if tsconfig:
            cmd.extend(["--tsconfig", option_path_value(str(tsconfig))])

        return cmd

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Check files with svelte-check.

        Svelte-check runs on the entire project and uses the project's
        svelte.config and tsconfig.json for configuration.

        Args:
            paths: List of file or directory paths to check.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with check results.
        """
        # Merge runtime options
        merged_options = dict(self.options)
        merged_options.update(options)

        # Use shared preparation for version check, path validation, file discovery
        ctx = self.prepare(
            paths,
            merged_options,
            no_files_message="No Svelte files to check.",
        )

        if isinstance(ctx, ToolResult):
            return ctx

        logger.debug("[svelte-check] Discovered {} Svelte file(s)", len(ctx.files))

        cwd_path = Path(ctx.cwd)

        # Warn if no svelte config found, but still proceed with defaults
        svelte_config = self._find_svelte_config(cwd_path)
        if not svelte_config:
            logger.warning(
                "[svelte-check] No svelte.config.* found — proceeding with defaults",
            )

        # Dependencies must be on disk before svelte-check can resolve them.
        skip_result = ensure_node_modules(
            plugin=self,
            cwd=cwd_path,
            auto_install=bool(merged_options.get("auto_install", False)),
            tool_label="svelte-check",
        )
        if skip_result is not None:
            return skip_result

        # Build command
        cmd = self._build_command(
            options=merged_options,
            cwd=Path(ctx.cwd),
        )
        logger.debug("[svelte-check] Running with cwd={} and cmd={}", ctx.cwd, cmd)

        try:
            success, output = self._run_subprocess(
                cmd=cmd,
                timeout=ctx.timeout,
                cwd=ctx.cwd,
            )
        except subprocess.TimeoutExpired:
            return batch_timeout_result(
                plugin=self,
                timeout=ctx.timeout,
                cmd=cmd,
                issues=[],
            )
        except FileNotFoundError as e:
            return ToolResult.from_outcome(
                ToolOutcome(execution=Checked(success=False)),
                name=self.definition.name,
                output=f"svelte-check not found: {e}\n\n"
                "Please ensure svelte-check is installed:\n"
                "  - Run 'bun add -D svelte-check' or 'npm install -D svelte-check'\n"
                "  - Or install globally: 'bun add -g svelte-check'",
            )
        except OSError as e:
            logger.error("[svelte-check] Failed to run svelte-check: {}", e)
            return ToolResult.from_outcome(
                ToolOutcome(execution=Checked(success=False)),
                name=self.definition.name,
                output="svelte-check execution failed: " + str(e),
            )

        # Parse output
        all_issues = parse_svelte_check_output(output=output or "")
        issues_count = len(all_issues)

        # Normalize output for fallback analysis
        normalized_output = strip_ansi_codes(output) if output else ""

        # Handle dependency errors
        if not success and issues_count == 0 and normalized_output:
            if (
                "Cannot find module" in normalized_output
                or "Cannot find type definition" in normalized_output
            ):
                helpful_output = (
                    f"svelte-check configuration error:\n{normalized_output}\n\n"
                    "This usually means dependencies aren't installed.\n"
                    "Suggestions:\n"
                    "  - Run 'bun install' or 'npm install' in your project\n"
                    "  - Use '--auto-install' flag to auto-install dependencies"
                )
                return ToolResult.from_outcome(
                    ToolOutcome(execution=Checked(success=False)),
                    name=self.definition.name,
                    output=helpful_output,
                )

            # Generic failure
            return ToolResult.from_outcome(
                ToolOutcome(execution=Checked(success=False)),
                name=self.definition.name,
                output=normalized_output or "svelte-check execution failed.",
            )

        if not success and issues_count == 0:
            return ToolResult.from_outcome(
                ToolOutcome(execution=Checked(success=False)),
                name=self.definition.name,
                output="svelte-check execution failed.",
            )

        return ToolResult.from_outcome(
            ToolOutcome(
                execution=Checked(
                    success=success and issues_count == 0,
                    inspected_files=True,
                ),
                issues_count=issues_count,
            ),
            name=self.definition.name,
            output=None,
            issues=all_issues,
        )

    def fix(self, paths: list[str], options: dict[str, object]) -> NoReturn:
        """Svelte-check does not support auto-fixing.

        Args:
            paths: Paths or files passed for completeness.
            options: Runtime options (unused).

        Raises:
            NotImplementedError: Always, because svelte-check cannot fix issues.
        """
        raise NotImplementedError(
            "svelte-check cannot automatically fix issues. Type errors and "
            "linting issues require manual code changes.",
        )
