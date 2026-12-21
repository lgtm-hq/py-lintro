"""Check command implementation for lintro CLI.

This module provides the core logic for the 'check' command.

Functions:
    check_command: CLI command for checking files with various tools.
    check: Programmatic function for backward compatibility.
"""

import sys
from pathlib import Path

import click
import yaml

from lintro.api import core as api
from lintro.api.pipeline import run_lint_with_ai
from lintro.cli_utils.cache_dir_option import cache_dir_option
from lintro.cli_utils.diff_option import validate_diff_base_ref
from lintro.cli_utils.order_explain import emit_order_explanation
from lintro.cli_utils.strict_option import strict_missing_tools_option
from lintro.config.config_loader import get_config
from lintro.config.run_overrides import (
    exit_code_detail_override,
    strict_missing_tools_override,
)
from lintro.exceptions.errors import ConfigurationError, RunAbortedError
from lintro.utils.execution.exit_codes import usage_error_exit_code
from lintro.utils.git_diff import DIFF_DEFAULT_SENTINEL
from lintro.utils.native_cache import cache_root_override
from lintro.utils.tool_options import parse_tool_options

# Constants
DEFAULT_PATHS: list[str] = ["."]
DEFAULT_EXIT_CODE: int = 0
DEFAULT_ACTION: str = "check"


def _resolve_exit_code_detail(flag: bool | None) -> bool:
    """Resolve the exit-code contract for a run that stopped on an error.

    Args:
        flag: The ``--exit-code-detail`` / ``--no-exit-code-detail`` value, or
            None when neither was given.

    Returns:
        The flag when given, otherwise ``execution.exit_code_detail`` when the
        config loads, otherwise False.
    """
    if flag is not None:
        return flag
    try:
        return get_config().execution.exit_code_detail is True
    except (ConfigurationError, yaml.YAMLError):
        return False


