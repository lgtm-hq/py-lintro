"""Shellcheck tool definition.

ShellCheck is a static analysis tool for shell scripts. It identifies bugs,
syntax issues, and suggests improvements for bash/sh/dash/ksh scripts.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from typing import Any

from lintro._tool_versions import get_min_version
from lintro.enums.capability import Cap
from lintro.enums.doc_url_template import DocUrlTemplate
from lintro.enums.tool_name import ToolName
from lintro.enums.tool_type import ToolType
from lintro.models.core.claim import Claim
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.shellcheck.shellcheck_issue import ShellcheckIssue
from lintro.parsers.shellcheck.shellcheck_parser import (
    parse_shellcheck_output_with_stats,
)
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.protocol import RULE, RUN, ToolDefinition
from lintro.plugins.registry import register_tool
from lintro.tools.core.check_runner import run_per_file_check
from lintro.tools.core.option_validators import (
    filter_none_options,
    normalize_str_or_list,
    validate_bool,
    validate_list,
    validate_str,
)

# Constants for Shellcheck configuration
SHELLCHECK_DEFAULT_TIMEOUT: int = 30
SHELLCHECK_FILE_PATTERNS: list[str] = ["*.sh", "*.bash", "*.ksh"]
SHELLCHECK_DEFAULT_FORMAT: str = "json1"
SHELLCHECK_DEFAULT_SEVERITY: str = "style"
SHELLCHECK_DIAGNOSTIC_LIMIT: int = 200

# Valid severity levels for shellcheck
SHELLCHECK_SEVERITY_LEVELS: tuple[str, ...] = ("error", "warning", "info", "style")

# Valid shell dialects for shellcheck (official: bash, sh, dash, ksh)
SHELLCHECK_SHELL_DIALECTS: tuple[str, ...] = ("bash", "sh", "dash", "ksh")


def normalize_shellcheck_severity(value: str) -> str:
    """Normalize shellcheck severity level.

    Args:
        value: Severity level string to normalize.

    Returns:
        Normalized severity level string (lowercase).

    Raises:
        ValueError: If the severity level is not valid.
    """
    normalized = value.lower()
    if normalized not in SHELLCHECK_SEVERITY_LEVELS:
        valid = ", ".join(SHELLCHECK_SEVERITY_LEVELS)
        raise ValueError(f"Invalid severity level: {value!r}. Valid levels: {valid}")
    return normalized


def normalize_shellcheck_shell(value: str) -> str:
    """Normalize shellcheck shell dialect.

    Args:
        value: Shell dialect string to normalize.

    Returns:
        Normalized shell dialect string (lowercase).

    Raises:
        ValueError: If the shell dialect is not valid.
    """
    normalized = value.lower()
    if normalized not in SHELLCHECK_SHELL_DIALECTS:
        valid = ", ".join(SHELLCHECK_SHELL_DIALECTS)
        raise ValueError(f"Invalid shell dialect: {value!r}. Valid dialects: {valid}")
    return normalized


@register_tool
@dataclass
class ShellcheckPlugin(BaseToolPlugin):
    """ShellCheck shell script linter plugin.

    This plugin integrates ShellCheck with Lintro for checking shell scripts
    against best practices and identifying potential bugs.
    """

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition.

        Returns:
            ToolDefinition containing tool metadata.
        """
        return ToolDefinition(
            name="shellcheck",
            description=(
                "Static analysis tool for shell scripts that identifies bugs and "
                "suggests improvements"
            ),
            can_fix=False,
            tool_type=ToolType.LINTER,
            file_patterns=SHELLCHECK_FILE_PATTERNS,
            claims=[
                Claim(
                    patterns=SHELLCHECK_FILE_PATTERNS,
                    capabilities={Cap.CHECK},
                ),
            ],
            reads_tree=True,
            partitionable=True,
            native_configs=[".shellcheckrc"],
            version_command=["shellcheck", "--version"],
            min_version=get_min_version(ToolName.SHELLCHECK),
            default_options={
                "timeout": SHELLCHECK_DEFAULT_TIMEOUT,
                "severity": SHELLCHECK_DEFAULT_SEVERITY,
                "exclude": None,
                "shell": None,
                "external_sources": False,
                "source_paths": None,
            },
            default_timeout=SHELLCHECK_DEFAULT_TIMEOUT,
            option_kinds={
                "timeout": RUN,
                "severity": RUN.because(
                    "a severity threshold that gates the run is lintro's policy",
                ),
                "exclude": RULE,
                "shell": RULE,
                "external_sources": RULE,
                "source_paths": RULE,
            },
        )

    def set_options(
        self,
        severity: str | None = None,
        exclude: list[str] | None = None,
        shell: str | None = None,
        external_sources: bool | None = None,
        source_paths: list[str] | str | None = None,
        **kwargs: Any,
    ) -> None:
        """Set Shellcheck-specific options.

        Args:
            severity: Minimum severity to report (error, warning, info, style).
            exclude: List of codes to exclude (e.g., ["SC2086", "SC2046"]).
            shell: Force shell dialect (bash, sh, dash, ksh).
            external_sources: Follow ``source``d files that are external to the
                script being checked (maps to ShellCheck's ``-x`` /
                ``--external-sources``). Defaults to ``False`` to preserve the
                conservative, opt-in behavior. Enable this so scripts that
                source repo-local helpers stop emitting ``SC1091``.
            source_paths: Directory or list of directories ShellCheck searches
                when resolving ``source``d files (maps to ``--source-path=...``,
                one flag per entry; a bare string is treated as a single path).
                Supports ShellCheck's literal ``SCRIPTDIR`` token, which
                resolves relative to each script's own directory and covers the
                runtime-safe ``SCRIPT_DIR="$(cd ... && pwd)"`` sourcing pattern.
                Setting this implies ``external_sources`` (ShellCheck ignores
                source paths unless ``-x`` is active), so ``--external-sources``
                is emitted automatically even when ``external_sources`` is left
                at its default.
            **kwargs: Other tool options.
        """
        # Type-check first: normalising calls ``str.lower`` and would turn a
        # non-string value into an AttributeError instead of a ValueError.
        validate_list(exclude, "exclude")
        validate_str(severity, "severity")
        validate_str(shell, "shell")
        validate_bool(external_sources, "external_sources")

        if severity is not None:
            severity = normalize_shellcheck_severity(severity)

        if shell is not None:
            shell = normalize_shellcheck_shell(shell)
        source_paths = normalize_str_or_list(source_paths, "source_paths")

        options = filter_none_options(
            severity=severity,
            exclude=exclude,
            shell=shell,  # nosec B604 - shell is dialect, not subprocess shell=True
            external_sources=external_sources,
            source_paths=source_paths,
        )
        super().set_options(**options, **kwargs)

    def doc_url(self, code: str) -> str | None:
        """Return ShellCheck wiki URL for the given code.

        Args:
            code: ShellCheck code (e.g., "SC2086").

        Returns:
            URL to the ShellCheck wiki page.
        """
        if code:
            return DocUrlTemplate.SHELLCHECK.format(code=code.upper())
        return None

    def _build_command(self) -> list[str]:
        """Build the shellcheck command.

        Returns:
            List of command arguments.
        """
        cmd: list[str] = ["shellcheck"]

        # Always use json1 format for reliable parsing
        cmd.extend(["--format", SHELLCHECK_DEFAULT_FORMAT])

        # Add severity option
        severity = str(self.options.get("severity") or SHELLCHECK_DEFAULT_SEVERITY)
        cmd.extend(["--severity", severity])

        # Add exclude codes
        exclude_opt = self.options.get("exclude")
        if exclude_opt is not None and isinstance(exclude_opt, list):
            for code in exclude_opt:
                cmd.extend(["--exclude", str(code)])

        # Add shell dialect
        shell_opt = self.options.get("shell")
        if shell_opt is not None:
            cmd.extend(["--shell", str(shell_opt)])

        # Search paths for resolving sourced files. Supports ShellCheck's
        # literal ``SCRIPTDIR`` token (resolves relative to each script).
        source_paths_opt = self.options.get("source_paths")
        source_paths: list[Any] = (
            source_paths_opt if isinstance(source_paths_opt, list) else []
        )

        # Follow external sourced files (repo-local includes). Setting
        # ``source_paths`` implies source-following: ShellCheck ignores
        # ``--source-path`` unless ``-x`` is active, so configuring paths is an
        # unambiguous signal of intent. Emit ``--external-sources`` when either
        # the flag is set explicitly or source paths are configured, so the
        # command is never silently half-configured.
        if self.options.get("external_sources") or source_paths:
            cmd.append("--external-sources")

        for path in source_paths:
            cmd.append(f"--source-path={path}")

        return cmd

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Check files with Shellcheck.

        Args:
            paths: List of file or directory paths to check.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with check results.
        """
        ctx = self.prepare(paths=paths, options=options)
        if isinstance(ctx, ToolResult):
            return ctx

        parse_failures_count = 0

        def parse(output: str) -> list[ShellcheckIssue]:
            """Count malformed reports for the shared per-file error handler.

            Args:
                output: The current file's ShellCheck report.

            Returns:
                Parsed findings from a valid report.

            Raises:
                ValueError: If the report could not be parsed.
            """
            nonlocal parse_failures_count
            issues, failures = parse_shellcheck_output_with_stats(output)
            parse_failures_count += failures
            if failures:
                # The stats API keeps its two-item return shape. Classify only
                # rejected reports here so execution diagnostics are not lost.
                try:
                    json.loads(output)
                except json.JSONDecodeError as exc:
                    reason = f"invalid JSON ({exc.msg})"
                else:
                    reason = "expected a list report or an object with a comments list"
                context = output.strip()
                if len(context) > SHELLCHECK_DIAGNOSTIC_LIMIT:
                    half = SHELLCHECK_DIAGNOSTIC_LIMIT // 2
                    context = f"{context[:half]}...{context[-half:]}"
                raise ValueError(
                    f"Malformed ShellCheck report: {reason}; output: {context}",
                )
            return issues

        result = run_per_file_check(
            ctx,
            plugin=self,
            command=lambda f: [*self._build_command(), str(f)],
            parse=parse,
        )
        if parse_failures_count:
            return replace(result, parse_failures_count=parse_failures_count)
        return result

    def fix(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Shellcheck cannot fix issues, only report them.

        Args:
            paths: List of file or directory paths to fix.
            options: Tool-specific options.

        Returns:
            ToolResult: Never returns, always raises NotImplementedError.

        Raises:
            NotImplementedError: Shellcheck does not support fixing issues.
        """
        raise NotImplementedError(
            "Shellcheck cannot automatically fix issues. Run 'lintro check' to see "
            "issues.",
        )
