"""Resolve declared YAML run options without importing the plugin registry."""

from __future__ import annotations

import inspect
import math
from collections.abc import Mapping
from difflib import get_close_matches
from typing import Any

from lintro.enums.option_kind import OptionKind
from lintro.enums.validation_code import ValidationCode
from lintro.utils.config import _find_pyproject

DEPRECATED_KEYS = {
    "line-length": "line_length",
    "target-python": "target_python",
    "global": "enforce",
}
MAX_TIMEOUT = 24 * 60 * 60

# Keys once accepted under ``tools.<name>`` that no tool ever read. They are
# kept out of plugin options and reported, so a setting cannot look in force.
RETIRED_TOOL_KEYS = frozenset({"config_source"})

# Each plugin's own option that selects its native config file. Only plugins
# that really have one are listed; tests check every entry against the plugin.
CONFIG_SELECTORS = {
    "bandit": "configfile",
    "buf": "config",
    "gitleaks": "config",
    "mypy": "config_file",
    "oxfmt": "config",
    "oxlint": "config",
    "semgrep": "config",
    "spectral": "ruleset",
    "stylelint": "config",
    "svelte-check": "tsconfig",
    "trufflehog": "config",
    "tsc": "project",
    "vale": "config",
    "vue-tsc": "project",
    "yamllint": "config_file",
}


def suggest(name: str, candidates: frozenset[str]) -> str | None:
    """Find a likely correction for a configuration key.

    Args:
        name: Misspelled key.
        candidates: Valid keys.

    Returns:
        Closest recognized spelling, if any.
    """
    matches = get_close_matches(name, sorted(candidates), n=1, cutoff=0.6)
    return matches[0] if matches else None


def _validate_option(
    tool: Any,
    key: str,
    value: object,
    effective: Mapping[str, object],
) -> None:
    """Probe the plugin on an isolated copy before applying YAML.

    Args:
        tool: Plugin template.
        key: Declared run option.
        value: Raw YAML value.
        effective: Retained lower-priority and accepted sibling options.

    Raises:
        ValueError: If the value cannot be used for this run.
    """
    if value is None:
        raise ValueError(f"{key} cannot be null")
    probe = tool.copy_for_execution()
    probe.reset_options()
    probe.set_options(**{**effective, key: value})
    if key == "timeout" and (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 1
        or value > MAX_TIMEOUT
    ):
        raise ValueError("timeout must be between 1 and 86400 seconds")
    if key in {"verbose", "quiet"} and not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean")
    if key == "jobs" and isinstance(value, bool):
        raise ValueError("jobs must be a positive integer")


def _sibling_context(
    tool: Any,
    options: Mapping[str, object],
    effective: Mapping[str, object],
) -> dict[str, object]:
    """Find usable sibling repairs before producing source diagnostics.

    Args:
        tool: Plugin template.
        options: YAML replacements across both tiers, in precedence order.
        effective: Inherited settings including CLI overrides.

    Returns:
        Settings with successful repairs, independent of declaration order.
    """
    eligible = {}
    for key, value in options.items():
        if key not in tool.definition.run_options:
            continue
        try:
            _validate_option(tool, key, value, {})
        except (TypeError, ValueError, OverflowError):
            continue
        eligible[key] = value
    # Do not let inherited values block their own proposed repairs. Aliases and
    # CLI settings without eligible replacements still constrain every probe.
    context = {key: value for key, value in effective.items() if key not in eligible}
    accepted = {}
    for key, value in eligible.items():
        try:
            _validate_option(tool, key, value, context)
        except (TypeError, ValueError, OverflowError):
            continue
        accepted[key] = value
    while True:
        context = {**effective, **accepted}
        rejected = []
        for key, value in accepted.items():
            try:
                _validate_option(tool, key, value, context)
            except (TypeError, ValueError, OverflowError):
                rejected.append(key)
        if not rejected:
            return context
        # Restoring a rejected replacement can invalidate another candidate.
        for key in rejected:
            del accepted[key]


def _known_option(tool: Any, key: str) -> bool:
    """Recognize defaults and explicit parameters such as Oxlint's config.

    Args:
        tool: Plugin providing the option schema.
        key: Undeclared key to classify.

    Returns:
        Whether the plugin advertises this option.
    """
    if key in tool.definition.default_options or key in _option_kinds(tool):
        return True
    parameter = inspect.signature(tool.set_options).parameters.get(key)
    return parameter is not None and parameter.kind in {
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    }


def _option_kinds(tool: Any) -> Mapping[str, Any]:
    """Return a plugin's option classification, empty when it has none.

    Args:
        tool: Registered plugin.

    Returns:
        The plugin's ``option_kinds`` declaration. Values are
        ``lintro.plugins.protocol.OptionSpec``; ``lintro.utils`` sits below
        ``lintro.plugins`` and must not import it.
    """
    return getattr(tool.definition, "option_kinds", None) or {}


