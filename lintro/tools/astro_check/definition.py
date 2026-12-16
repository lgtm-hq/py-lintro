"""Astro check tool definition.

Astro check is Astro's built-in type checking command that provides TypeScript
diagnostics for `.astro` files including frontmatter scripts, component props,
and template expressions.

Example:
    # Check Astro project
    lintro check src/ --tools astro-check

    # Check with specific root
    lintro check . --tools astro-check --tool-options "astro-check:root=./packages/web"
"""

from __future__ import annotations

import re
import subprocess  # nosec B404 - used safely with shell disabled
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, NoReturn

from loguru import logger

from lintro._tool_versions import get_min_version
from lintro.enums.capability import Cap
from lintro.enums.doc_url_template import DocUrlTemplate
from lintro.enums.tool_name import ToolName
from lintro.enums.tool_type import ToolType
from lintro.models.core.claim import Claim
from lintro.models.core.tool_outcome import Checked, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.astro_check.astro_check_parser import parse_astro_check_output
from lintro.parsers.base_parser import strip_ansi_codes
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.protocol import RUN, ToolDefinition
from lintro.plugins.registry import register_tool
from lintro.tools.core.batch_runner import batch_timeout_result
from lintro.tools.core.node_modules import ensure_node_modules
from lintro.tools.core.option_validators import (
    OptionSchema,
    validate_option_types,
)
from lintro.utils.env import get_subprocess_env

# Constants for Astro check configuration
ASTRO_CHECK_DEFAULT_TIMEOUT: int = 120
ASTRO_CHECK_FILE_PATTERNS: list[str] = ["*.astro"]
_ASTRO_CONFIG_NAMES: tuple[str, ...] = (
    "astro.config.mjs",
    "astro.config.ts",
    "astro.config.js",
    "astro.config.cjs",
)

# Expected types for astro-check-specific options, validated in set_options().
ASTRO_CHECK_OPTION_TYPES: OptionSchema = {
    "root": (str, "string path"),
}

# The summary every completed ``astro check`` run prints, findings or not:
# ``Result (3 files):``. A zero exit without it checked nothing (#3630).
_RESULT_SUMMARY: re.Pattern[str] = re.compile(r"^Result \(\d+ files?\):", re.MULTILINE)

# Astro's own error when the project lacks the packages ``astro check`` loads.
# It is printed only after astro has declined to install them, which with
# ``CI`` set it always does, exiting 1 (#3630).
_MISSING_PACKAGES: re.Pattern[str] = re.compile(
    r"`@astrojs/check` and `typescript` packages are required",
)

_MISSING_PACKAGES_HINT: str = (
    "astro check did not run: the project does not have @astrojs/check and "
    "typescript installed\n"
    "Add them to the project and run lintro again, for example:\n"
    "  bun add -d @astrojs/check typescript\n"
    "  npm install -D @astrojs/check typescript\n"
    "lintro never installs them for you."
)

_CANNOT_FIND_MODULE_HINT: str = (
    "astro check configuration error: a module or type definition is missing\n"
    "This usually means dependencies aren't installed.\n"
    "Suggestions:\n"
    "  - Run 'bun install' or 'npm install' in your project\n"
    "  - Use '--auto-install' flag to auto-install dependencies"
)


def _failure_output(*, success: bool, output: str) -> str:
    """Word an ``astro check`` run that produced no verdict.

    The first line is what the summary table's Notes column quotes, so it
    states the cause; astro's own output follows it.

    Args:
        success: Whether astro exited 0.
        output: Astro's combined output, terminal codes removed.

    Returns:
        The result output, leading with the reason.
    """
    if _MISSING_PACKAGES.search(output):
        lead = _MISSING_PACKAGES_HINT
    elif "Cannot find module" in output or "Cannot find type definition" in output:
        lead = _CANNOT_FIND_MODULE_HINT
    elif success:
        lead = "astro check exited 0 without reporting a result, so nothing was checked"
    elif output:
        return output
    else:
        return "astro check execution failed."
    return f"{lead}\n\n{output}" if output else lead


