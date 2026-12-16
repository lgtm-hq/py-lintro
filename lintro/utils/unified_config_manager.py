"""Unified configuration manager class for Lintro.

This module provides the central configuration manager that coordinates
loading, merging, and applying configurations from multiple sources.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

from lintro.models.core.option_source import OptionProvenance
from lintro.utils.config import (
    _tool_table,
    load_lintro_global_config,
    load_lintro_tool_config,
)
from lintro.utils.config_constants import ToolConfigInfo
from lintro.utils.config_priority import (
    get_effective_line_length,
    get_effective_line_length_origin,
    line_length_resolution,
    mark_inherited_line_length,
)
from lintro.utils.config_validation import (
    get_tool_config_summary,
    is_tool_injectable,  # Used in get_tool_config() fallback
    validate_config_consistency,
)
from lintro.utils.native_parsers import _load_native_tool_config
from lintro.utils.run_options import apply_run_options


def _explicit_toml_options(
    toml: Mapping[str, Any],
    tool_name: str,
    injectable: bool,
) -> dict[str, Any]:
    """Normalize explicit options without consulting working-directory settings.

    Args:
        toml: Selected TOML Lintro section.
        tool_name: Selected plugin.
        injectable: Whether line length can be injected.

    Returns:
        Tool options with valid normalized line length.
    """
    options = _tool_table(toml, tool_name)
    result = {
        k: v for k, v in options.items() if k not in {"line_length", "line-length"}
    }
    for source in (options, toml) if injectable else (options,):
        for key in ("line_length", "line-length"):
            value = source.get(key)
            if type(value) is int and value > 0:
                return {**result, "line_length": value}
    return result


def _native_only_length(tool_name: str, line_length: int | None) -> int | None:
    """Return the effective length when only the tool's native config gave it.

    Args:
        tool_name: Name of the tool.
        line_length: The effective line length, or None.

    Returns:
        ``line_length`` when nothing but the tool's own native configuration
        supplied it, else None.
    """
    if line_length is None:
        return None
    origin = get_effective_line_length_origin(tool_name)
    return line_length if origin == (line_length, True) else None


def _record_toml_sources(
    provenance: OptionProvenance | None,
    tool_name: str,
    normalized: Mapping[str, Any],
    raw: Mapping[str, Any],
    toml: Mapping[str, Any],
) -> None:
    """Record the ``[tool.lintro]`` keys that were applied.

    Args:
        provenance: Recorder, or None outside ``lintro config explain``.
        tool_name: Name of the tool.
        normalized: Options taken from the TOML tier.
        raw: The tool's own ``[tool.lintro.<tool>]`` table.
        toml: ``[tool.lintro]`` itself.
    """
    if provenance is None:
        return
    for key in normalized:
        if key != "line_length":
            provenance.record_toml(tool_name, key)
            continue
        # The same search as _explicit_toml_options: the tool's table first,
        # then [tool.lintro], each spelling in its order.
        for table, source in ((True, raw), (False, toml)):
            spelled = next(
                (
                    name
                    for name in ("line_length", "line-length")
                    if type(source.get(name)) is int and source[name] > 0
                ),
                None,
            )
            if spelled is not None:
                provenance.record_toml(tool_name, key, table=table, spelled=spelled)
                break


def _record_line_length_source(
    provenance: OptionProvenance | None,
    tool_name: str,
) -> None:
    """Record where the shared line length came from.

    Args:
        provenance: Recorder, or None outside ``lintro config explain``.
        tool_name: Name of the tool.
    """
    if provenance is None:
        return
    source = line_length_resolution(tool_name)[2]
    if source is not None:
        provenance.record("line_length", source)


def _record_yaml_sources(
    provenance: OptionProvenance | None,
    tool_name: str,
    applied: Sequence[tuple[str, bool]],
) -> None:
    """Record the ``tools.<name>`` values that were applied.

    Args:
        provenance: Recorder, or None outside ``lintro config explain``.
        tool_name: Name of the tool.
        applied: Applied keys in order, with whether the user-level file
            supplied each; a later entry overrides an earlier one.
    """
    if provenance is None:
        return
    for key, is_global in applied:
        provenance.record_yaml(tool_name, key, is_global=is_global)


def _record_cli_sources(
    provenance: OptionProvenance | None,
    tool_name: str,
    cli_overrides: Mapping[str, Any],
) -> None:
    """Record the ``--tool-options`` values that were applied.

    Args:
        provenance: Recorder, or None outside ``lintro config explain``.
        tool_name: Name of the tool.
        cli_overrides: Command-line values, applied last.
    """
    if provenance is None:
        return
    for key in cli_overrides:
        provenance.record_cli(tool_name, key)


def _mark_if_inherited(
    tool: Any,
    effective: Mapping[str, Any],
    inherited: int | None,
    *,
    explicit_sources: Sequence[Mapping[str, object]],
) -> None:
    """Mark the tool's ``line_length`` as inherited when it still is.

    Args:
        tool: Tool plugin whose options were just applied.
        effective: The options that were applied.
        inherited: The value taken only from the tool's native configuration.
        explicit_sources: Option mappings a user wrote for this tool.
    """
    if (
        inherited is not None
        and effective.get("line_length") == inherited
        and not any(
            "line_length" in source or "line-length" in source
            for source in explicit_sources
        )
    ):
        mark_inherited_line_length(tool)


@dataclass
class UnifiedConfigManager:
    """Central configuration manager for Lintro.

    This class provides a unified interface for:
    - Loading and merging configurations from multiple sources.
    - Computing effective configurations for each tool.
    - Validating configuration consistency.
    - Managing tool execution order.

    Attributes:
        global_config: Global Lintro configuration from [tool.lintro].
        tool_configs: Per-tool configuration info.
        warnings: List of configuration warnings.
    """

    global_config: dict[str, Any] = field(default_factory=dict)
    tool_configs: dict[str, ToolConfigInfo] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        """Initialize configuration manager."""
        self.refresh()

    def refresh(self) -> None:
        """Reload all configuration from files."""
        self.global_config = load_lintro_global_config()
        self.tool_configs = get_tool_config_summary()
        self.warnings = validate_config_consistency()

    def get_effective_line_length(self, tool_name: str) -> int | None:
        """Get effective line length for a tool.

        Args:
            tool_name: Name of the tool.

        Returns:
            Effective line length or None.
        """
        return get_effective_line_length(tool_name)

    def get_tool_config(self, tool_name: str) -> ToolConfigInfo:
        """Get configuration info for a specific tool.

        Args:
            tool_name: Name of the tool.

        Returns:
            Tool configuration info.
        """
        if tool_name not in self.tool_configs:
            self.tool_configs[tool_name] = ToolConfigInfo(
                tool_name=tool_name,
                native_config=_load_native_tool_config(tool_name),
                lintro_tool_config=load_lintro_tool_config(tool_name),
                is_injectable=is_tool_injectable(tool_name),
            )
        return self.tool_configs[tool_name]

    def apply_config_to_tool(
        self,
        tool: Any,
        cli_overrides: dict[str, Any] | None = None,
        yaml_options: Mapping[str, object] | None = None,
        global_options: Mapping[str, object] | None = None,
        toml_options: Mapping[str, Any] | None = None,
        native_line_length: bool = False,
        provenance: OptionProvenance | None = None,
    ) -> None:
        """Apply effective configuration to a tool instance.

        Priority order:
        1. CLI overrides (if provided).
        2. Declared YAML run options.
        3. [tool.lintro.<tool>] config.
        4. Global [tool.lintro] settings.

        Args:
            tool: Tool instance with set_options method.
            cli_overrides: Optional CLI override options.
            yaml_options: Project YAML candidates.
            global_options: Global YAML candidates below TOML.
            toml_options: Loaded project TOML snapshot, including absent tools.
            native_line_length: Preserve native fallback for the current project.
            provenance: Recorder for where each applied value came from, used
                by ``lintro config explain``. A run passes none.

        Raises:
            TypeError: If tool configuration has type mismatches.
            ValueError: If tool configuration has invalid values.
        """
        tool_name = getattr(tool, "name", "").lower()
        if not tool_name:
            return

        # Start with global settings
        effective_opts: dict[str, Any] = {}
        inherited_length: int | None = None

        # Get cached tool config to avoid repeated file reads
        tool_config = self.get_tool_config(tool_name)

        # Apply global line_length if tool supports it
        if tool_config.is_injectable and (toml_options is None or native_line_length):
            line_length = self.get_effective_line_length(tool_name)
            if line_length is not None:
                effective_opts["line_length"] = line_length
                _record_line_length_source(provenance, tool_name)
            inherited_length = _native_only_length(tool_name, line_length)

        source = (
            toml_options
            if toml_options is not None
            else {
                **self.global_config,
                tool_name: tool_config.lintro_tool_config,
            }
        )
        normalized = _explicit_toml_options(
            source,
            tool_name,
            tool_config.is_injectable,
        )
        raw = _tool_table(source, tool_name)
        width_requested = "line_length" in raw or "line-length" in raw
        effective_opts.update(normalized)
        _record_toml_sources(provenance, tool_name, normalized, raw, source)

        if yaml_options or global_options:
            applied = apply_run_options(
                tool,
                yaml_options or {},
                effective_opts,
                global_options=global_options,
                cli=cli_overrides,
            )
            _record_yaml_sources(provenance, tool_name, applied)

        # Apply CLI overrides last (highest priority)
        if cli_overrides:
            effective_opts.update(cli_overrides)
            _record_cli_sources(provenance, tool_name, cli_overrides)

        if width_requested and "line_length" not in effective_opts:
            raise ValueError(f"{tool_name}.line_length must be a positive integer")
        if "line_length" in effective_opts:
            width = effective_opts["line_length"]
            if type(width) is not int or width <= 0:
                raise ValueError(f"{tool_name}.line_length must be a positive integer")

        # Apply to tool
        if effective_opts:
            try:
                tool.set_options(**effective_opts)
                _mark_if_inherited(
                    tool,
                    effective_opts,
                    inherited_length,
                    explicit_sources=(
                        normalized,
                        cli_overrides or {},
                        yaml_options or {},
                        global_options or {},
                    ),
                )
                logger.debug(f"Applied config to {tool_name}: {effective_opts}")
            except (ValueError, TypeError) as e:
                # Configuration errors should be visible and re-raised
                logger.warning(
                    f"Configuration error for {tool_name}: {e}",
                    exc_info=True,
                )
                raise
            except (AttributeError, KeyError, RuntimeError) as e:
                # Other unexpected errors - log at warning but allow execution
                logger.warning(
                    f"Failed to apply config to {tool_name}: {type(e).__name__}: {e}",
                    exc_info=True,
                )

    def get_report(self) -> str:
        """Get configuration report.

        Returns:
            Formatted configuration report string.
        """
        # Late import to avoid circular dependency
        from lintro.utils.config_reporting import get_config_report

        return str(get_config_report())

    def print_report(self) -> None:
        """Print configuration report."""
        # Late import to avoid circular dependency
        from lintro.utils.config_reporting import print_config_report

        print_config_report()
