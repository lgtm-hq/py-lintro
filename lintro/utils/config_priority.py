"""Configuration precedence helpers for Lintro.

This module resolves effective configuration values across the config
sources. Execution order is *not* configuration: it is derived from declared
tool claims by :mod:`lintro.tools.core.scheduler` (#1742).
"""

from __future__ import annotations

from typing import Any

from lintro.enums.option_source_kind import OptionSourceKind
from lintro.models.core.option_source import OptionSource
from lintro.utils.config import (
    _find_pyproject,
    load_lintro_global_config,
    load_lintro_tool_config,
    load_pyproject,
)
from lintro.utils.config_constants import GLOBAL_SETTINGS
from lintro.utils.native_parsers import _load_native_tool_config

#: Private tool option set when ``line_length`` comes only from the tool's own
#: native configuration, not from anything the user gave lintro (#3079).
INHERITED_LINE_LENGTH_OPTION: str = "_inherited_line_length"


def mark_inherited_line_length(tool: Any) -> None:
    """Record that a tool's ``line_length`` option was inherited, not requested.

    Args:
        tool: Tool plugin whose options were just applied.
    """
    options = getattr(tool, "options", None)
    if isinstance(options, dict):
        options[INHERITED_LINE_LENGTH_OPTION] = True


def _get_nested_value(config: dict[str, Any], key_path: str) -> Any:
    """Get a nested value from a config dict using dot notation.

    Args:
        config: Configuration dictionary.
        key_path: Dot-separated key path (e.g., "line-length.max").

    Returns:
        Value at path, or None if not found.
    """
    keys = key_path.split(".")
    current = config
    for key in keys:
        if isinstance(current, dict) and key in current:
            current = current[key]
        else:
            return None
    return current


def _pyproject_label() -> str:
    """Name the ``pyproject.toml`` lintro reads, for a source label.

    Returns:
        Its path, or ``pyproject.toml`` when none is found.
    """
    found = _find_pyproject()
    return str(found) if found else "pyproject.toml"


def line_length_resolution(
    tool_name: str,
) -> tuple[int | None, bool, OptionSource | None]:
    """Resolve the shared line length for a tool and say where it came from.

    Priority:
    1. [tool.lintro.<tool>] line_length
    2. [tool.lintro] line_length
    3. [tool.ruff] line-length (as fallback source of truth)
    4. Native tool config
    5. None (use tool default)

    A value is *inherited* when only the tool's own native configuration in
    the working directory's ``pyproject.toml`` supplied it (step 4). Nobody
    asked lintro for it: the tool would read the same file itself, and a
    nested project's configuration, which lintro does not load, may differ
    (#3079).

    Args:
        tool_name: Name of the tool.

    Returns:
        The effective line length (None to use the tool default), whether it
        is inherited from the tool's native configuration, and the source
        ``lintro config explain`` reports for it (#3677).
    """
    tiers = (
        (load_lintro_tool_config(tool_name), f"[tool.lintro.{tool_name}]"),
        (load_lintro_global_config(), "[tool.lintro]"),
    )
    for source, table in tiers:
        for key in ("line_length", "line-length"):
            value = source.get(key)
            if type(value) is int and value > 0:
                return (
                    value,
                    False,
                    OptionSource(
                        OptionSourceKind.PYPROJECT,
                        file=_pyproject_label(),
                        key=f"{table} {key}",
                    ),
                )

    pyproject = load_pyproject()
    tool_section = pyproject.get("tool", {})
    ruff_config = tool_section.get("ruff", {}) if isinstance(tool_section, dict) else {}
    if isinstance(ruff_config, dict):
        for key in ("line-length", "line_length"):
            value = ruff_config.get(key)
            if type(value) is int and value > 0:
                return (
                    value,
                    False,
                    OptionSource(
                        OptionSourceKind.NATIVE_CONFIG,
                        file=_pyproject_label(),
                        key=f"[tool.ruff] {key}",
                    ),
                )

    native = _load_native_tool_config(tool_name)
    setting_key = GLOBAL_SETTINGS.get("line_length", {}).get("tools", {}).get(tool_name)
    if setting_key:
        value = _get_nested_value(native, setting_key)
        if type(value) is int and value > 0:
            return (
                value,
                True,
                OptionSource(
                    OptionSourceKind.NATIVE_CONFIG,
                    key=f"{tool_name}'s native config: {setting_key}",
                ),
            )
    return None, False, None


def get_effective_line_length_origin(tool_name: str) -> tuple[int | None, bool]:
    """Get the effective line length for a tool and whether it is inherited.

    See :func:`line_length_resolution` for the priority.

    Args:
        tool_name: Name of the tool.

    Returns:
        The effective line length, or None to use the tool default, and
        whether the value is inherited from the tool's native configuration.
    """
    value, inherited, _source = line_length_resolution(tool_name)
    return value, inherited


def get_effective_line_length(tool_name: str) -> int | None:
    """Get the effective line length for a specific tool.

    Args:
        tool_name: Name of the tool.

    Returns:
        Effective line length, or None to use tool default. See
        :func:`get_effective_line_length_origin` for the priority.
    """
    return get_effective_line_length_origin(tool_name)[0]
