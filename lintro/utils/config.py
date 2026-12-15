"""Project configuration helpers for Lintro.

This module provides centralized access to configuration from pyproject.toml
and other config sources. It consolidates functionality from config_loaders
and config_utils into a single module.

Reads configuration from `pyproject.toml` under the `[tool.lintro]` table.
Allows tool-specific defaults via `[tool.lintro.<tool>]` (e.g., `[tool.lintro.ruff]`).
"""

from __future__ import annotations

import configparser
import os
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from loguru import logger

__all__ = [
    # Core pyproject loading
    "load_pyproject",
    "load_pyproject_config",
    "load_tool_config_from_pyproject",
    "clear_pyproject_cache",
    # Lintro config loading
    "load_lintro_global_config",
    "load_lintro_tool_config",
    "load_module_size_config",
    # Tool-specific loaders
    "load_ruff_config",
    "load_bandit_config",
    "load_black_config",
    "load_mypy_config",
    "load_pydoclint_config",
    # Backward compatibility
    "get_central_line_length",
    "validate_line_length_consistency",
]


# =============================================================================
# Core pyproject.toml Loading
# =============================================================================

# Module-level caches keyed on resolved paths so that different working
# directories get independent cache entries (unlike functools.lru_cache
# which has no awareness of cwd).
_pyproject_path_cache: dict[Path, Path | None] = {}
_pyproject_data_cache: dict[Path, dict[str, Any]] = {}


def clear_pyproject_cache() -> None:
    """Clear both pyproject path and data caches.

    Call this when the working directory may have changed or when
    pyproject.toml contents should be re-read from disk.
    """
    _pyproject_path_cache.clear()
    _pyproject_data_cache.clear()


def _find_pyproject(start_path: Path | None = None) -> Path | None:
    """Search for pyproject.toml up the directory tree.

    Results are cached by resolved start path so that different working
    directories return the correct pyproject.toml.

    Args:
        start_path: Optional starting path for search.
                    Defaults to current working directory.

    Returns:
        Path to pyproject.toml if found, None otherwise.
    """
    if start_path is None:
        start_path = Path.cwd()
    key = start_path.resolve()
    if key in _pyproject_path_cache:
        return _pyproject_path_cache[key]
    for parent in [key, *key.parents]:
        candidate = parent / "pyproject.toml"
        if candidate.exists():
            _pyproject_path_cache[key] = candidate
            return candidate
    _pyproject_path_cache[key] = None
    return None


def load_pyproject() -> dict[str, Any]:
    """Load the full pyproject.toml with caching.

    Results are cached by resolved pyproject path so that different
    working directories correctly load their own pyproject.toml.

    Returns:
        Full pyproject.toml contents as dict
    """
    pyproject_path = _find_pyproject()
    if not pyproject_path:
        logger.debug("No pyproject.toml found in current directory or parents")
        return {}
    key = pyproject_path.resolve()
    if key in _pyproject_data_cache:
        return _pyproject_data_cache[key]
    try:
        with pyproject_path.open("rb") as f:
            data = tomllib.load(f)
        _pyproject_data_cache[key] = data
        return data
    except OSError as e:
        logger.warning(f"Failed to read pyproject.toml at {pyproject_path}: {e}")
        return {}
    except tomllib.TOMLDecodeError as e:
        logger.warning(f"Failed to parse pyproject.toml at {pyproject_path}: {e}")
        return {}


def load_pyproject_config() -> dict[str, Any]:
    """Load the entire pyproject.toml configuration.

    Alias for load_pyproject() for backward compatibility.

    Returns:
        dict[str, Any]: Complete pyproject.toml configuration, or empty dict if
        not found.
    """
    return load_pyproject()


def _get_lintro_section() -> dict[str, Any]:
    """Extract the [tool.lintro] section from pyproject.toml.

    Returns:
        The tool.lintro section as a dict, or {} if not found or invalid.
    """
    pyproject = load_pyproject()
    tool_section_raw = pyproject.get("tool", {})
    tool_section = tool_section_raw if isinstance(tool_section_raw, dict) else {}
    lintro_config_raw = tool_section.get("lintro", {})
    return lintro_config_raw if isinstance(lintro_config_raw, dict) else {}


# =============================================================================
# Lintro Configuration Loading
# =============================================================================

# Non-tool structural sections under [tool.lintro] that are not backed by a
# registered tool but must still be excluded from the "global" config dict
# returned by ``load_lintro_global_config``.
STRUCTURAL_SECTIONS: frozenset[str] = frozenset(
    {
        "module_size",
        "versions",
    },
)

