"""Effective options for ``lintro config explain`` (#3677).

The configured plugin holds the options the run applied, with their sources
recorded while configuring. Two run-time rules decide what the tool really
gets, and both are applied here from the run's own code:

- ``enforce`` settings are passed on the command line and supersede the
  option they map to (``enforce.target_python`` supersedes Ruff's
  ``target_version``). The values come from ``enforced_options``, the list
  the argv builder uses.
- ``timeout`` goes through ``get_effective_timeout``, which replaces a value
  it rejects with the plugin default.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from lintro.config import LintroConfig
from lintro.config.tool_config_generator import enforced_options
from lintro.enums.option_source_kind import OptionSourceKind
from lintro.enums.validation_code import ValidationCode
from lintro.models.core.option_source import OptionProvenance, OptionSource
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.execution_preparation import get_effective_timeout
from lintro.utils.run_options import CONFIG_SELECTORS
from lintro.utils.url_redaction import redact_text


@dataclass(frozen=True)
class ExplainedOption:
    """One effective option of the configured tool.

    Attributes:
        name: Plugin option name.
        value: Value the tool gets, with URLs reduced to scheme and host.
        kind: ``run``, ``rule`` or ``rule-without-native-home`` from the
            plugin's classification, or None for an unclassified key.
        source: Where the value came from.
    """

    name: str
    value: object
    kind: str | None
    source: OptionSource


@dataclass(frozen=True)
class OverriddenOption:
    """A value that was requested but is not what the tool gets.

    Attributes:
        name: Plugin option name.
        value: The requested value, redacted.
        source: Where the request came from.
        overridden_by: The setting that won instead.
    """

    name: str
    value: object
    source: OptionSource
    overridden_by: OptionSource


@dataclass(frozen=True)
class RequestedConfig:
    """A config file an option asks for, not confirmed by a command line.

    Attributes:
        option: The plugin's config selector option.
        value: Its value, redacted.
        source: Where the value came from.
    """

    option: str
    value: object
    source: OptionSource


def redact(value: object) -> object:
    """Reduce every URL inside an option value to scheme and host.

    Args:
        value: Option value, possibly nested.

    Returns:
        The value with mappings (keys included) and sequences walked, and
        each string's URLs shortened as the run's logs show them.
    """
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        # A key can be a URL as well, as in a TOML table keyed by rule source.
        return {redact_text(str(key)): redact(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted((redact(item) for item in value), key=str)
    return value


def _source(
    tool: BaseToolPlugin,
    key: str,
    value: object,
    provenance: OptionProvenance,
) -> OptionSource:
    """Find the source of one applied option.

    Args:
        tool: Configured plugin.
        key: Option name.
        value: Value applied.
        provenance: Sources recorded while configuring.

    Returns:
        The recorded source; the plugin default when nothing set the key.
    """
    recorded = provenance.sources.get(key)
    if recorded is not None:
        return recorded
    defaults = tool.definition.default_options
    if key in defaults and defaults[key] == value:
        return OptionSource(OptionSourceKind.PLUGIN_DEFAULT)
    return OptionSource(
        OptionSourceKind.RUN,
        key="set by the plugin while applying other options",
    )


def _enforce_source(config: LintroConfig, setting: str) -> OptionSource:
    """Name the file and key that set an ``enforce`` value.

    Args:
        config: Loaded configuration.
        setting: The ``enforce`` key.

    Returns:
        The source, crediting the user-level file only when the loader did.
    """
    key = f"enforce.{setting}"
    path = (
        config.global_config_path
        if key in config.global_contributed_keys
        else config.config_path
    )
    if path is None or Path(path).suffix != ".toml":
        return OptionSource(OptionSourceKind.LINTRO_CONFIG, file=path, key=key)
    # [tool.lintro] in pyproject.toml spells the setting at its top level.
    table = config._toml_options or config._discovered_toml_options or {}
    hyphenated = setting.replace("_", "-")
    spelled = setting if setting in table or hyphenated not in table else hyphenated
    return OptionSource(
        OptionSourceKind.PYPROJECT,
        file=path,
        key=f"[tool.lintro] {spelled}",
    )


def _timeout(
    tool: BaseToolPlugin,
    raw: object,
    source: OptionSource,
) -> tuple[object, OptionSource, dict[str, str] | None]:
    """Resolve the timeout a run uses, and diagnose a rejected value.

    Args:
        tool: Configured plugin.
        raw: The applied ``timeout`` option.
        source: Where it came from.

    Returns:
        The finite timeout in force, its source, and a diagnostic when the
        applied value was rejected for the plugin default.
    """
    default = tool.definition.default_timeout
    effective = get_effective_timeout(None, tool.options, default)
    rejected = raw is not None and (
        isinstance(raw, bool)
        or not isinstance(raw, (int, float))
        or not math.isfinite(raw)
        or raw <= 0
    )
    if raw is None:
        # No timeout means the plugin default, as a run resolves it.
        return effective, OptionSource(OptionSourceKind.PLUGIN_DEFAULT), None
    if not rejected:
        return raw, source, None
    finding = {
        "code": str(ValidationCode.INVALID_TYPE),
        "location": source.describe(),
        "message": (
            f"invalid value ({raw!r}): timeout must be a finite number above 0; "
            f"a run uses the plugin default {default:g}s"
        ),
    }
    return effective, OptionSource(OptionSourceKind.PLUGIN_DEFAULT), finding


def explained_options(
    tool: BaseToolPlugin,
    provenance: OptionProvenance,
    config: LintroConfig,
) -> tuple[
    tuple[ExplainedOption, ...],
    tuple[OverriddenOption, ...],
    tuple[dict[str, str], ...],
]:
    """List the options the tool gets, the requests that lost, and rejections.

    Args:
        tool: Configured plugin.
        provenance: Sources recorded while configuring.
        config: Loaded configuration.

    Returns:
        Effective options sorted by name, overridden requests, and
        diagnostics for rejected values.
    """
    name = tool.definition.name
    kinds = getattr(tool.definition, "option_kinds", None) or {}
    enforced = {item.option: item for item in enforced_options(name, config)}
    options: list[ExplainedOption] = []
    overridden: list[OverriddenOption] = []
    findings: list[dict[str, str]] = []
    for key in sorted(set(tool.options) | set(enforced)):
        if key.startswith("_"):
            continue
        value = tool.options.get(key)
        source = _source(tool, key, value, provenance)
        if key == "timeout":
            value, source, finding = _timeout(tool, value, source)
            findings.extend([finding] if finding else [])
        item = enforced.get(key)
        if item is not None:
            winner = _enforce_source(config, item.setting)
            # A request for the same value is not lost, only superseded.
            if source.kind is not OptionSourceKind.PLUGIN_DEFAULT and str(
                value,
            ) != str(item.value):
                overridden.append(OverriddenOption(key, redact(value), source, winner))
            value = int(item.value) if item.value.isdigit() else item.value
            source = winner
        spec = kinds.get(key)
        options.append(
            ExplainedOption(
                name=key,
                value=redact(value),
                kind=str(spec.kind) if spec is not None else None,
                source=source,
            ),
        )
    return tuple(options), tuple(overridden), tuple(findings)


def requested_config(
    tool: BaseToolPlugin,
    provenance: OptionProvenance,
) -> RequestedConfig | None:
    """Report the config file the plugin's selector option asks for.

    Args:
        tool: Configured plugin.
        provenance: Sources recorded while configuring.

    Returns:
        The request, when the selector is set to something other than its
        default; whether the tool loads it is confirmed only by a plan.
    """
    selector = CONFIG_SELECTORS.get(tool.definition.name)
    if selector is None:
        return None
    value = tool.options.get(selector)
    if value in (None, "", []) or value == tool.definition.default_options.get(
        selector,
    ):
        return None
    return RequestedConfig(
        option=selector,
        value=redact(value),
        source=_source(tool, selector, value, provenance),
    )
