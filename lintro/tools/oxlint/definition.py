"""Oxlint tool definition.

Oxlint is a fast JavaScript/TypeScript linter with 661+ built-in rules.
It provides fast linting with minimal configuration.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from loguru import logger

from lintro._tool_versions import get_min_version
from lintro.enums.capability import Cap
from lintro.enums.doc_url_template import DocUrlTemplate
from lintro.enums.tool_name import ToolName
from lintro.enums.tool_type import ToolType
from lintro.models.core.claim import Claim
from lintro.models.core.tool_outcome import FixPartial, TimedOut, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.oxlint.oxlint_issue import OxlintIssue
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.protocol import RULE, RUN, ToolDefinition
from lintro.plugins.registry import register_tool
from lintro.tools.core.batch_runner import (
    BatchCheckPolicy,
    BatchCommands,
    BatchFixPolicy,
    BatchSuccess,
    record_handed,
    run_batch_check,
    run_batch_fix,
)
from lintro.tools.core.option_validators import (
    filter_none_options,
    normalize_str_or_list,
    validate_bool,
    validate_list,
    validate_positive_int,
    validate_str,
)
from lintro.tools.oxlint.parsing import OxlintOutputParser
from lintro.utils.option_paths import option_path_value

# Constants for Oxlint configuration
OXLINT_DEFAULT_TIMEOUT: int = 30
# Exit 1 covers diagnostics and configuration errors; parsed findings are required.
# https://github.com/oxc-project/oxc/blob/main/apps/oxlint/src/result.rs
OXLINT_FINDINGS_EXIT_CODES: tuple[int, ...] = (1,)
OXLINT_FILE_PATTERNS: list[str] = [
    "*.js",
    "*.mjs",
    "*.cjs",
    "*.jsx",
    "*.ts",
    "*.mts",
    "*.cts",
    "*.tsx",
    "*.vue",
    "*.svelte",
    "*.astro",
]


def _is_no_files_result(returncode: int, stdout: str, stderr: str) -> bool:
    """Recognize oxlint's ignored-all-files report without hiding failures.

    Args:
        returncode: Captured oxlint exit status.
        stdout: Captured standard output.
        stderr: Captured standard error.

    Returns:
        Whether exit 1 contains only the no-files sentence and an empty report.
    """
    if returncode != 1 or stderr.strip():
        return False
    message, separator, report = stdout.strip().partition("\n")
    if not separator or message != (
        "No files found to lint. Please check your paths and ignore patterns."
    ):
        return False
    try:
        data = json.loads(report)
    except (ValueError, TypeError):
        return False
    return (
        isinstance(data, dict)
        and type(data.get("number_of_files")) is int
        and data["number_of_files"] == 0
        and data.get("diagnostics") == []
    )


@register_tool
@dataclass
class OxlintPlugin(BaseToolPlugin):
    """Oxlint JavaScript/TypeScript linter plugin.

    This plugin integrates Oxlint with Lintro for linting JavaScript,
    TypeScript, and related framework files.
    """

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition.

        Returns:
            ToolDefinition containing tool metadata.
        """
        return ToolDefinition(
            name="oxlint",
            description=("Fast JavaScript/TypeScript linter with 661+ built-in rules"),
            can_fix=True,
            tool_type=ToolType.LINTER,
            file_patterns=OXLINT_FILE_PATTERNS,
            claims=[
                Claim(
                    patterns=OXLINT_FILE_PATTERNS,
                    capabilities={Cap.FIX, Cap.CHECK},
                ),
            ],
            reads_tree=True,
            partitionable=True,
            native_configs=[".oxlintrc.json"],
            version_command=["oxlint", "--version"],
            min_version=get_min_version(ToolName.OXLINT),
            default_options={
                "timeout": OXLINT_DEFAULT_TIMEOUT,
                "quiet": False,
            },
            default_timeout=OXLINT_DEFAULT_TIMEOUT,
            option_kinds={
                "timeout": RUN,
                "quiet": RUN.because("reporting errors only is a severity threshold"),
                "exclude_patterns": RUN.because(
                    "scopes the files lintro hands the tool",
                ),
                "include_venv": RUN.because(
                    "lintro sets include_venv on every tool from --include-venv after "
                    "per-tool options, so a tools.<name> value would be "
                    "overwritten",
                    cli_only=True,
                ),
                "verbose_fix_output": RUN,
                "config": RUN.because("selects the native config file the tool loads"),
                "tsconfig": RUN.because(
                    "selects the TypeScript project oxlint resolves",
                ),
                "type_aware": RUN.because(
                    "turns on the type-aware pass: a run mode, not a rule",
                ),
                "allow": RULE,
                "deny": RULE,
                "warn": RULE,
            },
        )

    def __post_init__(self) -> None:
        """Initialize the tool with default options."""
        super().__post_init__()
        self.options.setdefault("quiet", False)

    def set_options(
        self,
        exclude_patterns: list[str] | None = None,
        include_venv: bool = False,
        timeout: int | None = None,
        quiet: bool | None = None,
        verbose_fix_output: bool | None = None,
        config: str | None = None,
        tsconfig: str | None = None,
        type_aware: bool | None = None,
        allow: list[str] | str | None = None,
        deny: list[str] | str | None = None,
        warn: list[str] | str | None = None,
        **kwargs: Any,
    ) -> None:
        """Set Oxlint-specific options.

        Args:
            exclude_patterns: List of patterns to exclude.
            include_venv: Whether to include virtual environment directories.
            timeout: Timeout in seconds (default: 30).
            quiet: If True, suppress warnings and only report errors.
            verbose_fix_output: If True, include raw Oxlint output in fix().
            config: Path to Oxlint config file (--config).
            tsconfig: Path to tsconfig.json for TypeScript support (--tsconfig).
            type_aware: If True, enable type-aware linting (--type-aware).
                Requires ``oxlint-tsgolint`` and TypeScript >= 7.0.
            allow: Rules to allow/turn off (--allow). Can be string or list.
            deny: Rules to deny/report as errors (--deny). Can be string or list.
            warn: Rules to warn on (--warn). Can be string or list.
            **kwargs: Additional options (ignored for compatibility).
        """
        validate_list(exclude_patterns, "exclude_patterns")
        validate_positive_int(timeout, "timeout")
        validate_bool(quiet, "quiet")
        validate_bool(verbose_fix_output, "verbose_fix_output")
        validate_str(config, "config")
        validate_str(tsconfig, "tsconfig")
        validate_bool(type_aware, "type_aware")

        # Normalize rule lists (accept string or list)
        allow_list = normalize_str_or_list(allow, "allow")
        deny_list = normalize_str_or_list(deny, "deny")
        warn_list = normalize_str_or_list(warn, "warn")

        if exclude_patterns is not None:
            self.exclude_patterns = exclude_patterns.copy()
        self.include_venv = include_venv

        options = filter_none_options(
            timeout=timeout,
            quiet=quiet,
            verbose_fix_output=verbose_fix_output,
            config=config,
            tsconfig=tsconfig,
            type_aware=type_aware,
            allow=allow_list,
            deny=deny_list,
            warn=warn_list,
        )
        super().set_options(**options, **kwargs)

    def _create_timeout_result(
        self,
        timeout_val: float,
        initial_issues: list[OxlintIssue] | None = None,
        initial_count: int = 0,
        cwd: str | None = None,
    ) -> ToolResult:
        """Create a ToolResult for timeout scenarios.

        Args:
            timeout_val: The timeout value that was exceeded.
            initial_issues: Optional list of issues found before timeout.
            initial_count: Optional count of initial issues.
            cwd: Working directory for the tool result.

        Follows the shared timeout accounting model (see
        :mod:`lintro.tools.core.timeout_utils`): the timeout is reported via
        ``timed_out=True`` and ``success=False`` rather than as a synthetic
        ``TIMEOUT`` pseudo-issue, so it never inflates the issue counts. Only
        genuine issues detected before the timeout are reported.

        Returns:
            ToolResult: ToolResult instance representing timeout failure.
        """
        timeout_msg = (
            f"Oxlint execution timed out ({timeout_val}s limit exceeded).\n\n"
            "This may indicate:\n"
            "  - Large codebase taking too long to process\n"
            "  - Need to increase timeout via --tool-options oxlint:timeout=N"
        )
        if initial_issues is not None:
            pre_fix_count = len(initial_issues)
        else:
            pre_fix_count = initial_count
        return ToolResult.from_outcome(
            ToolOutcome(
                execution=TimedOut(timeout_msg),
                accounting=FixPartial(initial=pre_fix_count),
                issues_count=pre_fix_count,
            ),
            name=self.definition.name,
            issues=list(initial_issues or []),
            initial_issues=initial_issues if initial_issues is not None else (),
            cwd=cwd,
        )

    def _build_oxlint_args(self, options: dict[str, object]) -> list[str]:
        """Build CLI arguments from options.

        Args:
            options: Options dict to build args from (use merged_options).

        Returns:
            List of CLI arguments to pass to oxlint.
        """
        args: list[str] = []

        # Config file override
        config = options.get("config")
        if config:
            args.extend(["--config", option_path_value(str(config))])

        # TypeScript config
        tsconfig = options.get("tsconfig")
        if tsconfig:
            args.extend(["--tsconfig", option_path_value(str(tsconfig))])

        # Type-aware linting (requires oxlint-tsgolint + TypeScript >= 7.0)
        if options.get("type_aware"):
            args.append("--type-aware")

        # Rule severity options
        allow_rules = options.get("allow")
        if allow_rules and isinstance(allow_rules, list):
            for rule in allow_rules:
                args.extend(["--allow", rule])

        deny_rules = options.get("deny")
        if deny_rules and isinstance(deny_rules, list):
            for rule in deny_rules:
                args.extend(["--deny", rule])

        warn_rules = options.get("warn")
        if warn_rules and isinstance(warn_rules, list):
            for rule in warn_rules:
                args.extend(["--warn", rule])

        return args

    def doc_url(self, code: str) -> str | None:
        """Return oxlint documentation URL for the given rule.

        Args:
            code: Oxlint rule in "category/rule" format
                (e.g., "deepscan/bad-comparison-sequence").

        Returns:
            URL to the oxlint rule documentation.
        """
        if code and "/" in code:
            return DocUrlTemplate.OXLINT.format(code=code)
        return None

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Check files with Oxlint without making changes.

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
            no_files_message="No files to check.",
        )
        if isinstance(ctx, ToolResult):
            return ctx

        logger.debug(
            f"[OxlintPlugin] Discovered {len(ctx.files)} files matching patterns: "
            f"{self.definition.file_patterns}",
        )
        logger.debug(
            f"[OxlintPlugin] Exclude patterns applied: {self.exclude_patterns}",
        )
        if ctx.files:
            logger.debug(
                f"[OxlintPlugin] Files to check (first 10): {ctx.files[:10]}",
            )
        logger.debug(f"[OxlintPlugin] Working directory: {ctx.cwd}")

        # Build Oxlint command with JSON format
        cmd: list[str] = self._get_executable_command(
            tool_name="oxlint",
            cwd=ctx.cwd,
            ctx=ctx,
        ) + [
            "--format",
            "json",
        ]

        # Add quiet flag if enabled (suppress warnings, only report errors)
        if merged_options.get("quiet", False):
            cmd.append("--quiet")

        # Add Lintro config injection args if available
        config_args = self._build_config_args()
        if config_args:
            cmd.extend(config_args)
            logger.debug("[OxlintPlugin] Using Lintro config injection")

        # Add Oxlint-specific CLI arguments from options
        oxlint_args = self._build_oxlint_args(merged_options)
        if oxlint_args:
            cmd.extend(oxlint_args)

        cmd.extend(ctx.rel_files)
        logger.debug(f"[OxlintPlugin] Running: {' '.join(cmd)} (cwd={ctx.cwd})")

        parser = OxlintOutputParser()
        result = record_handed(
            self,
            run_batch_check(
                ctx,
                plugin=self,
                cmd=cmd,
                parse=parser.parse,
                policy=BatchCheckPolicy(
                    success=BatchSuccess.ISSUES_ONLY,
                    findings_exit_codes=OXLINT_FINDINGS_EXIT_CODES,
                    parse_stdout=True,
                    no_files=_is_no_files_result,
                    report_cwd=True,
                ),
                cwd=ctx.cwd,
                on_timeout=lambda: self._create_timeout_result(
                    timeout_val=ctx.timeout,
                    cwd=ctx.cwd,
                ),
            ),
            ctx.files,
        )
        return parser.finish(result)

    def fix(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Fix auto-fixable issues in files with Oxlint.

        Args:
            paths: List of file or directory paths to fix.
            options: Runtime options that override defaults.

        Returns:
            ToolResult: Result object with counts and messages.
        """
        # Merge runtime options
        merged_options = dict(self.options)
        merged_options.update(options)

        # Use shared preparation for version check, path validation, file discovery
        ctx = self.prepare(
            paths,
            merged_options,
            no_files_message="No files to fix.",
        )
        if isinstance(ctx, ToolResult):
            return ctx

        # Get Lintro config injection args if available
        config_args = self._build_config_args()

        # Add Oxlint-specific CLI arguments from options
        oxlint_args = self._build_oxlint_args(merged_options)

        # Build check command for counting issues
        check_cmd: list[str] = self._get_executable_command(
            tool_name="oxlint",
            cwd=ctx.cwd,
            ctx=ctx,
        ) + [
            "--format",
            "json",
        ]

        # Add quiet flag if enabled (suppress warnings, only report errors)
        if merged_options.get("quiet", False):
            check_cmd.append("--quiet")

        if config_args:
            check_cmd.extend(config_args)
        if oxlint_args:
            check_cmd.extend(oxlint_args)

        check_cmd.extend(ctx.rel_files)
        logger.debug(
            f"[OxlintPlugin] Checking: {' '.join(check_cmd)} (cwd={ctx.cwd})",
        )

        fix_cmd: list[str] = self._get_executable_command(
            tool_name="oxlint",
            cwd=ctx.cwd,
            ctx=ctx,
        ) + [
            "--fix",
            # Unfixable diagnostics still exit 1; keep them parseable so the
            # batch runner can distinguish findings from an execution failure.
            "--format",
            "json",
        ]
        if config_args:
            fix_cmd.extend(config_args)
        if oxlint_args:
            fix_cmd.extend(oxlint_args)
        fix_cmd.extend(ctx.rel_files)
        logger.debug(f"[OxlintPlugin] Fixing: {' '.join(fix_cmd)} (cwd={ctx.cwd})")

        parser = OxlintOutputParser()
        result = run_batch_fix(
            ctx,
            plugin=self,
            commands=BatchCommands(check=check_cmd, fix=fix_cmd),
            parse=parser.parse,
            policy=BatchFixPolicy(
                findings_exit_codes=OXLINT_FINDINGS_EXIT_CODES,
                parse_stdout=True,
                no_files=_is_no_files_result,
                verbose=bool(merged_options.get("verbose_fix_output", False)),
                verbose_output_label="Fix output (oxlint JSON)",
                report_cwd=True,
            ),
            cwd=ctx.cwd,
            on_timeout=lambda detected: self._create_timeout_result(
                timeout_val=ctx.timeout,
                initial_issues=list(detected),
                initial_count=len(detected),
                cwd=ctx.cwd,
            ),
        )
        return parser.finish(result)