@register_tool
@dataclass
class AstroCheckPlugin(BaseToolPlugin):
    """Astro check type checking plugin.

    This plugin integrates the Astro check command with Lintro for static
    type checking of Astro components.
    """

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition.

        Returns:
            ToolDefinition containing tool metadata.
        """
        return ToolDefinition(
            name="astro-check",
            description="Astro type checker for Astro component diagnostics",
            can_fix=False,
            tool_type=ToolType.LINTER | ToolType.TYPE_CHECKER,
            file_patterns=ASTRO_CHECK_FILE_PATTERNS,
            claims=[
                Claim(
                    patterns=ASTRO_CHECK_FILE_PATTERNS,
                    capabilities={Cap.CHECK},
                ),
            ],
            reads_tree=True,
            partitionable=False,
            native_configs=list(_ASTRO_CONFIG_NAMES),
            version_command=["astro", "--version"],
            min_version=get_min_version(ToolName.ASTRO_CHECK),
            default_options={
                "timeout": ASTRO_CHECK_DEFAULT_TIMEOUT,
                "root": None,
            },
            default_timeout=ASTRO_CHECK_DEFAULT_TIMEOUT,
            option_kinds={
                "timeout": RUN,
                "root": RUN.because("selects the Astro project lintro checks"),
            },
        )

    def set_options(
        self,
        root: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Set astro-check-specific options.

        Args:
            root: Root directory for the Astro project.
            **kwargs: Other tool options.
        """
        options: dict[str, object] = {"root": root}
        validate_option_types(options, ASTRO_CHECK_OPTION_TYPES)
        options = {k: v for k, v in options.items() if v is not None}
        super().set_options(**options, **kwargs)

    def _get_astro_command(self, cwd: Path | None = None) -> list[str]:
        """Get the command to run astro check.

        Delegates to the shared Node.js resolution chain (#1811), which keeps
        the project-local ``node_modules/.bin/astro`` binary first — that is
        what avoids the interactive "install @astrojs/check?" prompt that hangs
        without a TTY — and adds two things the previous hand-rolled chain
        lacked: the local search walks *up* from the execution directory rather
        than probing only that one directory (#1727), and the ``bunx``/``npx``
        fallback carries the pinned astro version instead of ``@latest``.

        Args:
            cwd: Project root used to locate the local astro binary.

        Returns:
            Command arguments for astro check.
        """
        # ``_get_executable_command`` returns a forward-slash path for a local
        # binary (``normalize_command_path``), which is what lintro spawns.
        return [
            *self._get_executable_command(tool_name="astro-check", cwd=cwd),
            "check",
        ]

    def _find_astro_config(self, cwd: Path) -> Path | None:
        """Find astro config file by walking up from *cwd*.

        The computed ``cwd`` is typically the common parent of all discovered
        ``.astro`` files (e.g. ``src/``), but ``astro.config.*`` usually
        lives at the project root.  Walking up ensures we find the config
        even when the tool starts in a subdirectory.

        Args:
            cwd: Starting directory for the upward search.

        Returns:
            Path to the first astro config found, or ``None``.
        """
        current = cwd.resolve()
        root = Path(current.anchor)
        while True:
            for config_name in _ASTRO_CONFIG_NAMES:
                config_path = current / config_name
                if config_path.exists():
                    return config_path
            if current == root:
                break
            current = current.parent
        return None

    def _build_command(
        self,
        options: dict[str, object] | None = None,
        cwd: Path | None = None,
    ) -> list[str]:
        """Build the astro check invocation command.

        Args:
            options: Options dict to use for flags. Defaults to self.options.
            cwd: Project root used to locate the local astro binary.

        Returns:
            A list of command arguments ready to be executed.
        """
        if options is None:
            options = self.options

        cmd: list[str] = self._get_astro_command(cwd)

        # Root directory option
        root = options.get("root")
        if root:
            cmd.extend(["--root", str(root)])

        return cmd

    # Canonical message for "no Astro files" early returns
    _NO_FILES_MESSAGE: str = "No Astro files to check."

    def doc_url(self, code: str) -> str | None:
        """Return Astro TypeScript documentation URL.

        Astro check emits TypeScript error codes. Links to the Astro
        TypeScript guide since per-error pages are not available.

        Args:
            code: TypeScript error code (e.g., "TS2322").

        Returns:
            URL to the Astro TypeScript guide, or None if code is empty.
        """
        if not code:
            return None
        return DocUrlTemplate.ASTRO_CHECK

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Check files with astro check.

        Astro check runs on the entire project and uses the project's
        astro.config and tsconfig.json for configuration.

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
            no_files_message=self._NO_FILES_MESSAGE,
        )

        if isinstance(ctx, ToolResult):
            # Normalize "no files" messages to the canonical form. Preparation
            # may generate "No .astro files found to check." from file
            # patterns; detect and normalize robustly.
            output_lower = (ctx.output or "").lower()
            if "no" in output_lower and "astro" in output_lower:
                return replace(ctx, output=self._NO_FILES_MESSAGE)
            return ctx

        logger.debug("[astro-check] Discovered {} Astro file(s)", len(ctx.files))

        # Honor the "root" option if provided, otherwise use ctx.cwd
        root_opt = merged_options.get("root")
        if root_opt and isinstance(root_opt, str):
            cwd_path = Path(root_opt)
            if not cwd_path.is_absolute():
                # Resolve relative to ctx.cwd
                base = Path(ctx.cwd)
                cwd_path = (base / cwd_path).resolve()
            # Sync merged_options with the resolved absolute path
            # so _build_command uses the same absolute root
            merged_options["root"] = str(cwd_path)
        else:
            cwd_path = Path(ctx.cwd)

        # Warn if no astro config found, but still proceed with defaults.
        # When the config lives in a parent directory (common when ctx.cwd
        # is e.g. src/), re-root to the config's directory so that
        # astro-check can resolve project paths correctly.
        astro_config = self._find_astro_config(cwd_path)
        if astro_config:
            config_dir = astro_config.parent.resolve()
            if config_dir != cwd_path.resolve():
                logger.debug(
                    "[astro-check] Re-rooting cwd from {} to {} (config found at {})",
                    cwd_path,
                    config_dir,
                    astro_config,
                )
                cwd_path = config_dir
        else:
            logger.warning(
                "[astro-check] No astro.config.* found — proceeding with defaults",
            )

        # Dependencies must be on disk before the project-local binary exists.
        skip_result = ensure_node_modules(
            plugin=self,
            cwd=cwd_path,
            auto_install=bool(merged_options.get("auto_install", False)),
            tool_label="astro-check",
        )
        if skip_result is not None:
            return skip_result

        # Build command (cwd lets us prefer the project-local astro binary)
        cmd = self._build_command(options=merged_options, cwd=cwd_path)

        # Force non-interactive execution. Astro otherwise prompts to install
        # @astrojs/check; without a TTY that prompt blocks until the timeout.
        # CI=1 makes Astro non-interactive and stdin=DEVNULL ensures any read
        # returns EOF immediately instead of hanging.
        run_env = get_subprocess_env()
        run_env["CI"] = "1"
        run_env["ASTRO_TELEMETRY_DISABLED"] = "1"

        logger.debug("[astro-check] Running with cwd={} and cmd={}", cwd_path, cmd)

        try:
            success, output = self._run_subprocess(
                cmd=cmd,
                timeout=ctx.timeout,
                cwd=str(cwd_path),
                env=run_env,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired:
            logger.warning(
                "[astro-check] Timed out after {}s (cwd={}, cmd={}, stdin closed)",
                ctx.timeout,
                cwd_path,
                cmd,
            )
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
                output=f"Astro not found: {e}\n\n"
                "Please ensure astro is installed:\n"
                "  - Run 'bun add astro' or 'npm install astro'\n"
                "  - Or install globally: 'bun add -g astro'",
                execution_failed=True,
            )
        except OSError as e:
            logger.error("[astro-check] Failed to run astro check: {}", e)
            return ToolResult.from_outcome(
                ToolOutcome(execution=Checked(success=False)),
                name=self.definition.name,
                output="astro check execution failed: " + str(e),
                execution_failed=True,
            )

        return self._result_from_run(success=success, output=output or "")

    def _result_from_run(self, *, success: bool, output: str) -> ToolResult:
        """Turn one finished ``astro check`` run into a result.

        The exit status decides whether the check ran: with ``CI`` set astro
        exits 1 instead of prompting, so a non-zero exit without findings is
        an execution failure. A zero exit counts as a verdict only when astro
        printed its ``Result (N files):`` summary, which every completed run
        prints; without it nothing was checked, and a pass would be false
        (#3630).

        Args:
            success: Whether astro exited 0.
            output: Combined stdout and stderr.

        Returns:
            The check verdict, or an execution failure that says why.
        """
        issues = parse_astro_check_output(output=output)
        normalized_output = strip_ansi_codes(output).strip()
        if issues:
            return ToolResult.from_outcome(
                ToolOutcome(
                    execution=Checked(success=False, inspected_files=True),
                    issues_count=len(issues),
                ),
                name=self.definition.name,
                output=None,
                issues=issues,
            )
        if success and _RESULT_SUMMARY.search(normalized_output):
            return ToolResult.from_outcome(
                ToolOutcome(execution=Checked(success=True, inspected_files=True)),
                name=self.definition.name,
                output=None,
            )
        return ToolResult.from_outcome(
            ToolOutcome(execution=Checked(success=False)),
            name=self.definition.name,
            output=_failure_output(success=success, output=normalized_output),
            execution_failed=True,
        )

    def fix(self, paths: list[str], options: dict[str, object]) -> NoReturn:
        """Astro check does not support auto-fixing.

        Args:
            paths: Paths or files passed for completeness.
            options: Runtime options (unused).

        Raises:
            NotImplementedError: Always, because astro check cannot fix issues.
        """
        raise NotImplementedError(
            "Astro check cannot automatically fix issues. Type errors require "
            "manual code changes.",
        )
