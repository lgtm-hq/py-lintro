"""Resolve declared YAML run options without importing the plugin registry."""

from __future__ import annotations

import inspect
import math
from typing import Any

from lintro.enums.validation_code import ValidationCode


def _validate_option(tool: Any, key: str, value: object) -> None:
    """Probe the plugin on an isolated copy before applying YAML.

    Args:
        tool: Plugin template.
        key: Declared run option.
        value: Raw YAML value.

    Raises:
        ValueError: If the value cannot be used for this run.
    """
    if value is None:
        raise ValueError(f"{key} cannot be null")
    probe = tool.copy_for_execution()
    probe.reset_options()
    probe.set_options(**{key: value})
    if key == "timeout" and (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError("timeout must be a positive finite number")
    if key in {"verbose", "quiet"} and not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean")
    if key == "jobs" and isinstance(value, bool):
        raise ValueError("jobs must be a positive integer")


def _known_option(tool: Any, key: str) -> bool:
    """Recognize defaults and explicit parameters such as Oxlint's config.

    Args:
        tool: Plugin providing the option schema.
        key: Undeclared key to classify.

    Returns:
        Whether the plugin advertises this option.
    """
    if key in tool.definition.default_options:
        return True
    parameter = inspect.signature(tool.set_options).parameters.get(key)
    return parameter is not None and parameter.kind in {
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    }


def resolve_run_options(
    tool: Any,
    candidates: dict[str, object],
    effective: dict[str, Any],
) -> list[dict[str, str]]:
    """Overlay validated run options, collecting non-blocking diagnostics.

    Args:
        tool: Plugin template or clean execution copy.
        candidates: YAML options excluding structural fields.
        effective: Lower-priority settings to update in place.

    Returns:
        Findings suitable for both validation and run output.
    """
    findings = []
    name = tool.definition.name
    source = f"[tool.lintro.{name}]"
    for key, value in candidates.items():
        location = f"tools.{name}.{key}"
        if key not in tool.definition.run_options:
            if _known_option(tool, key):
                code = ValidationCode.IGNORED_OPTION
                message = (
                    f"not applied from .lintro-config.yaml. Use {name}'s native "
                    f"config for rules. For other options use {source} "
                    "or --tool-options"
                )
            else:
                code = ValidationCode.UNKNOWN_OPTION
                message = "unknown option"
        else:
            try:
                _validate_option(tool, key, value)
            except (TypeError, ValueError, OverflowError) as exc:
                effective.pop(key, None)
                code = ValidationCode.INVALID_TYPE
                message = f"invalid value ({exc}), using the default"
            else:
                conflict = key in effective
                effective[key] = value
                if not conflict:
                    continue
                code = ValidationCode.OVERRIDDEN_OPTION
                message = f".lintro-config.yaml overrides {source} in pyproject.toml"
        findings.append({"code": code, "location": location, "message": message})
    return findings
