"""Main Lintro configuration model."""

from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    StrictStr,
    field_validator,
)

from lintro.config.deps_config import DepsConfig
from lintro.config.enforce_config import EnforceConfig
from lintro.config.execution_config import ExecutionConfig
from lintro.config.output_config import OutputConfig
from lintro.config.review_config import ReviewConfig
from lintro.config.tool_config import LintroToolConfig
from lintro.config.watch_config import WatchConfig

__all__ = [
    "DepsConfig",
    "EnforceConfig",
    "ExecutionConfig",
    "LintroConfig",
    "LintroToolConfig",
    "OutputConfig",
    "ReviewConfig",
    "WatchConfig",
]


def _tool_name_aliases(tool_name: str) -> tuple[str, ...]:
    """Return case-normalized lookup aliases for hyphen/underscore tool names."""
    tool_lower = tool_name.lower()
    candidates = [
        tool_lower,
        tool_lower.replace("-", "_"),
        tool_lower.replace("_", "-"),
    ]
    return tuple(dict.fromkeys(candidates))


def _contains_tool_name_alias(tool_name: str, configured_names: list[str]) -> bool:
    """Check whether a configured tool-name list contains any spelling alias."""
    aliases = set(_tool_name_aliases(tool_name))
    configured = {name.lower() for name in configured_names}
    return not aliases.isdisjoint(configured)


