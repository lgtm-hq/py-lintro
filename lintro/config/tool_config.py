"""Tool configuration model."""

from collections.abc import Mapping
from types import MappingProxyType

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator

from lintro.rules import validate_rule_packs


class LintroToolConfig(BaseModel):
    """Configuration for a single tool.

    In the tiered model, tools use their native configs by default.
    Lintro controls whether and how tools run.

    Attributes:
        model_config: Pydantic model configuration (class-level).
        enabled: Whether the tool is enabled.
        auto_install: Per-tool auto-install override.
            None means inherit from global setting.
        rule_packs: Opt-in packaged rules for Semgrep; empty by default.
    """

    model_config = ConfigDict(frozen=False, extra="forbid")

    enabled: bool = True
    auto_install: bool | None = None
    rule_packs: list[str] = Field(default_factory=list)

    # Keep plugin input outside the schema until discovery. Never forward
    # arbitrary keys to set_options or expose an extra YAML nesting level.
    _plugin_options: dict[str, object] = PrivateAttr(default_factory=dict)

    _global_options: dict[str, object] = PrivateAttr(default_factory=dict)

    # Retired keys found in either tier. They are reported, never forwarded.
    _retired_keys: set[str] = PrivateAttr(default_factory=set)
    # Schema fields written in the YAML, as opposed to model defaults. The
    # loader always passes rule_packs, so model_fields_set cannot tell (#3677).
    _explicit_keys: set[str] = PrivateAttr(default_factory=set)

    @property
    def plugin_options(self) -> Mapping[str, object]:
        """Return the project YAML candidates.

        Returns:
            Read-only project options.
        """
        return MappingProxyType(self._plugin_options)

    @property
    def global_options(self) -> Mapping[str, object]:
        """Return global candidates, including fallback values.

        Returns:
            Read-only global options.
        """
        return MappingProxyType(self._global_options)

    @property
    def retired_keys(self) -> frozenset[str]:
        """Return retired keys set for this tool in any YAML tier.

        Returns:
            Retired key names, such as ``config_source``.
        """
        return frozenset(self._retired_keys)

    @property
    def explicit_keys(self) -> frozenset[str]:
        """Return the schema fields the YAML sets, in any tier.

        Returns:
            Keys such as ``rule_packs`` or ``auto_install`` that a config
            file wrote, even to an empty or null value.
        """
        return frozenset(self._explicit_keys)

    @field_validator("rule_packs", mode="before")
    @classmethod
    def _validate_rule_packs(cls, value: object) -> list[str]:
        """Reject invalid pack names before Pydantic can coerce option types.

        Args:
            value: Unvalidated pack selection.

        Returns:
            Validated pack names.
        """
        return validate_rule_packs(value)
