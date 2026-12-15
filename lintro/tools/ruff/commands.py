"""Ruff command building utilities.

Functions for building ruff check and format command line arguments.
"""

import os
from typing import TYPE_CHECKING, Any

from lintro.enums.env_bool import EnvBool
from lintro.models.core.check_plan import PlannedCommand
from lintro.tools.core.line_length_resolution import unenforced_option_args

if TYPE_CHECKING:
    from lintro.tools.ruff.definition import RuffPlugin


def _get_list_option(options: dict[str, Any], key: str) -> list[str]:
    """Get a list option from options dict, returning empty list if not set.

    Args:
        options: Dictionary of options to retrieve from.
        key: Key to look up in the options dictionary.

    Returns:
        List of string values, or empty list if key not found.
    """
    value = options.get(key)
    if value is None:
        return []
    # Handle single string value
    if isinstance(value, str):
        return [value]
    # Handle list, tuple, set, or other iterables
    try:
        return [str(item) for item in value]
    except TypeError:
        # Non-iterable scalar value
        return [str(value)]


def _get_set_option(options: dict[str, Any], key: str) -> set[str]:
    """Get a set option from options dict, returning empty set if not set.

    Args:
        options: dict[str, Any]: Dictionary of options to retrieve from.
        key: str: Key to look up in the options dictionary.

    Returns:
        set[str]: Set of string values, or empty set if key not found.
    """
    return set(_get_list_option(options, key))


# Constants from tool_ruff.py
RUFF_OUTPUT_FORMAT: str = "json"


def build_ruff_check_command(
    tool: "RuffPlugin",
    files: list[str],
    fix: bool = False,
) -> list[str]:
    """Build the ruff check command.

    Args:
        tool: RuffTool instance
        files: list[str]: List of files to check.
        fix: bool: Whether to apply fixes.

    Returns:
        list[str]: List of command arguments.
    """
    cmd: list[str] = tool._get_executable_command(tool_name="ruff") + ["check"]

    # Add Lintro config injection args (--line-length, --target-version)
    # from enforce tier. This takes precedence over native config and options
    config_args = tool._build_config_args()
    if config_args:
        cmd.extend(config_args)
    # Add --isolated if in test mode (fallback when no Lintro config)
    elif os.environ.get("LINTRO_TEST_MODE") == EnvBool.TRUE:
        cmd.append("--isolated")

    # Add configuration options
    selected_rules = _get_list_option(tool.options, "select")
    ignored_rules = _get_set_option(tool.options, "ignore")
    extend_selected_rules = _get_list_option(tool.options, "extend_select")

    # Ensure E501 is included when selecting E-family
    # Check in selected_rules, extend_selected_rules, and ignored_rules
    has_e_family = ("E" in selected_rules) or ("E" in extend_selected_rules)

    # Add E501 when E-family is present and E501 not already ignored
    # or in selected/extend
    if (
        has_e_family
        and "E501" not in ignored_rules
        and "E501" not in selected_rules
        and "E501" not in extend_selected_rules
    ):
        extend_selected_rules.append("E501")

    if selected_rules:
        cmd.extend(["--select", ",".join(selected_rules)])
    if ignored_rules:
        cmd.extend(["--ignore", ",".join(sorted(ignored_rules))])
    if extend_selected_rules:
        cmd.extend(["--extend-select", ",".join(extend_selected_rules)])
    extend_ignored_rules = _get_list_option(tool.options, "extend_ignore")
    if extend_ignored_rules:
        cmd.extend(["--extend-ignore", ",".join(extend_ignored_rules)])
    # Options fill in each setting enforce leaves unset (#3068).
    cmd.extend(unenforced_option_args(tool))

    # Fix options
    if fix:
        cmd.append("--fix")
        # Unset (the default) passes neither flag, so Ruff's own
        # ``unsafe-fixes`` setting decides and Ruff's default is safe fixes
        # only. An explicit lintro option overrides that setting (#3745).
        unsafe_fixes = tool.options.get("unsafe_fixes")
        if unsafe_fixes is not None:
            cmd.append("--unsafe-fixes" if unsafe_fixes else "--no-unsafe-fixes")
        if tool.options.get("show_fixes"):
            cmd.append("--show-fixes")
        # Ruff's own ``fix-only = true`` would suppress the diagnostics the
        # fix pass counts as remaining, so only lintro's option enables it.
        cmd.append("--fix-only" if tool.options.get("fix_only") else "--no-fix-only")
    else:
        # A read-only check must not write. Ruff's own ``fix = true`` or
        # ``fix-only = true`` would apply fixes, unsafe ones included when its
        # config enables them, before the fix pass's flags take effect.
        # ``--no-fix`` alone still writes under ``fix-only`` (#3745).
        cmd.extend(["--no-fix", "--no-fix-only"])

    # Output format
    cmd.extend(["--output-format", RUFF_OUTPUT_FORMAT])

    # Add files
    cmd.extend(files)

    return cmd


def build_ruff_format_command(
    tool: "RuffPlugin",
    files: list[str],
    check_only: bool = False,
) -> list[str]:
    """Build the ruff format command.

    Args:
        tool: RuffTool instance
        files: list[str]: List of files to format.
        check_only: bool: Whether to only check formatting without applying changes.

    Returns:
        list[str]: List of command arguments.
    """
    cmd: list[str] = tool._get_executable_command(tool_name="ruff") + ["format"]

    if check_only:
        cmd.append("--check")

    # Enforce args first; options fill in each setting enforce leaves unset,
    # exactly as ruff check does, so format and check agree (#3068).
    cmd.extend(tool._build_config_args())
    cmd.extend(unenforced_option_args(tool))

    # Add files
    cmd.extend(files)

    return cmd


def ruff_check_commands(
    tool: "RuffPlugin",
    rel_files: list[str],
    cwd: str | None,
) -> tuple[PlannedCommand, ...]:
    """Build every command ``ruff`` check mode runs for one set of files.

    The check runs these and ``lintro config explain`` reports them, so the
    two cannot disagree (#3677).

    Args:
        tool: Configured Ruff plugin.
        rel_files: Files relative to ``cwd``.
        cwd: Directory Ruff runs from.

    Returns:
        The lint command, then the ``format --check`` command when the
        ``format_check`` option is on.
    """
    files = tuple(rel_files)
    lint = build_ruff_check_command(tool=tool, files=list(files), fix=False)
    commands = [PlannedCommand(argv=tuple(lint), files=files, cwd=cwd)]
    if tool.options.get("format_check", False):
        format_cmd = build_ruff_format_command(
            tool=tool,
            files=list(files),
            check_only=True,
        )
        if tool.options.get("_baseline_coverage", False):
            format_cmd.append("--verbose")
        commands.append(PlannedCommand(argv=tuple(format_cmd), files=files, cwd=cwd))
    return tuple(commands)