# Legacy/alternate section names mapped to the canonical ``ToolName`` value.
# These do not match a ``ToolName`` spelling directly (e.g. the underlying
# binary name rather than the canonical tool name) but are accepted in config.
LEGACY_TOOL_SECTION_ALIASES: dict[str, str] = {
    "markdownlint-cli2": "markdownlint",
}


def _get_tool_sections() -> frozenset[str]:
    """Build the set of section names that identify tool-specific config.

    Derives the set from the registered tool list (``ToolName``) instead of
    a hardcoded, closed set, so newly registered tools are automatically
    recognized without editing this module. Both the canonical
    underscore-spelled name (e.g. ``astro_check``) and its hyphenated
    equivalent (e.g. ``astro-check``) are included, since either spelling
    may appear as a TOML table name.

    Returns:
        frozenset[str]: Section names treated as tool-specific config.
    """
    # Inline import: ToolName is a static StrEnum with no dependency on the
    # plugin registry or tool definitions, avoiding a circular import
    # between this module and the tool subsystem (tool definitions import
    # lintro.utils.config at module level).
    from lintro.enums.tool_name import ToolName

    tool_sections = {tool.value for tool in ToolName}
    tool_sections |= {tool.value.replace("_", "-") for tool in ToolName}
    tool_sections |= set(LEGACY_TOOL_SECTION_ALIASES)
    return frozenset(tool_sections)


def load_lintro_global_config() -> dict[str, Any]:
    """Load global Lintro configuration from [tool.lintro].

    Returns:
        Global configuration dictionary (excludes tool-specific sections)
    """
    lintro_config = _get_lintro_section()

    excluded_sections = _get_tool_sections() | STRUCTURAL_SECTIONS

    return {k: v for k, v in lintro_config.items() if k not in excluded_sections}


def _tool_table(source: Mapping[str, Any], tool_name: str) -> Mapping[str, Any]:
    """Look up a tool table, preferring the exact spelling over aliases.

    Args:
        source: Lintro settings from TOML.
        tool_name: Registered tool name.

    Returns:
        The selected table or an empty mapping.
    """
    for key in (tool_name, tool_name.replace("-", "_"), tool_name.replace("_", "-")):
        if key in source:
            table = source[key]
            return table if isinstance(table, Mapping) else {}
    return {}


def load_lintro_tool_config(tool_name: str) -> dict[str, Any]:
    """Load tool-specific Lintro config from [tool.lintro.<tool>].

    Args:
        tool_name: Name of the tool

    Returns:
        Tool-specific Lintro configuration
    """
    tool_config = _tool_table(_get_lintro_section(), tool_name)
    return tool_config if isinstance(tool_config, dict) else {}


def load_module_size_config() -> dict[str, Any]:
    """Load module-size gate configuration from pyproject.

    Reads the ``[tool.lintro.module_size]`` table. See
    ``lintro/utils/module_size.py`` for the ratchet-down plan.

    Returns:
        Dict with keys like:
            - enabled: bool
            - threshold: int
            - baseline: list[str]
            - exclude: list[str]
    """
    cfg = _get_lintro_section()
    section = cfg.get("module_size", {})
    if isinstance(section, dict):
        return section
    return {}


# =============================================================================
# Tool Configuration Loading (from pyproject.toml [tool.<tool>])
# =============================================================================


def load_tool_config_from_pyproject(tool_name: str) -> dict[str, Any]:
    """Load tool-specific configuration from pyproject.toml [tool.<tool_name>].

    Args:
        tool_name: Name of the tool to load config for.

    Returns:
        dict[str, Any]: Tool configuration dictionary, or empty dict if not found.
    """
    pyproject_data = load_pyproject()
    tool_section = pyproject_data.get("tool", {})

    if tool_name in tool_section:
        config = tool_section[tool_name]
        if isinstance(config, dict):
            return config

    return {}


def load_ruff_config() -> dict[str, Any]:
    """Load ruff configuration from pyproject.toml with flattened lint settings.

    Returns:
        dict[str, Any]: Ruff configuration dictionary with flattened lint settings.
    """
    config = load_tool_config_from_pyproject("ruff")

    # Flatten nested lint section to top level for easy access
    if "lint" in config:
        lint_config = config["lint"]
        if isinstance(lint_config, dict):
            if "select" in lint_config:
                config["select"] = lint_config["select"]
            if "ignore" in lint_config:
                config["ignore"] = lint_config["ignore"]
            if "extend-select" in lint_config:
                config["extend_select"] = lint_config["extend-select"]
            if "extend-ignore" in lint_config:
                config["extend_ignore"] = lint_config["extend-ignore"]

    return config


def load_bandit_config() -> dict[str, Any]:
    """Load bandit configuration from pyproject.toml.

    Returns:
        dict[str, Any]: Bandit configuration dictionary.
    """
    return load_tool_config_from_pyproject("bandit")