@click.command("check")
@click.argument("paths", nargs=-1, type=click.Path(exists=True))
@click.option(
    "--baseline",
    type=click.Path(dir_okay=False),
    help=(
        "Apply a fingerprint baseline to certified complete findings. "
        "Unsupported or incomplete findings remain visible and failing. "
        "See 'lintro baseline --help' for supported tools."
    ),
)
@click.option(
    "--tools",
    type=str,
    help=(
        "Comma-separated list of tools to run. Omit to use the workspace "
        "config or, with no config, the language-detected toolset. Use "
        '"all" to run every available tool.'
    ),
)
@click.option(
    "--tool-options",
    type=str,
    help="Tool-specific options in the format tool:option=value,tool:option=value",
)
@click.option(
    "--exclude",
    type=str,
    help="Comma-separated list of patterns to exclude from processing",
)
@click.option(
    "--include-venv",
    is_flag=True,
    help="Include virtual environment directories in processing",
)
@click.option(
    "--output",
    type=click.Path(),
    help="Output file path for writing results",
)
@click.option(
    "--output-format",
    type=click.Choice(
        ["plain", "grid", "markdown", "html", "json", "csv", "github", "sarif"],
    ),
    default="grid",
    help="Output format for displaying results",
)
@click.option(
    "--group-by",
    type=click.Choice(["file", "code", "none", "auto", "category"]),
    default="file",
    help="How to group issues in the output",
)
@click.option(
    "--ignore-conflicts",
    is_flag=True,
    help="Ignore potential conflicts between tools",
)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    help="Show verbose output",
)
@click.option(
    "--no-log",
    is_flag=True,
    hidden=True,
    help="Disable logging to file (not yet implemented)",
)
@click.option(
    "--raw-output",
    is_flag=True,
    help="Show raw tool output instead of formatted output",
)
@click.option(
    "--incremental",
    is_flag=True,
    help="Only check files that have changed since the last run",
)
@click.option(
    "--no-cache",
    is_flag=True,
    help="Clear incremental and tool-snapshot caches before running",
)
@click.option(
    "--diff",
    "diff_base",
    is_flag=False,
    flag_value=DIFF_DEFAULT_SENTINEL,
    default=None,
    metavar="[BASE]",
    help=(
        "Only check files changed vs a git base ref. With no value, diffs "
        "against the repository default branch (origin/HEAD); pass a ref like "
        "'main' or 'origin/dev' to override. Falls back to a full scan outside "
        "a git repository."
    ),
)
@click.option(
    "--stream/--no-stream",
    default=False,
    hidden=True,
    help="Stream tool output in real-time (not yet implemented)",
)
@click.option(
    "--debug",
    is_flag=True,
    help="Enable debug output on console",
)
@click.option(
    "--auto-install",
    is_flag=True,
    help="Auto-install Node.js dependencies if node_modules is missing",
)
@strict_missing_tools_option
@cache_dir_option
@click.option(
    "--exit-code-detail/--no-exit-code-detail",
    "exit_code_detail",
    default=None,
    help=(
        "Exit 3 when at least one tool produced no usable verdict (execution "
        "failure, timeout, blocking incomplete findings, or an unavailable "
        "tool under --strict-missing-tools), 1 for findings only and 0 for a "
        "pass. 3 wins over 1. 2 is a usage error, including an invalid "
        "--tools value, lintro config or baseline file. Overrides "
        "execution.exit_code_detail for this run."
    ),
)
@click.option(
    "--yes",
    "-y",
    is_flag=True,
    help="Skip confirmation prompt and proceed immediately",
)
@click.option(
    "--fix",
    "ai_fix",
    is_flag=True,
    help="Generate AI fix suggestions (safe fixes auto-apply in CI)",
)
@click.option(
    "--transport",
    type=click.Choice(["api", "cli"], case_sensitive=False),
    default=None,
    help="Override ai.transport for this AI invocation.",
)
@click.option(
    "--no-art",
    is_flag=True,
    help="Suppress the decorative ASCII art printed after the run.",
)
@click.option(
    "--profile",
    is_flag=True,
    help="Show a per-tool performance profile (timing table + suggestions)",
)
@click.option(
    "--explain-order",
    "explain_order",
    is_flag=True,
    help=(
        "Print the execution order this run would use, with the claim behind "
        "each constraint, then exit without running any tool."
    ),
)
def check_command(
    paths: tuple[str, ...],
    tools: str | None,
    tool_options: str | None,
    exclude: str | None,
    include_venv: bool,
    output: str | None,
    output_format: str,
    group_by: str,
    ignore_conflicts: bool,
    verbose: bool,
    no_log: bool,
    raw_output: bool,
    incremental: bool,
    no_cache: bool,
    diff_base: str | None,
    stream: bool,
    debug: bool,
    auto_install: bool,
    strict_missing_tools: bool | None,
    cache_dir: Path | None,
    exit_code_detail: bool | None,
    yes: bool,
    ai_fix: bool,
    transport: str | None,
    no_art: bool,
    profile: bool,
    explain_order: bool,
    baseline: str | None,
) -> None:
    """Check files for issues using the specified tools.

    \u000c

    Args:
        paths: tuple: List of file/directory paths to check.
        tools: str | None: Comma-separated list of tool names to run.
        tool_options: str | None: Tool-specific configuration options.
        exclude: str | None: Comma-separated patterns of files/dirs to exclude.
        include_venv: bool: Whether to include virtual environment directories.
        output: str | None: Path to output file for results.
        output_format: str: Format for displaying results (table, json, etc).
        group_by: str: How to group issues in output (tool, file, etc).
        ignore_conflicts: bool: Whether to ignore tool configuration conflicts.
        verbose: bool: Whether to show verbose output during execution.
        no_log: bool: Whether to disable logging to file.
        raw_output: bool: Whether to show raw tool output instead of formatted output.
        incremental: bool: Whether to only check files changed since last run.
        no_cache: bool: Whether to clear the incremental cache before running.
        diff_base: str | None: Git base ref for ``--diff`` scanning. ``None``
            scans all files; the default sentinel resolves the repo default
            branch; any other value is used as the base ref.
        stream: bool: Whether to stream tool output in real-time.
        debug: bool: Whether to enable debug output on console.
        auto_install: bool: Whether to auto-install Node.js deps if missing.
        strict_missing_tools: bool | None: Override
            ``execution.strict_missing_tools`` for this run; None keeps config.
        cache_dir: Path | None: Validated root for the tools' own caches,
            from ``--cache-dir`` or ``LINTRO_CACHE_DIR``; None routes none.
        exit_code_detail: bool | None: Override ``execution.exit_code_detail``
            for this run; None keeps config.
        yes: bool: Skip confirmation prompt and proceed immediately.
        ai_fix: bool: Generate AI fix suggestions with interactive review.
        transport: str | None: Override AI transport (``api`` or ``cli``).
        no_art: bool: Suppress the decorative ASCII art printed after the run.
        profile: bool: Whether to emit a per-tool performance profile.
        explain_order: bool: Print the derived execution order
            and exit without running tools.
        baseline: str | None: Override the configured fingerprint baseline.

    Raises:
        SystemExit: Process exit with the aggregated exit code from tools,
            or, when the lintro config or a named baseline cannot be loaded,
            1 (2 under the detailed contract).
        yaml.YAMLError: A lintro config that is not valid YAML, when the
            detailed contract is off.
    """
    validate_diff_base_ref(diff_base=diff_base)

    # Add default paths if none provided
    path_list: list[str] = list(paths) if paths else list(DEFAULT_PATHS)

    # Handle cache clearing. This runs before the --explain-order early exit so
    # `--no-cache --explain-order` still clears the incremental caches.
    if no_cache:
        from lintro.utils.file_cache import clear_all_caches

        clear_all_caches()

    # Build tool-specific options string
    tool_option_parts: list[str] = []
    if tool_options:
        tool_option_parts.append(tool_options)

    combined_tool_options: str | None = (
        ",".join(tool_option_parts) if tool_option_parts else None
    )

    # Run the AI-aware pipeline: execute, AI-enhance, render.
    try:
        with (
            strict_missing_tools_override(strict_missing_tools),
            exit_code_detail_override(exit_code_detail),
            cache_root_override(cache_dir),
        ):
            if explain_order:
                emit_order_explanation(
                    tools=tools,
                    ignore_conflicts=ignore_conflicts,
                    action=DEFAULT_ACTION,
                    paths=path_list,
                    exclude=exclude,
                    include_venv=include_venv,
                    diff_base=diff_base,
                    tool_option_dict=parse_tool_options(tool_options),
                    error_exit_code=usage_error_exit_code(
                        detail=_resolve_exit_code_detail(exit_code_detail),
                    ),
                )
            exit_code: int = run_lint_with_ai(
                action=DEFAULT_ACTION,
                paths=path_list,
                tools=tools,
                tool_options=combined_tool_options,
                exclude=exclude,
                include_venv=include_venv,
                group_by=group_by,
                output_format=output_format,
                verbose=verbose,
                raw_output=raw_output,
                output_file=output,
                incremental=incremental,
                diff_base=diff_base,
                debug=debug,
                stream=stream,
                no_log=no_log,
                auto_install=auto_install,
                yes=yes,
                ai_fix=ai_fix,
                ignore_conflicts=ignore_conflicts,
                transport=transport,
                no_art=no_art,
                profile=profile,
                baseline=baseline,
            )
    except ConfigurationError as exc:
        # The lintro config, or a baseline file the user named, could not be
        # loaded: a bad invocation, so 2 under the detailed contract.
        click.echo(str(exc), err=True)
        raise SystemExit(
            usage_error_exit_code(detail=_resolve_exit_code_detail(exit_code_detail)),
        ) from exc
    except yaml.YAMLError as exc:
        # A lintro config that is not valid YAML is the same bad invocation.
        # Without the detailed contract the error escapes as it always has.
        if not _resolve_exit_code_detail(exit_code_detail):
            raise
        click.echo(
            f"Error: the lintro configuration is not valid YAML: {exc}",
            err=True,
        )
        raise SystemExit(usage_error_exit_code(detail=True)) from exc
    except RunAbortedError as exc:
        click.echo(f"Error: {exc}", err=True)
        raise SystemExit(exc.exit_code) from exc

    # Exit with code only; CLI uses this as process exit code and avoids any
    # additional trailing output after the logger's ASCII art.
    raise SystemExit(exit_code)