class LintroConfig(BaseModel):
    """Main Lintro configuration container.

    This is the root configuration object loaded from .lintro-config.yaml.
    Follows the tiered model:

    1. execution: What tools run and how
    2. enforce: Cross-cutting settings that override native configs
    3. defaults: Fallback config when no native config exists
    4. tools: Per-tool enable/disable and config source
    5. ai: Optional AI-powered issue intelligence (raw mapping)

    Attributes:
        model_config: Pydantic model configuration.
        execution: Execution control settings.
        enforce: Cross-cutting settings enforced via CLI flags.
        defaults: Fallback configs for tools without native configs.
        tools: Per-tool configuration, keyed by tool name.
        ai: Raw ``ai:`` section from config, stored verbatim. The AI layer
            parses it into ``AIConfig`` via ``resolve_ai_config`` so that
            core config never imports the AI package (issue #724).
        review: Diff review command configuration (checklist items).
        output: Console output presentation settings (e.g. ASCII art toggle).
        watch: Watch-mode (``lintro watch``) defaults.
        deps: Dependency version policy configuration.
        baseline: Optional fingerprint baseline path, relative to project config.
        config_path: Path to the project config file (set by loader).
        global_config_path: Path to the user-level global config file, if one
            was found and merged (set by loader).
        global_contributed_keys: Dotted key paths whose effective value came
            from the global config (i.e. the project config did not override
            them). Set by loader.
    """

    model_config = ConfigDict(frozen=False, extra="forbid")

    execution: ExecutionConfig = Field(default_factory=ExecutionConfig)
    enforce: EnforceConfig = Field(default_factory=EnforceConfig)
    defaults: dict[str, dict[str, Any]] = Field(default_factory=dict)
    tools: dict[str, LintroToolConfig] = Field(default_factory=dict)
    ai: dict[str, Any] = Field(default_factory=dict)
    review: ReviewConfig = Field(default_factory=ReviewConfig)
    output: OutputConfig = Field(default_factory=OutputConfig)
    watch: WatchConfig = Field(default_factory=WatchConfig)
    deps: DepsConfig = Field(default_factory=DepsConfig)
    baseline: StrictStr | None = Field(default=None, min_length=1)
    # Project-only provenance. Never inherit this from global config.
    _generated: dict[str, Any] = PrivateAttr(default_factory=dict)
    _toml_options: dict[str, Any] | None = PrivateAttr(default=None)
    _discovered_toml_options: dict[str, Any] | None = PrivateAttr(default=None)
    _tool_sources: dict[str, list[str]] = PrivateAttr(default_factory=dict)
    _native_line_length: bool = PrivateAttr(default=False)
    _toml_path: str | None = PrivateAttr(default=None)
    _toml_error: tuple[str, str, str] | None = PrivateAttr(default=None)

    config_path: str | None = None
    global_config_path: str | None = None
    global_contributed_keys: list[str] = Field(default_factory=list)

    @field_validator("tools")
    @classmethod
    def _validate_rule_pack_tools(
        cls,
        tools: dict[str, LintroToolConfig],
    ) -> dict[str, LintroToolConfig]:
        """Reject packs whose configured tool cannot execute them.

        Args:
            tools: Validated per-tool configurations, including model instances.

        Returns:
            Tool configurations with supported pack selections.

        Raises:
            ValueError: If a non-Semgrep tool enables a rule pack.
        """
        for name, tool in tools.items():
            if tool.rule_packs and name.lower() != "semgrep":
                raise ValueError(
                    f"tools.{name}.rule_packs is only supported for Semgrep",
                )
        return tools

    def get_tool_config(self, tool_name: str) -> LintroToolConfig:
        """Get configuration for a specific tool.

        Args:
            tool_name: Name of the tool (e.g., "ruff", "black").

        Returns:
            LintroToolConfig: Tool configuration. Returns default config if not
                explicitly configured.
        """
        tool_configs = {name.lower(): config for name, config in self.tools.items()}
        for candidate in _tool_name_aliases(tool_name):
            if candidate in tool_configs:
                return tool_configs[candidate]
        return LintroToolConfig()

    def is_tool_in_enabled_tools(self, tool_name: str) -> bool:
        """Check if a tool is allowed by ``execution.enabled_tools``.

        Args:
            tool_name: Name of the tool.

        Returns:
            bool: True when ``enabled_tools`` is unset (``None``) or contains the
                tool name using either hyphen or underscore spelling.
        """
        if self.execution.enabled_tools is None:
            return True
        return _contains_tool_name_alias(tool_name, self.execution.enabled_tools)

    def is_tool_enabled(self, tool_name: str) -> bool:
        """Check if a tool is enabled.

        A tool is enabled if:
        1. execution.enabled_tools is unset (all tools enabled), OR
        2. tool_name is in execution.enabled_tools, AND
        3. The tool's config has enabled=True (default)

        Args:
            tool_name: Name of the tool.

        Returns:
            bool: True if tool should run.
        """
        # Check execution.enabled_tools filter
        if not self.is_tool_in_enabled_tools(tool_name):
            return False

        # Check tool-specific enabled flag
        tool_config = self.get_tool_config(tool_name)
        return bool(tool_config.enabled)

    def is_tool_opted_in(self, tool_name: str) -> bool:
        """Check whether the config explicitly selects a tool.

        An opt-in tool (``ToolDefinition.default_enabled=False``) runs on a
        default run only when the config names it: in a non-empty
        ``execution.enabled_tools``, or with ``tools.<name>: true`` /
        ``tools.<name>.enabled: true``. A tool that is merely configured, for
        example with only a ``timeout``, is not opted in.

        Args:
            tool_name: Name of the tool.

        Returns:
            bool: True when the config explicitly enables the tool.
        """
        enabled_tools = self.execution.enabled_tools
        if enabled_tools and _contains_tool_name_alias(tool_name, enabled_tools):
            return True
        tool_configs = {name.lower(): config for name, config in self.tools.items()}
        for candidate in _tool_name_aliases(tool_name):
            config = tool_configs.get(candidate)
            if config is not None:
                return bool(config.enabled) and "enabled" in config.explicit_keys
        return False

    def get_tool_defaults(self, tool_name: str) -> dict[str, Any]:
        """Get default configuration for a tool.

        Used when the tool has no native config file.

        Args:
            tool_name: Name of the tool.

        Returns:
            dict[str, Any]: Default configuration or empty dict.
        """
        return self.defaults.get(tool_name.lower(), {})

    def get_effective_line_length(self, tool_name: str) -> int | None:
        """Get effective line length for a specific tool.

        In the tiered model, this simply returns the enforce.line_length
        value, which will be injected via CLI flags.

        Args:
            tool_name: Name of the tool (unused, kept for compatibility).

        Returns:
            int | None: Enforced line length or None.
        """
        line_length: int | None = self.enforce.line_length
        return line_length

    def get_effective_target_python(self, tool_name: str) -> str | None:
        """Get effective Python target version for a specific tool.

        In the tiered model, this simply returns the enforce.target_python
        value, which will be injected via CLI flags.

        Args:
            tool_name: Name of the tool (unused, kept for compatibility).

        Returns:
            str | None: Enforced target version or None.
        """
        target_python: str | None = self.enforce.target_python
        return target_python