def load_pydoclint_config() -> dict[str, Any]:
    """Load pydoclint configuration from pyproject.toml.

    Returns:
        dict[str, Any]: Pydoclint configuration dictionary.
    """
    return load_tool_config_from_pyproject("pydoclint")


def load_black_config() -> dict[str, Any]:
    """Load black configuration from pyproject.toml.

    Returns:
        dict[str, Any]: Black configuration dictionary.
    """
    return load_tool_config_from_pyproject("black")


def _read_selected_mypy_config(path: Path) -> dict[str, Any]:
    """Read the mypy section of an explicitly selected config file.

    Args:
        path: A ``pyproject.toml``-style TOML file or an INI-style file such
            as ``mypy.ini`` or ``setup.cfg``.

    Returns:
        The file's mypy settings, empty when it has none or cannot be read.
    """
    try:
        if path.suffix == ".toml":
            with path.open("rb") as handle:
                section = tomllib.load(handle).get("tool", {}).get("mypy", {})
            return section if isinstance(section, dict) else {}
        parser = configparser.ConfigParser()
        parser.read(path)
        section = dict(parser["mypy"]) if "mypy" in parser else {}
        if isinstance(section.get("files"), str):
            # mypy reads an INI ``files`` as a comma- or newline-separated
            # list; discovery needs one path per entry.
            section["files"] = [
                entry.strip()
                for entry in section["files"].replace("\n", ",").split(",")
                if entry.strip()
            ]
        return section
    except (OSError, configparser.Error, tomllib.TOMLDecodeError) as e:
        logger.warning(f"Failed to load mypy config from {path}: {e}")
        return {}


def load_mypy_config(
    base_dir: Path | None = None,
    config_file: str | None = None,
) -> tuple[dict[str, Any], Path | None]:
    """Load mypy configuration from pyproject.toml or mypy.ini files.

    Args:
        base_dir: Directory to search for mypy configuration files.
            Defaults to the current working directory.
        config_file: The config file the run selects (mypy's
            ``config_file`` option), as configured. When given it is the only
            file read, so its ``files`` and ``exclude`` decide the scope rather
            than a discovered config mypy is told to ignore (#3676). ``~`` is
            expanded on the raw string, exactly as ``option_path_value`` does
            for mypy's ``--config-file``: ``./~/mypy.ini`` is a project file,
            ``~/mypy.ini`` a home one.

    Returns:
        tuple[dict[str, Any], Path | None]: Parsed configuration data and the
            path to the config file if found.
    """
    root = base_dir or Path.cwd()
    if config_file is not None:
        # Expand before Path() normalises "./~/x" to "~/x", which would then
        # expand to the home directory while mypy itself reads ./~/x.
        expanded = Path(os.path.expanduser(config_file))
        selected = expanded if expanded.is_absolute() else root / expanded
        return _read_selected_mypy_config(selected), selected

    # Try pyproject.toml first
    pyproject = root / "pyproject.toml"
    if pyproject.exists():
        try:
            with pyproject.open("rb") as handle:
                data = tomllib.load(handle)
            pyproject_config = data.get("tool", {}).get("mypy", {}) or {}
            if pyproject_config:
                return pyproject_config, pyproject
        except (OSError, tomllib.TOMLDecodeError, KeyError, TypeError) as e:
            logger.warning(f"Failed to load mypy config from pyproject.toml: {e}")

    # Fallback to mypy.ini or .mypy.ini
    for ini_name in ["mypy.ini", ".mypy.ini"]:
        config_path = root / ini_name
        if config_path.exists():
            try:
                parser = configparser.ConfigParser()
                parser.read(config_path)
                if "mypy" in parser:
                    config_dict = dict(parser["mypy"])
                    return config_dict, config_path
            except (OSError, configparser.Error) as e:
                logger.warning(f"Failed to load mypy config from {ini_name}: {e}")

    return {}, None


# =============================================================================
# Backward Compatibility Functions
# =============================================================================


def get_central_line_length() -> int | None:
    """Get the central line length configuration.

    Backward-compatible wrapper that returns the effective line length
    for Ruff (which serves as the source of truth).

    Returns:
        Line length value if configured, None otherwise.
    """
    # Import here to avoid circular import
    from lintro.utils.unified_config import get_effective_line_length

    return get_effective_line_length("ruff")


def validate_line_length_consistency() -> list[str]:
    """Validate line length consistency across tools.

    Returns:
        List of warning messages about inconsistencies.
    """
    # Import here to avoid circular import
    from lintro.utils.unified_config import validate_config_consistency

    return validate_config_consistency()