def _rule_message(tool: Any, key: str) -> str:
    """Explain that a rule belongs in the tool's own config.

    Args:
        tool: Registered plugin.
        key: Option classified as a rule.

    Returns:
        A message naming the native config files the tool reads.
    """
    name = tool.definition.name
    native = ", ".join(tool.definition.native_configs[:3])
    home = f"{name}'s native config ({native})" if native else f"{name}'s config"
    return (
        f"a rule, not applied from .lintro-config.yaml. Set it in {home}. "
        f"--tool-options {name}:{key}=… and [tool.lintro.{name}] still apply "
        "it for now"
    )


def _ignored_option(tool: Any, key: str) -> tuple[ValidationCode, str, str | None]:
    """Explain a key that cannot be applied from YAML.

    Args:
        tool: Registered plugin.
        key: Undeclared key.

    Returns:
        Diagnostic code, explanation and suggested replacement.
    """
    if key in DEPRECATED_KEYS:
        return (
            ValidationCode.DEPRECATED_OPTION,
            "deprecated option, no longer applied",
            DEPRECATED_KEYS[key],
        )
    name = tool.definition.name
    spec = _option_kinds(tool).get(key)
    if spec is not None and spec.kind is OptionKind.RULE:
        return ValidationCode.IGNORED_OPTION, _rule_message(tool, key), None
    if spec is not None and spec.cli_only:
        return (
            ValidationCode.IGNORED_OPTION,
            # The reason names the remedy: a CLI-only option has no single
            # right place (#3676), e.g. --include-venv rather than a per-tool
            # override that the global flag would overwrite.
            f"not applied from .lintro-config.yaml: {spec.reason}",
            None,
        )
    if _known_option(tool, key):
        return (
            ValidationCode.IGNORED_OPTION,
            f"not applied from .lintro-config.yaml. For rules, use {name}'s native "
            f"config file. For other options, --tool-options {name}:{key}=… "
            f"or [tool.lintro.{name}] still work for now",
            None,
        )
    explicit = {
        parameter
        for parameter in inspect.signature(tool.set_options).parameters
        if _known_option(tool, parameter)
    }
    known = (
        frozenset(tool.definition.default_options)
        | tool.definition.run_options
        | explicit
        | {
            "enabled",
            "auto_install",
            "rule_packs",
        }
    )
    return ValidationCode.UNKNOWN_OPTION, "unknown option", suggest(key, known)


def retired_key_finding(tool: Any, key: str) -> dict[str, str]:
    """Explain a retired ``tools.<name>`` key without applying it.

    The key is never translated into the plugin's own selector: a user who
    sets both keeps the selector exactly as written.

    Args:
        tool: Registered plugin.
        key: Retired key found in the tool's YAML block.

    Returns:
        A ``deprecated_option`` diagnostic naming the plugin's own config
        selector when it has one.
    """
    name = tool.definition.name
    message = (
        f"retired and ignored. It never changed which config file {name} "
        "loads, and lintro no longer reads it."
    )
    selector = CONFIG_SELECTORS.get(name)
    if selector is None:
        message += " Remove this key. Use native config discovery where supported."
    else:
        # Every selector is a classified run option (#3676), so the key it
        # replaces lives under tools.<name> too.
        message += f" To choose a config file, set tools.{name}.{selector}."
    return {
        "code": str(ValidationCode.DEPRECATED_OPTION),
        "location": f"tools.{name}.{key}",
        "message": message,
    }


def is_retired_finding(item: Mapping[str, str]) -> bool:
    """Tell whether a diagnostic reports a retired ``tools.<name>`` key.

    Args:
        item: Diagnostic produced by option resolution.

    Returns:
        True for findings built by :func:`retired_key_finding`.
    """
    location = item.get("location", "")
    return (
        item.get("code") == ValidationCode.DEPRECATED_OPTION
        and location.startswith("tools.")
        and location.rsplit(".", 1)[-1] in RETIRED_TOOL_KEYS
    )


def resolve_run_options(
    tool: Any,
    candidates: Mapping[str, object],
    effective: dict[str, Any],
    *,
    global_options: Mapping[str, object] | None = None,
    project_path: str | None = None,
    global_path: str | None = None,
    cli: Mapping[str, object] | None = None,
    toml_path: str | None = None,
) -> list[dict[str, str]]:
    """Apply valid YAML values around the existing TOML tier.

    Args:
        tool: Registered plugin.
        candidates: Project YAML options.
        effective: TOML options to update in place.
        global_options: User-level YAML options.
        project_path: Project YAML file.
        global_path: Global YAML file.
        cli: Command-line values that supersede configuration notes.
        toml_path: Explicit project TOML source for attribution.

    Returns:
        Source-qualified diagnostics, independent of exit status.
    """
    return _resolve(
        tool,
        candidates,
        effective,
        global_options=global_options,
        project_path=project_path,
        global_path=global_path,
        cli=cli,
        toml_path=toml_path,
    )[0]


