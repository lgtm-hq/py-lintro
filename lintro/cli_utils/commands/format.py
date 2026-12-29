"""Format command implementation using simplified Loguru-based approach."""

from pathlib import Path

import click

from lintro.api import core as api
from lintro.api.pipeline import run_lint_with_ai
from lintro.cli_utils.cache_dir_option import cache_dir_option
from lintro.cli_utils.diff_option import validate_diff_base_ref
from lintro.cli_utils.exit_detail import handle_run_errors, usage_code
from lintro.cli_utils.order_explain import emit_order_explanation
from lintro.cli_utils.strict_option import (
    fail_if_no_tool_could_run_option,
    strict_missing_tools_option,
)
from lintro.config.run_overrides import (
    fail_if_no_tool_could_run_override,
    strict_missing_tools_override,
)
from lintro.utils.git_diff import DIFF_DEFAULT_SENTINEL
from lintro.utils.native_cache import cache_root_override
from lintro.utils.tool_options import parse_tool_options

# Constants
DEFAULT_PATHS: list[str] = ["."]
DEFAULT_EXIT_CODE: int = 0
DEFAULT_ACTION: str = "fmt"


@click.command()
@click.pass_context
@click.argument("paths", nargs=-1, type=click.Path(exists=True))
@click.option(
    "--baseline",
    type=click.Path(dir_okay=False),
    help=(
        "Apply a fingerprint baseline to certified complete, verified findings. "
        "Unsupported or incomplete findings remain visible and failing. "
        "See 'lintro baseline --help' for supported check tools; format runs "
        "also require a certified mutation result."
    ),
)
@click.option(
    "--tools",
    default=None,
    help=(
        "Comma-separated list of tools to run (e.g., ruff,black). Omit to "
        "use the workspace config or, with no config, the language-detected "
        "toolset. Use 'all' to run every available tool."
    ),
)
@click.option(
    "--tool-options",
    default=None,
    help="Tool-specific options in format tool:option=value,tool2:option=value.",
)
@click.option(
    "--exclude",
    default=None,
    help="Comma-separated patterns to exclude from formatting.",
)
@click.option(
    "--ignore-conflicts",
    is_flag=True,
    default=False,
    help="Allow all selected tools through conflict resolution.",
)
@click.option(
    "--include-venv",
    is_flag=True,
    default=False,
    help="Include virtual environment directories in formatting.",
)
@click.option(
    "--group-by",
    default="auto",
    type=click.Choice(["file", "code", "none", "auto", "category"]),
    help="How to group issues in output.",
)
@click.option(
    "--output",
    type=click.Path(),
    help="Output file path for writing results.",
)
@click.option(
    "--output-format",
    default="grid",
    type=click.Choice(["plain", "grid", "markdown", "html", "json", "csv", "github"]),
    help="Output format for displaying results.",
)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    default=False,
    help="Enable verbose output with debug information.",
)
@click.option(
    "--no-log",
    is_flag=True,
    default=False,
    help="Disable logging to file.",
)
@click.option(
    "--raw-output",
    is_flag=True,
    default=False,
    help="Show raw tool output instead of formatted output.",
)
@click.option(
    "--diff",
    "diff_base",
    is_flag=False,
    flag_value=DIFF_DEFAULT_SENTINEL,
    default=None,
    metavar="[BASE]",
    help=(
        "Only format files changed vs a git base ref. With no value, diffs "
        "against the repository default branch (origin/HEAD); pass a ref like "
        "'main' or 'origin/dev' to override. Falls back to a full scan outside "
        "a git repository."
    ),
)
@click.option(
    "--stream/--no-stream",
    default=False,
    help="Stream tool output in real-time (useful for long operations)",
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
@fail_if_no_tool_could_run_option
@cache_dir_option
@click.option(
    "--exit-code-detail",
    is_flag=True,
    help=(
        "Exit 0 when clean or fully fixed, 1 for pending changes in --dry-run "
        "or issues remaining after formatting, 2 for usage or configuration "
        "errors, and 3 when a tool produced no usable verdict."
    ),
)
@click.option(
    "--yes",
    "-y",
    is_flag=True,
    help="Skip confirmation prompt and proceed immediately",
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help=(
        "Preview what would be fixed without modifying any of the files being "
        "formatted. Lists the issues each tool would fix and a summary count. "
        "Exits 0 when nothing would be fixed and 1 when fixes are available "
        "(useful for CI checks). The tools still run their checks, so they "
        "write their own caches: with --cache-dir or LINTRO_CACHE_DIR, Ruff "
        "can fill its directory under that root."
    ),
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
def format_command(
    ctx: click.Context,
    paths: tuple[str, ...],
    tools: str | None,
    tool_options: str | None,
    exclude: str | None,
    include_venv: bool,
    output: str | None,
    group_by: str,
    output_format: str,
    verbose: bool,
    no_log: bool,
    raw_output: bool,
    diff_base: str | None,
    stream: bool,
    debug: bool,
    auto_install: bool,
    strict_missing_tools: bool | None,
    fail_if_no_tool_could_run: bool | None,
    cache_dir: Path | None,
    exit_code_detail: bool,
    yes: bool,
    dry_run: bool,
    no_art: bool,
    profile: bool,
    explain_order: bool,
    baseline: str | None,
    ignore_conflicts: bool = False,
) -> None:
    """Format code using configured formatting tools.

    Runs code formatting tools on the specified paths to automatically fix style issues.
    Uses simplified Loguru-based logging for clean output and proper file logging.

    \u000c

    Args:
        ctx: click.Context: Click context object for command execution.
        paths: tuple[str, ...]:
            Paths to format (defaults to current directory if none provided).
        tools: str | None: Specific tools to run, or 'all' for all available tools.
        tool_options: str | None: Tool-specific configuration options.
        exclude: str | None: Patterns to exclude from formatting.
        include_venv: bool: Whether to include virtual environment directories.
        output: str | None: Path to output file for results.
        group_by: str: How to group issues in the output display.
        output_format: str: Format for displaying results.
        verbose: bool: Enable detailed debug output.
        no_log: bool: Whether to disable logging to file.
        raw_output: bool: Show raw tool output instead of formatted output.
        diff_base: str | None: Git base ref for ``--diff`` scanning. ``None``
            formats all files; the default sentinel resolves the repo default
            branch; any other value is used as the base ref.
        stream: bool: Whether to stream tool output in real-time.
        debug: bool: Whether to enable debug output on console.
        auto_install: bool: Whether to auto-install Node.js deps if missing.
        strict_missing_tools: bool | None: Override
            ``execution.strict_missing_tools`` for this run; None keeps config.
        fail_if_no_tool_could_run: bool | None: Override
            ``execution.fail_if_no_tool_could_run`` for this run.
        cache_dir: Path | None: Validated root for the tools' own caches,
            from ``--cache-dir`` or ``LINTRO_CACHE_DIR``; None routes none.
        exit_code_detail: Distinguish invalid input and missing verdicts.
        yes: bool: Skip confirmation prompt and proceed immediately.
        dry_run: bool: Preview would-be fixes without modifying the files being
            formatted. The tools' own caches may still be written.
        no_art: bool: Suppress the decorative ASCII art printed after the run.
        profile: bool: Whether to emit a per-tool performance profile.
        explain_order: bool: Print the derived execution order
            and exit without running tools.
        baseline: str | None: Override the configured fingerprint baseline.
        ignore_conflicts: bool: Bypass tool conflict filtering.
    """
    validate_diff_base_ref(diff_base=diff_base)

    # Default to current directory if no paths provided
    normalized_paths: list[str] = list(paths) if paths else list(DEFAULT_PATHS)

    with handle_run_errors(exit_code_detail):
        if explain_order:
            emit_order_explanation(
                tools=tools,
                ignore_conflicts=ignore_conflicts,
                action=DEFAULT_ACTION,
                paths=normalized_paths,
                dry_run=dry_run,
                exclude=exclude,
                include_venv=include_venv,
                diff_base=diff_base,
                error_exit_code=usage_code(exit_code_detail),
                tool_option_dict=parse_tool_options(tool_options),
            )

        # Run the AI-aware pipeline: execute, AI-enhance, render.
        with (
            strict_missing_tools_override(strict_missing_tools),
            fail_if_no_tool_could_run_override(fail_if_no_tool_could_run),
            cache_root_override(cache_dir),
        ):
            exit_code: int = run_lint_with_ai(
                action=DEFAULT_ACTION,
                paths=normalized_paths,
                tools=tools,
                ignore_conflicts=ignore_conflicts,
                tool_options=tool_options,
                exclude=exclude,
                include_venv=include_venv,
                group_by=group_by,
                output_format=output_format,
                verbose=verbose,
                raw_output=raw_output,
                output_file=output,
                diff_base=diff_base,
                debug=debug,
                stream=stream,
                no_log=no_log,
                auto_install=auto_install,
                yes=yes,
                dry_run=dry_run,
                format_exit_code_detail=exit_code_detail,
                no_art=no_art,
                profile=profile,
                baseline=baseline,
            )

    ctx.exit(exit_code)


def format_code(
    paths: list[str] | None = None,
    tools: str | None = None,
    tool_options: str | None = None,
    exclude: str | None = None,
    include_venv: bool = False,
    group_by: str = "auto",
    output_format: str = "grid",
    verbose: bool = False,
    auto_install: bool = False,
    yes: bool = False,
) -> None:
    """Programmatic format function.

    Args:
        paths: list[str] | None: List of file/directory paths to format.
        tools: str | None: Comma-separated list of tool names to run.
        tool_options: str | None: Tool-specific configuration options.
        exclude: str | None: Comma-separated patterns of files/dirs to exclude.
        include_venv: bool: Whether to include virtual environment directories.
        group_by: str: How to group issues in output (tool, file, etc).
        output_format: str: Format for displaying results (table, json, etc).
        verbose: bool: Whether to show verbose output during execution.
        auto_install: bool: Whether to auto-install Node.js deps if missing.
        yes: bool: Skip confirmation prompt and proceed immediately.

    Returns:
        None: This function does not return a value.

    Raises:
        RuntimeError: If format fails for any reason.
    """
    result = api.format(
        paths=paths,
        tools=tools,
        tool_options=tool_options,
        exclude=exclude,
        include_venv=include_venv,
        group_by=group_by,
        output_format=output_format,
        verbose=verbose,
        auto_install=auto_install,
        yes=yes,
    )
    if result.exit_code != DEFAULT_EXIT_CODE:
        raise RuntimeError(f"Format failed with exit code {result.exit_code}")
    return None


# Legacy alias for backward compatibility
format_code_legacy = format_code

# Export the Click command as the main interface
__all__ = ["format_command", "format_code", "format_code_legacy"]
