"""Tsc (TypeScript Compiler) tool definition.

Tsc is the TypeScript compiler which performs static type checking on
TypeScript files and, when a project's tsconfig enables ``checkJs``, on
JSDoc-typed JavaScript as well. It helps catch type-related bugs before
runtime by analyzing type annotations and inferences.

File Targeting Behavior:
    By default, lintro respects your file selection even when tsconfig.json exists.
    This is achieved by creating a temporary tsconfig that extends your project's
    config but overrides the `include` pattern to target only the specified files.

    To use native tsconfig.json file selection instead, set `use_project_files=True`.

JavaScript:
    JavaScript files (``*.js``, ``*.mjs``, ``*.cjs``, ``*.jsx``) are discovered
    so JSDoc-typed projects activate the plugin. Each JavaScript file is handed
    to tsc only when the tsconfig governing it (after ``extends``) sets
    ``checkJs: true``. The decision is made per tsconfig, so in a monorepo one
    package's ``checkJs`` never turns on JavaScript checking for a sibling.
    ``allowJs`` alone does not count, and a per-file ``// @ts-check`` pragma
    without ``checkJs`` in the tsconfig is not honoured. When no file is left
    to check, tsc is not run. A tsconfig whose ``extends`` target cannot be
    resolved yet keeps its JavaScript, so an npm-provided parent can be
    installed and decide.

Example:
    # Check only specific files (default behavior)
    lintro check src/utils.ts --tools tsc

    # Check all files defined in tsconfig.json
    lintro check . --tools tsc --tool-options "tsc:use_project_files=True"

Most of the orchestration (command construction, tsconfig discovery, single- and
multi-project execution, output shaping) lives in the shared
:class:`lintro.tools.ts_checker.base.TypeScriptCheckerPlugin` base.
This module supplies the tsc-specific deltas: the binary command, TypeScript and
JavaScript file extensions, per-tsconfig ``checkJs`` gating, tsc output parsing,
framework detection, and error-message copy.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from loguru import logger

from lintro._tool_versions import get_min_version
from lintro.enums.capability import Cap
from lintro.enums.tool_name import ToolName
from lintro.enums.tool_type import ToolType
from lintro.models.core.claim import Claim
from lintro.parsers.tsc.tsc_parser import (
    categorize_tsc_issues,
    extract_missing_modules,
    parse_tsc_output,
)
from lintro.plugins.protocol import RULE, RUN, ToolDefinition
from lintro.plugins.registry import register_tool
from lintro.tools.ts_checker.base import TypeScriptCheckerPlugin
from lintro.utils.tsconfig_info import TsconfigInfo

# Constants for Tsc configuration
TSC_DEFAULT_TIMEOUT: int = 60
# One table per language drives both discovery globs and suffix checks.
_TS_EXTENSIONS: tuple[str, ...] = (".ts", ".tsx", ".mts", ".cts")
_JS_EXTENSIONS: tuple[str, ...] = (".js", ".mjs", ".cjs", ".jsx")
TSC_FILE_PATTERNS: list[str] = [f"*{ext}" for ext in (*_TS_EXTENSIONS, *_JS_EXTENSIONS)]

# Framework config files that indicate tsc should defer to framework-specific checker
# Note: vite.config.ts is NOT included for Vue because it's used by many
# non-Vue projects (e.g., React, vanilla TS, Svelte without svelte.config)
FRAMEWORK_CONFIGS: dict[str, tuple[str, list[str]]] = {
    "Astro": (
        "astro-check",
        ["astro.config.mjs", "astro.config.ts", "astro.config.js"],
    ),
    "Vue": (
        "vue-tsc",
        ["vue.config.js", "vue.config.ts"],
    ),
    "Svelte": (
        "svelte-check",
        ["svelte.config.js", "svelte.config.ts"],
    ),
}


def _drop_javascript(files: list[str]) -> list[str]:
    """Return the files that are not JavaScript.

    Args:
        files: File paths.

    Returns:
        *files* without JavaScript extensions, in input order.
    """
    return [f for f in files if not f.lower().endswith(_JS_EXTENSIONS)]


@register_tool
@dataclass
class TscPlugin(TypeScriptCheckerPlugin):
    """TypeScript Compiler (tsc) type checking plugin.

    This plugin integrates the TypeScript compiler with Lintro for static
    type checking of TypeScript files, and of JSDoc-typed JavaScript governed
    by a tsconfig that enables ``checkJs``.
    """

    _tool_label: ClassVar[str] = "tsc"
    _file_kind: ClassVar[str] = "TypeScript/JavaScript"
    _no_files_message: ClassVar[str] = "No TypeScript or JavaScript files to check."
    _no_checkable_files_message: ClassVar[str] = (
        "No TypeScript files to check, and no JavaScript file is governed by "
        "a tsconfig that enables checkJs."
    )
    _temp_config_prefix: ClassVar[str] = ".lintro-tsc-"
    _fix_error_message: ClassVar[str] = (
        "Tsc cannot automatically fix issues. Type errors require manual code changes."
    )
    _tsconfig_candidates: ClassVar[tuple[str, ...]] = ("tsconfig.json",)

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition.

        Returns:
            ToolDefinition containing tool metadata.
        """
        return ToolDefinition(
            name="tsc",
            description=(
                "TypeScript compiler for static type checking "
                "(including JSDoc JavaScript when checkJs is enabled)"
            ),
            can_fix=False,
            tool_type=ToolType.LINTER | ToolType.TYPE_CHECKER,
            file_patterns=TSC_FILE_PATTERNS,
            claims=[
                Claim(
                    patterns=TSC_FILE_PATTERNS,
                    capabilities={Cap.CHECK},
                ),
            ],
            reads_tree=True,
            partitionable=False,
            native_configs=["tsconfig.json"],
            version_command=["tsc", "--version"],
            min_version=get_min_version(ToolName.TSC),
            default_options={
                "timeout": TSC_DEFAULT_TIMEOUT,
                "project": None,
                "strict": None,
                "skip_lib_check": True,
                "use_project_files": False,
            },
            default_timeout=TSC_DEFAULT_TIMEOUT,
            option_kinds={
                "timeout": RUN,
                "project": RUN.because(
                    "selects the tsconfig, which also decides what is compiled",
                ),
                "strict": RULE,
                "skip_lib_check": RULE,
                "use_project_files": RUN.because(
                    "scopes the files lintro hands the tool",
                ),
            },
        )

    def _checkable_files(
        self,
        files: list[str],
        tsconfig: TsconfigInfo | None,
    ) -> list[str]:
        """Drop JavaScript unless the governing tsconfig enables ``checkJs``.

        Called once per tsconfig partition, so the decision never leaks from
        one package to a sibling. ``allowJs`` alone does not keep JavaScript:
        tsc would load it but report no type errors. A tsconfig whose
        ``extends`` chain is not fully resolved keeps its JavaScript (fail
        closed), because the missing parent may enable ``checkJs`` once its
        npm package is installed, unless a config applied after every
        unresolved parent, such as the tsconfig itself, sets ``checkJs``.

        Args:
            files: Absolute paths of discovered files governed by *tsconfig*.
            tsconfig: Effective governing tsconfig, or ``None`` when no
                tsconfig governs these files.

        Returns:
            TypeScript files, plus JavaScript files when ``checkJs`` applies.
        """
        if tsconfig is None:
            return _drop_javascript(files)
        check_js = tsconfig.compiler_options.get("checkJs")
        unknown = tsconfig.unresolved_extends and not (
            "checkJs" in tsconfig.settled_options and isinstance(check_js, bool)
        )
        if check_js is True or unknown:
            return files
        return _drop_javascript(files)

    def _get_tsc_command(self, cwd: Path | None = None) -> list[str]:
        """Get the command to run tsc.

        Resolves the project-local ``typescript`` install first, then ``PATH``,
        then a version-pinned ``bunx``/``npx`` invocation (#1811).

        Args:
            cwd: Directory tsc will run in, when known.

        Returns:
            Command arguments for tsc.
        """
        return self._resolve_binary_command("tsc", cwd=cwd)

    def _command_prefix(self, cwd: Path | None = None) -> list[str]:
        """Return the tsc command prefix.

        Args:
            cwd: Directory tsc will run in, when known.

        Returns:
            Command argument list for tsc.
        """
        return self._get_tsc_command(cwd=cwd)

    def _detect_framework_project(self, cwd: Path) -> tuple[str, str] | None:
        """Detect if the project uses a framework with its own type checker.

        Frameworks like Astro, Vue, and Svelte have their own type checkers
        that handle framework-specific syntax (e.g., .astro, .vue, .svelte files).
        When these frameworks are detected, tsc should skip and defer to the
        framework-specific tool.

        Args:
            cwd: Working directory to search for framework config files.

        Returns:
            Tuple of (framework_name, recommended_tool) if detected, None otherwise.
        """
        for framework_name, (tool_name, config_files) in FRAMEWORK_CONFIGS.items():
            for config_file in config_files:
                if (cwd / config_file).exists():
                    logger.debug(
                        "[tsc] Detected {} project (found {})",
                        framework_name,
                        config_file,
                    )
                    return (framework_name, tool_name)
        return None

    def _compute_discovery_root(self, cwd_path: Path, paths: list[str]) -> Path:
        """Compute the tsconfig discovery root as the common ancestor of paths.

        Using the common ancestor of all input paths ensures tsconfigs in
        sibling packages are discovered when multiple paths are provided.

        Args:
            cwd_path: The prepared execution working directory.
            paths: The original input paths.

        Returns:
            Directory to scan for tsconfigs.
        """
        discovery_root = cwd_path
        if paths:
            resolved_dirs = []
            for p in paths:
                r = Path(p).resolve()
                resolved_dirs.append(str(r if r.is_dir() else r.parent))
            if resolved_dirs:
                common = Path(os.path.commonpath(resolved_dirs))
                if common.exists():
                    discovery_root = common
        return discovery_root

    def _parse_output(self, output: str) -> list[Any]:
        """Parse raw tsc output into structured issues.

        Args:
            output: Raw stdout/stderr text from tsc.

        Returns:
            List of parsed tsc issue objects.
        """
        return parse_tsc_output(output=output)

    def _categorize_issues(
        self,
        issues: list[Any],
    ) -> tuple[list[Any], list[Any]]:
        """Split tsc issues into (type errors, dependency errors).

        Args:
            issues: Parsed tsc issue objects.

        Returns:
            A ``(type_errors, dependency_errors)`` tuple.
        """
        return categorize_tsc_issues(issues)

    def _extract_missing_modules(self, dependency_errors: list[Any]) -> list[str]:
        """Extract missing module names from tsc dependency errors.

        Args:
            dependency_errors: Dependency-related tsc issue objects.

        Returns:
            List of missing module names.
        """
        return extract_missing_modules(dependency_errors)

    def _not_found_output(self, error: FileNotFoundError) -> str:
        """Build guidance shown when the tsc binary is not found.

        Args:
            error: The FileNotFoundError raised while launching tsc.

        Returns:
            User-facing guidance text.
        """
        return (
            f"TypeScript compiler not found: {error}\n\n"
            "Please ensure tsc is installed:\n"
            "  - Run 'npm install -g typescript' or 'bun add -g typescript'\n"
            "  - Or install locally: 'npm install typescript'"
        )

    def _config_error_output(self, normalized_output: str) -> str:
        """Build guidance shown for a likely dependency/config error.

        Args:
            normalized_output: ANSI-stripped tsc output.

        Returns:
            User-facing guidance text.
        """
        return (
            f"TypeScript configuration error:\n{normalized_output}\n\n"
            "This usually means dependencies aren't installed.\n"
            "Suggestions:\n"
            "  - Run 'bun install' or 'npm install' in your project\n"
            "  - Use '--auto-install' flag to auto-install dependencies\n"
            "  - If using Docker, ensure node_modules is available\n"
            "  - Use --tool-options 'tsc:skip_lib_check=true' to skip "
            "type checking of declaration files"
        )