def ignored_option_findings(
    tool: Any,
    candidates: Mapping[str, object],
    *,
    global_options: Mapping[str, object] | None = None,
    project_path: str | None = None,
    global_path: str | None = None,
) -> list[dict[str, str]]:
    """Report the keys a tool cannot take from YAML, without probing it.

    Used when probing the declared options failed, so a typo beside the
    option that broke the plugin is still reported.

    Args:
        tool: Registered plugin.
        candidates: Project YAML options.
        global_options: User-level YAML options.
        project_path: Project YAML file.
        global_path: Global YAML file.

    Returns:
        Source-qualified diagnostics for undeclared keys.
    """
    findings = []
    for options, path in (
        (global_options or {}, global_path),
        (candidates, project_path),
    ):
        for key in options:
            if key in tool.definition.run_options:
                continue
            code, message, hint = _ignored_option(tool, key)
            item = {
                "code": str(code),
                "location": f"tools.{tool.definition.name}.{key}",
                "message": f"{message} ({path})" if path else message,
            }
            if hint:
                item["suggestion"] = hint
            findings.append(item)
    return findings


def apply_run_options(
    tool: Any,
    candidates: Mapping[str, object],
    effective: dict[str, Any],
    *,
    global_options: Mapping[str, object] | None = None,
    cli: Mapping[str, object] | None = None,
) -> list[tuple[str, bool]]:
    """Apply valid YAML values as :func:`resolve_run_options` does.

    Args:
        tool: Registered plugin.
        candidates: Project YAML options.
        effective: TOML options to update in place.
        global_options: User-level YAML options.
        cli: Command-line values, applied later by the caller.

    Returns:
        Each key applied, in order, and whether the user-level file supplied
        it. ``lintro config explain`` records these as sources (#3677).
    """
    return _resolve(
        tool,
        candidates,
        effective,
        global_options=global_options,
        cli=cli,
    )[1]


def _resolve(
    tool: Any,
    candidates: Mapping[str, object],
    effective: dict[str, Any],
    *,
    global_options: Mapping[str, object] | None = None,
    project_path: str | None = None,
    global_path: str | None = None,
    cli: Mapping[str, object] | None = None,
    toml_path: str | None = None,
) -> tuple[list[dict[str, str]], list[tuple[str, bool]]]:
    """Apply valid YAML values around the existing TOML tier.

    Args:
        tool: Registered plugin.
        candidates: Project YAML options.
        effective: TOML options to update in place.
        global_options: User-level YAML options.
        project_path: Project YAML file.
        global_path: Global YAML file.
        cli: Command-line values that supersede configuration notes.
        toml_path: Explicit project TOML source for attribution.

    Returns:
        Source-qualified diagnostics, and each applied key with whether the
        user-level file supplied it.
    """
    findings = []
    applied: list[tuple[str, bool]] = []
    name = tool.definition.name
    toml_keys = set(effective)
    toml_path = toml_path or (
        project_path if project_path and project_path.endswith(".toml") else None
    )
    cli = cli or {}
    repairs = {
        **{k: v for k, v in (global_options or {}).items() if k not in toml_keys},
        **candidates,
    }
    context = _sibling_context(
        tool,
        {k: v for k, v in repairs.items() if k not in cli},
        {**effective, **cli},
    )
    for is_global, options, path in (
        (True, global_options or {}, global_path),
        (False, candidates, project_path),
    ):
        for key, value in options.items():
            hint = None
            if key not in tool.definition.run_options:
                code, message, hint = _ignored_option(tool, key)
            else:
                try:
                    _validate_option(tool, key, value, {})
                    shadowed = key in cli or (
                        is_global
                        and (key in toml_keys or (key in candidates and key in context))
                    )
                    if not shadowed:
                        _validate_option(tool, key, value, context)
                except (TypeError, ValueError, OverflowError) as exc:
                    code = ValidationCode.INVALID_TYPE
                    fallback = "the retained settings"
                    if key in toml_keys:
                        fallback = (
                            f"[tool.lintro.{name}] in {toml_path or _find_pyproject()}"
                        )
                    elif key in effective:
                        fallback = str(global_path)
                    fallback = "the command-line override" if key in cli else fallback
                    message = f"invalid value ({exc}), using {fallback}"
                else:
                    if key in cli or (is_global and key in toml_keys):
                        continue
                    effective[key] = value
                    applied.append((key, is_global))
                    if key not in toml_keys:
                        continue
                    code = ValidationCode.OVERRIDDEN_OPTION
                    message = (
                        f"overrides [tool.lintro.{name}] in "
                        f"{toml_path or _find_pyproject()}"
                    )
            item = {
                "code": str(code),
                "location": f"tools.{name}.{key}",
                "message": f"{message} ({path})" if path else message,
            }
            if hint:
                item["suggestion"] = hint
            findings.append(item)
    return findings, applied