def check(
    paths: tuple[str, ...],
    tools: str | None,
    tool_options: str | None,
    exclude: str | None,
    include_venv: bool,
    output: str | None,
    output_format: str,
    group_by: str,
    ignore_conflicts: bool,
    verbose: bool,
    no_log: bool,
    auto_install: bool = False,
    yes: bool = False,
    ai_fix: bool = False,
) -> None:
    """Programmatic check function for backward compatibility.

    Args:
        paths: tuple: List of file/directory paths to check.
        tools: str | None: Comma-separated list of tool names to run.
        tool_options: str | None: Tool-specific configuration options.
        exclude: str | None: Comma-separated patterns of files/dirs to exclude.
        include_venv: bool: Whether to include virtual environment directories.
        output: str | None: Path to output file for results.
        output_format: str: Format for displaying results (table, json, etc).
        group_by: str: How to group issues in output (tool, file, etc).
        ignore_conflicts: bool: Whether to ignore tool configuration conflicts.
        verbose: bool: Whether to show verbose output during execution.
        no_log: bool: Whether to disable logging to file.
        auto_install: bool: Whether to auto-install Node.js deps if missing.
        yes: bool: Skip confirmation prompt and proceed immediately.
        ai_fix: bool: Generate AI fix suggestions with interactive review.

    Returns:
        None: This function does not return a value.
    """
    result = api.check(
        paths=paths,
        tools=tools,
        tool_options=tool_options,
        exclude=exclude,
        include_venv=include_venv,
        output=output,
        output_format=output_format,
        group_by=group_by,
        ignore_conflicts=ignore_conflicts,
        verbose=verbose,
        no_log=no_log,
        auto_install=auto_install,
        yes=yes,
        ai_fix=ai_fix,
    )

    if result.exit_code != DEFAULT_EXIT_CODE:
        sys.exit(result.exit_code)
    return None
