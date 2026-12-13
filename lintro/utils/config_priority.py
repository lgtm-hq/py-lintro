"""Configuration precedence helpers for Lintro.

This module resolves effective configuration values across the config
sources. Execution order is *not* configuration: it is derived from declared
tool claims by :mod:`lintro.tools.core.scheduler` (#1742).
"""

from __future__ import annotations

from typing import Any

from lintro.utils.config import (
    load_lintro_global_config,
    load_lintro_tool_config,
    load_pyproject,
)
from lintro.utils.config_constants import GLOBAL_SETTINGS
from lintro.utils.native_parsers import _load_native_tool_config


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


def get_effective_line_length(tool_name: str) -> int | None:
    """Get the effective line length for a specific tool.

    Priority:
    1. [tool.lintro.<tool>] line_length
    2. [tool.lintro] line_length
    3. [tool.ruff] line-length (as fallback source of truth)
    4. Native tool config
    5. None (use tool default)

    Args:
        tool_name: Name of the tool.

    Returns:
        Effective line length, or None to use tool default.
    """
    for source in (load_lintro_tool_config(tool_name), load_lintro_global_config()):
        for key in ("line_length", "line-length"):
            value = source.get(key)
            if type(value) is int and value > 0:
                return value

    pyproject = load_pyproject()
    tool_section = pyproject.get("tool", {})
    ruff_config = tool_section.get("ruff", {}) if isinstance(tool_section, dict) else {}
    if isinstance(ruff_config, dict):
        for key in ("line-length", "line_length"):
            value = ruff_config.get(key)
            if type(value) is int and value > 0:
                return value

    native = _load_native_tool_config(tool_name)
    setting_key = GLOBAL_SETTINGS.get("line_length", {}).get("tools", {}).get(tool_name)
    if setting_key:
        value = _get_nested_value(native, setting_key)
        if type(value) is int and value > 0:
            return value
    return None
