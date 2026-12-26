"""Tool configuration utilities for execution.

This module provides functions for configuring tools before execution
and determining which tools to run.
"""

from __future__ import annotations

import difflib
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from lintro.config.config_loader import get_config, known_config_tool_names
from lintro.enums.action import Action, normalize_action
from lintro.enums.tool_name import ToolName
from lintro.enums.tools_value import ToolsValue
from lintro.enums.validation_code import ValidationCode
from lintro.exceptions.errors import ToolOptionError, ToolSelectionError
from lintro.models.core.option_source import OptionProvenance
from lintro.models.core.python_formatting_decision import PythonFormattingDecision
from lintro.models.core.tool_outcome import (
    NoFiles,
    Skipped,
    ToolOutcome,
    Unavailable,
)
from lintro.models.core.tool_result import ToolResult
from lintro.tools import tool_manager
from lintro.utils.config import load_lintro_tool_config
from lintro.utils.execution_paths import get_execution_cwd
from lintro.utils.file_cache import ToolCache
from lintro.utils.path_filtering import walk_files_with_excludes
from lintro.utils.python_formatting import resolve_python_formatting
from lintro.utils.run_options import (
    ignored_option_findings,
    resolve_run_options,
    retired_key_finding,
    suggest,
)
from lintro.utils.unified_config import UnifiedConfigManager, is_tool_injectable
from lintro.utils.unified_config_manager import _explicit_toml_options
from lintro.utils.url_redaction import redact_text

#: Errors a plugin raises while applying options that are not validation
#: failures (e.g. plugin I/O). A run reports them as that tool's failure, so
#: its probes before the tools execute leave them for it. A command that runs
#: no tool (``config validate``, ``config explain``) reports them itself.
PLUGIN_RUNTIME_ERRORS: tuple[type[Exception], ...] = (
    OSError,
    KeyError,
    RuntimeError,
    AttributeError,
)

if TYPE_CHECKING:
    from lintro.config.lintro_config import LintroConfig
    from lintro.plugins.base import BaseToolPlugin


def _tool_name_lookup_candidates(name: str) -> list[str]:
    """Build hyphen/underscore lookup candidates for a user-supplied tool name.

    Registry keys are inconsistently hyphenated or underscored (e.g.
    ``html_validate`` vs ``astro-check``). Accept either spelling by trying
    both forms, matching :func:`lintro.enums.tool_name.normalize_tool_name`'s
    hyphen→underscore tolerance without breaking hyphen-registered tools.

    Args:
        name: Raw tool name from ``--tools`` (already stripped/lowercased).

    Returns:
        Deduplicated candidate registry keys to try, in preference order.
    """
    candidates: list[str] = [name]
    underscored = name.replace("-", "_")
    if underscored != name:
        candidates.append(underscored)
    hyphenated = name.replace("_", "-")
    if hyphenated != name:
        candidates.append(hyphenated)
    return candidates


def _resolve_registered_tool_name(name: str) -> str | None:
    """Resolve a user-supplied tool name to the registered registry key.

    Args:
        name: Raw tool name from ``--tools`` (already stripped/lowercased).

    Returns:
        The registered tool name if found, otherwise ``None``.
    """
    candidates = _tool_name_lookup_candidates(name=name)
    for candidate in candidates:
        if tool_manager.is_tool_registered(candidate):
            registered = tool_manager.get_tool_names()
            return next((key for key in candidates if key in registered), candidate)
    return None


def registered_tool_name(name: str) -> str | None:
    """Resolve a tool name as ``--tools`` does, either spelling accepted.

    Args:
        name: Tool name as the user typed it.

    Returns:
        The registry key, or None when no tool has that name.
    """
    return _resolve_registered_tool_name(name.strip().lower())


def tool_option_diagnostics(
    config: LintroConfig,
    selected: Collection[str] | None = None,
    overrides: dict[str, dict[str, object]] | None = None,
    *,
    explicit: bool = False,
    toml_options: dict[str, Any] | None = None,
    toml_path: Path | None = None,
    defer_plugin_errors: bool = False,
) -> list[dict[str, str]]:
    """Check all configured tools for validation or a run's selected subset.

    Args:
        config: Loaded configuration with both YAML tiers.
        selected: Registered names selected for execution.
        overrides: Parsed command-line overrides.
        explicit: Whether the user named specific tools on the command line.
        toml_options: Already parsed companion settings, when validating.
        toml_path: Source of already parsed companion settings.
        defer_plugin_errors: Leave a plugin error while probing options to the
            tool's own run, which reports it as that tool's failure. Only a
            run sets this; without it the error is an
            ``option_probe_failed`` finding.

    Returns:
        Structured diagnostics for the run and config validate.
    """
    findings: list[dict[str, str]] = []
    # Two spellings (svelte_check, svelte-check) can name one tool across the
    # tiers; a retired key is reported once per registered tool.
    retired_seen: set[tuple[str, str]] = set()
    if toml_options is None:
        toml_options = (
            config._toml_options
            if config._toml_options is not None
            else config._discovered_toml_options
        )
        toml_path = Path(config._toml_path) if config._toml_path else None
    if selected is not None:
        selected = {_resolve_registered_tool_name(name) or name for name in selected}
    for name, block in config.tools.items():
        registered = _resolve_registered_tool_name(name)
        if not registered:
            if explicit:
                continue
            paths = config._tool_sources.get(name, [])
            if not paths:
                paths = [config.config_path] if config.config_path else []
            for path in paths or [""]:
                item = {
                    "code": "unknown_tool",
                    "location": "tools",
                    "message": (
                        f"unknown tool '{name}'" + (f" ({path})" if path else "")
                    ),
                }
                hint = suggest(name, known_config_tool_names())
                if hint:
                    item["suggestion"] = hint
                findings.append(item)
            continue
        if selected is not None and registered not in selected:
            continue
        if not (block.retired_keys or block.plugin_options or block.global_options):
            continue
        tool = tool_manager.get_tool(registered)
        # Report retired keys before option resolution; the loader has already
        # kept them out of the options a plugin can receive.
        for key in sorted(block.retired_keys):
            if (registered, key) not in retired_seen:
                retired_seen.add((registered, key))
                findings.append(retired_key_finding(tool, key))
        if not block.plugin_options and not block.global_options:
            continue
        source = (
            toml_options
            if toml_options is not None
            else {registered: load_lintro_tool_config(registered)}
        )
        raw_options = _explicit_toml_options(
            source,
            registered,
            is_tool_injectable(registered),
        )
        try:
            findings.extend(
                resolve_run_options(
                    tool=tool,
                    candidates=block.plugin_options,
                    global_options=block.global_options,
                    effective=raw_options,
                    project_path=config.config_path,
                    global_path=config.global_config_path,
                    cli={
                        key: value
                        for alias in _ordered_tool_keys(registered)
                        for key, value in (overrides or {}).get(alias, {}).items()
                    },
                    toml_path=str(toml_path) if toml_path else None,
                ),
            )
        except PLUGIN_RUNTIME_ERRORS as exc:
            # The plugin failed rather than rejecting a value.
            if defer_plugin_errors:
                # The run applies these options again and reports the tool as
                # failed. The error may echo a configured URL, so only its
                # redacted text is logged, never the traceback.
                logger.debug(
                    f"Deferring {registered} option error to its run: "
                    f"{type(exc).__name__}: {redact_text(str(exc))}",
                )
                continue
            # No run follows: the options are unvalidated, which is an error,
            # and a typo beside them must still be reported.
            findings.append(
                {
                    "code": str(ValidationCode.OPTION_PROBE_FAILED),
                    "location": f"tools.{registered}",
                    "message": (
                        f"could not check {registered}'s options: "
                        f"{type(exc).__name__}: {redact_text(str(exc))}"
                    ),
                },
            )
            findings.extend(
                ignored_option_findings(
                    tool,
                    block.plugin_options,
                    global_options=block.global_options,
                    project_path=config.config_path,
                    global_path=config.global_config_path,
                ),
            )
    return findings


def _unknown_tool_error_message(*, name: str, available_names: list[str]) -> str:
    """Build an Unknown-tool error with an optional nearest-match hint.

    Args:
        name: The unresolved user-supplied name.
        available_names: Registered tool names (excluding pytest).

    Returns:
        Error message string for ``ValueError``.
    """
    message = f"Unknown tool '{name}'. Available tools: {available_names}"
    # Prefer matching against both registered names and underscore/hyphen
    # aliases so typos near either spelling still suggest well.
    suggestion_pool: list[str] = list(available_names)
    for registered in available_names:
        underscored = registered.replace("-", "_")
        hyphenated = registered.replace("_", "-")
        if underscored not in suggestion_pool:
            suggestion_pool.append(underscored)
        if hyphenated not in suggestion_pool:
            suggestion_pool.append(hyphenated)
    matches = difflib.get_close_matches(
        name,
        suggestion_pool,
        n=1,
        cutoff=0.6,
    )
    if matches:
        message = f"{message} Did you mean '{matches[0]}'?"
    return message


def _is_advisory_tool(*, name: str) -> bool:
    """Report whether a registered tool is an advisory AI finder.

    Args:
        name: Registered tool name.

    Returns:
        True when the tool declares ``ExecutionClass.ADVISORY``. Tools that
        cannot be resolved are treated as deterministic so selection never
        fails on a lookup problem.
    """
    try:
        return bool(tool_manager.get_tool(name).definition.is_advisory)
    except (AttributeError, KeyError, ValueError):
        return False


def _advisory_tool_error_message(*, name: str) -> str:
    """Build the error shown when an advisory tool is requested from chk/fmt.

    Args:
        name: The registered advisory tool name the user asked for.

    Returns:
        Error message string pointing the user at ``lintro review``.
    """
    return (
        f"Tool '{name}' is an advisory AI finder and does not run under "
        f"'lintro chk' or 'lintro fmt': its findings are nondeterministic, so "
        f"they must not gate deterministic checks or their issue counts. "
        f"Run 'lintro review --advisory-tools {name}' instead."
    )


@dataclass(frozen=True)
class SkippedTool:
    """A tool that was skipped during tool selection."""

    name: str
    reason: str


@dataclass
class ToolsToRunResult:
    """Result of get_tools_to_run() with both active and skipped tools."""

    to_run: list[str] = field(default_factory=list)
    skipped: list[SkippedTool] = field(default_factory=list)
    detected_languages: list[str] = field(default_factory=list)
    scoped_by_detection: bool = False
    not_in_allowlist: list[str] = field(default_factory=list)
    """Tools left out of a default / ``all`` run by a non-empty
    ``execution.enabled_tools``. Not part of ``skipped``: they are summarised
    as a count rather than listed one per row."""


def _apply_conflict_resolution(
    to_run: list[str],
    skipped: list[SkippedTool],
    *,
    ignore_conflicts: bool,
) -> list[str]:
    """Apply execution ordering and conflict resolution to a tool list.

    Mutates *skipped* in place by appending tools removed during
    conflict resolution.

    Args:
        to_run: Candidate tool names.
        skipped: Accumulator for skipped tools (mutated in place).
        ignore_conflicts: Whether to ignore tool conflicts.

    Returns:
        The ordered list of tools to run.
    """
    if not to_run:
        return to_run
    ordered = tool_manager.get_tool_execution_order(
        to_run,
        ignore_conflicts=ignore_conflicts,
    )
    removed = set(to_run) - set(ordered)
    for name in sorted(removed):
        skipped.append(
            SkippedTool(name=name, reason="removed by conflict resolution"),
        )
    return ordered


def _get_disabled_reason(config: LintroConfig, tool_name: str) -> str:
    """Determine why a tool is disabled.

    Args:
        config: Lintro configuration.
        tool_name: Name of the tool.

    Returns:
        Human-readable reason string.
    """
    # Check if excluded by enabled_tools allowlist
    if not config.is_tool_in_enabled_tools(tool_name):
        return "not in enabled_tools"

    # Check tool-level enabled flag
    tool_config = config.get_tool_config(tool_name)
    if not tool_config.enabled:
        return "disabled in config"

    return "disabled"


def _selected_by_default(*, config: LintroConfig, name: str) -> bool:
    """Return whether a default or ``--tools all`` run selects a tool.

    A tool whose definition sets ``default_enabled=False`` is opt-in: it runs
    only when the config explicitly enables it (see
    :meth:`LintroConfig.is_tool_opted_in`) or ``--tools`` names it.

    Args:
        config: Lintro configuration.
        name: Registered tool name.

    Returns:
        True when the tool runs without being named.
    """
    definition = tool_manager.get_tool(name).definition
    if getattr(definition, "default_enabled", True):
        return True
    return config.is_tool_opted_in(name)


def _opt_in_reason(*, name: str) -> str:
    """Name why an opt-in tool did not run and how to enable it.

    Args:
        name: Registered tool name.

    Returns:
        A skip reason the dogfood gate classifies as ``opt_in_disabled``.
    """
    return (
        f"disabled by default (opt-in): set tools.{name}: true in "
        f".lintro-config.yaml or pass --tools {name}"
    )


def _apply_lintro_options(
    *,
    tool: BaseToolPlugin,
    tool_name: str,
    config_manager: UnifiedConfigManager,
    tool_option_dict: Mapping[str, Mapping[str, object]],
    lintro_config: LintroConfig,
    provenance: OptionProvenance | None = None,
) -> tuple[dict[str, object], frozenset[str]]:
    """Apply ``--tool-options`` and the lintro config's options to *tool*.

    Args:
        tool: Per-invocation tool copy to configure.
        tool_name: Name of the tool.
        config_manager: Unified config manager.
        tool_option_dict: Parsed tool options from CLI.
        lintro_config: Loaded lintro configuration.
        provenance: Recorder for where each applied value came from.

    Returns:
        The CLI overrides that were applied and the keys the user passed.
    """
    cli_overrides: dict[str, object] = {}
    for option_key in _ordered_tool_keys(tool_name):
        overrides = tool_option_dict.get(option_key)
        if overrides:
            cli_overrides.update(overrides)
    user_cli = frozenset(cli_overrides)

    tool_cfg = lintro_config.get_tool_config(tool_name)
    if tool_name == ToolName.SEMGREP.value:
        cli_overrides.setdefault(
            "rule_packs",
            tool_cfg.rule_packs,
        )
    config_manager.apply_config_to_tool(
        tool=tool,
        cli_overrides=cli_overrides if cli_overrides else None,
        yaml_options=tool_cfg.plugin_options,
        global_options=tool_cfg.global_options,
        toml_options=(
            lintro_config._toml_options
            if lintro_config._toml_options is not None
            else lintro_config._discovered_toml_options
        ),
        native_line_length=(
            lintro_config._native_line_length
            or lintro_config._discovered_toml_options is not None
        ),
        provenance=provenance,
    )
    return cli_overrides, user_cli


def validate_tool_options(
    *,
    tools_to_run: Sequence[str],
    config_manager: UnifiedConfigManager,
    tool_option_dict: Mapping[str, Mapping[str, object]],
    lintro_config: LintroConfig,
) -> None:
    """Reject invalid lintro tool options before any tool runs.

    Applies each tool's ``--tool-options`` and configured options to a
    throwaway copy, so a bad value is reported as invalid input rather than
    as a tool that crashed. Failures unrelated to the options are left for
    the run itself to report.

    Args:
        tools_to_run: Names of the tools the run will execute.
        config_manager: Unified config manager.
        tool_option_dict: Parsed tool options from CLI.
        lintro_config: Loaded lintro configuration.

    Raises:
        ToolOptionError: A tool's options failed lintro's validation.
    """
    for tool_name in tools_to_run:
        try:
            tool = tool_manager.get_tool(tool_name).copy_for_execution()
            tool.reset_options()
        except (KeyError, OSError, ValueError, RuntimeError, TypeError):
            continue
        try:
            _apply_lintro_options(
                tool=tool,
                tool_name=tool_name,
                config_manager=config_manager,
                tool_option_dict=tool_option_dict,
                lintro_config=lintro_config,
            )
        except (ValueError, TypeError) as exc:
            raise ToolOptionError(
                f"Error: invalid options for {tool_name}: {exc}",
            ) from exc
        except PLUGIN_RUNTIME_ERRORS:
            # Not a validation failure (e.g. plugin I/O): the run applies the
            # options again and reports the tool as failed.
            continue


def configure_tool_for_execution(
    tool: BaseToolPlugin,
    tool_name: str,
    config_manager: UnifiedConfigManager,
    tool_option_dict: dict[str, dict[str, object]],
    exclude: str | None,
    include_venv: bool,
    incremental: bool,
    action: Action,
    selected_tools: set[str],
    auto_install: bool = False,
    lintro_config: LintroConfig | None = None,
    diff_base: str | None = None,
    paths: Sequence[str] | None = None,
    formatting_decision: PythonFormattingDecision | None = None,
    provenance: OptionProvenance | None = None,
) -> BaseToolPlugin:
    """Configure a tool for execution.

    Applies CLI overrides, unified config, and common options.
    This eliminates duplication between parallel and sequential execution paths.

    Configuration is applied to a private per-invocation copy of ``tool``
    rather than to the shared registry singleton, so concurrent logical
    invocations do not clobber one another's option state. The passed-in
    ``tool`` instance is left untouched; callers must execute against the
    returned instance.

    Args:
        tool: The tool plugin instance to configure (used as a template; not
            mutated).
        tool_name: Name of the tool.
        config_manager: Unified config manager.
        tool_option_dict: Parsed tool options from CLI.
        exclude: Exclude patterns (comma-separated).
        include_venv: Whether to include virtual environment directories.
        incremental: Whether to only check changed files.
        action: The action being performed (check/fix).
        selected_tools: Every tool selected for this run, used to
            resolve per-pattern format authority.
        auto_install: Whether to auto-install Node.js deps if missing (global default).
        lintro_config: Optional LintroConfig to reuse; fetched via get_config() if None.
        diff_base: Resolved git base ref for ``--diff`` scanning, or None to scan
            all discovered files.
        paths: Scan targets anchoring the formatting capability probe.
        formatting_decision: Ownership already resolved for the entire invocation.
        provenance: Recorder for where each applied value came from. Only
            ``lintro config explain`` passes one (#3677); it changes nothing
            that is applied.

    Returns:
        The configured per-invocation tool copy to run.
    """
    # Operate on an isolated per-invocation copy so parallel executions do
    # not race on the shared singleton's option state.
    tool = tool.copy_for_execution()

    # Reset accumulated state from prior runs (defensive; the copy already
    # reflects the template's baseline state).
    tool.reset_options()

    if lintro_config is None:
        lintro_config = get_config()
    cli_overrides, user_cli = _apply_lintro_options(
        tool=tool,
        tool_name=tool_name,
        config_manager=config_manager,
        tool_option_dict=tool_option_dict,
        lintro_config=lintro_config,
        provenance=provenance,
    )
    tool_cfg = lintro_config.get_tool_config(tool_name)

    # Set common options
    if exclude:
        exclude_patterns = [p.strip() for p in exclude.split(",")]
        tool.set_options(exclude_patterns=exclude_patterns)

    tool.set_options(include_venv=include_venv)

    # Set incremental mode if enabled
    if incremental:
        tool.set_options(incremental=True)

    # Set git-diff base so discovery restricts to changed files.
    if diff_base:
        tool.set_options(diff_base=diff_base)

    # Resolve per-tool auto_install: per-tool config > global effective > False
    if tool_cfg.auto_install is not None:
        effective_tool_auto_install = tool_cfg.auto_install
    else:
        effective_tool_auto_install = auto_install

    if effective_tool_auto_install:
        tool.set_options(auto_install=True)

    if tool_name == ToolName.RUFF.value and (
        formatting_decision is not None or "black" in selected_tools
    ):
        if formatting_decision is None:
            formatting_decision = resolve_python_formatting(
                selected_tools,
                action=action,
                ruff_options=_ruff_options(
                    config_manager,
                    lintro_config,
                    cli_overrides,
                ),
                cache_root=Path(get_execution_cwd(list(paths or []))),
                strict_missing_tools=lintro_config.execution.strict_missing_tools,
            )
        if formatting_decision is not None:
            tool.set_options(
                format=formatting_decision.ruff_format,
                format_check=formatting_decision.ruff_format_check,
            )

    if provenance is not None:
        _record_run_sources(
            provenance,
            tool,
            # Leaves the YAML wrote, not model defaults: an omitted rule_packs
            # stays the plugin default, an explicit [] keeps its file.
            yaml_keys=frozenset(
                key
                for key in tool_cfg.explicit_keys
                if key == "rule_packs" or getattr(tool_cfg, key) is not None
            ),
            user_cli=user_cli,
            decision=formatting_decision if tool_name == ToolName.RUFF.value else None,
            applied={
                "exclude_patterns": bool(exclude),
                "incremental": incremental,
                "diff_base": bool(diff_base),
                "auto_install": effective_tool_auto_install,
            },
        )
    return tool


def _record_run_sources(
    provenance: OptionProvenance,
    tool: BaseToolPlugin,
    *,
    yaml_keys: frozenset[str],
    user_cli: frozenset[str],
    decision: PythonFormattingDecision | None,
    applied: Mapping[str, bool],
) -> None:
    """Record the values :func:`configure_tool_for_execution` set itself.

    Only settings it actually applied are recorded, so a ``--tool-options``
    value is never credited to a flag the run was not given.

    Args:
        provenance: Recorder ``lintro config explain`` passed in.
        tool: The configured copy.
        yaml_keys: Keys the tool's ``tools.<name>`` block sets to a value.
        user_cli: Option names the user gave with ``--tool-options``.
        decision: The Ruff/Black decision applied to Ruff, if any.
        applied: Each run-level setting, and whether this call applied it.
    """
    name = tool.definition.name
    # Semgrep's rule_packs travels with the CLI overrides but is the
    # tools.semgrep.rule_packs key unless the user named it on the command line.
    if "rule_packs" in provenance.sources and "rule_packs" not in user_cli:
        if "rule_packs" in yaml_keys:
            provenance.record_yaml(name, "rule_packs")
        else:
            del provenance.sources["rule_packs"]
    flags = {
        "exclude_patterns": "--exclude",
        "incremental": "--incremental",
        "diff_base": "--diff",
    }
    for key, flag in flags.items():
        if applied.get(key):
            provenance.record_run(key, flag)
    given = tool.options.get("include_venv") is True
    provenance.record_run(
        "include_venv",
        "--include-venv" if given else "--include-venv not given",
    )
    if applied.get("auto_install"):
        if "auto_install" in yaml_keys:
            provenance.record_yaml(name, "auto_install")
        else:
            provenance.record_run(
                "auto_install",
                provenance.auto_install_origin or "the run's auto-install setting",
            )
    if decision is not None:
        detail = f"Ruff/Black formatting decision: {decision.reason}"
        provenance.record_run("format", detail)
        provenance.record_run("format_check", detail)


def _blocked_black_can_fail_run(
    decision: PythonFormattingDecision | None,
    *,
    fail_unchecked: bool,
) -> bool:
    """Tell whether Black's blocked result could fail the run.

    Args:
        decision: Ruff/Black ownership resolved for the run, if any.
        fail_unchecked: Whether a run in which no tool could run fails.

    Returns:
        True when Black is missing or too old and that is a strict failure, or
        counts toward the no-tool-could-run rule. Whether Black had files then
        decides if the result is reported.
    """
    if decision is None or decision.run_black or decision.black_result is None:
        return False
    result = decision.black_result
    if result.unavailable and not result.success:
        return True
    if not fail_unchecked:
        return False
    match result.outcome.execution:
        case Unavailable() | Skipped(could_not_start=True):
            return True
    return False


def _ruff_options(
    config_manager: UnifiedConfigManager,
    lintro_config: LintroConfig,
    cli: dict[str, object] | None = None,
) -> dict[str, Any]:
    """Return the explicit Ruff options in force, as execution resolves them.

    Ownership between Ruff and Black is decided from the same validated
    precedence the run applies: ``--tool-options``, project YAML, TOML, then
    global YAML. Reading TOML alone dropped ``tools.ruff.format`` and
    ``format_check`` whenever Black was selected (#3676).

    Args:
        config_manager: Ordinary discovery configuration.
        lintro_config: Loaded configuration, with the explicit TOML snapshot
            when one was selected.
        cli: ``--tool-options`` values for Ruff.

    Returns:
        Explicitly set Ruff options for formatting ownership.
    """
    toml = (
        lintro_config._toml_options.get("ruff", {})
        if lintro_config._toml_options is not None
        else config_manager.get_tool_config("ruff").lintro_tool_config
    )
    options: dict[str, Any] = dict(toml) if isinstance(toml, dict) else {}
    block = lintro_config.get_tool_config("ruff")
    cli = cli or {}
    if block.plugin_options or block.global_options:
        try:
            resolve_run_options(
                tool_manager.get_tool("ruff"),
                candidates=block.plugin_options,
                effective=options,
                global_options=block.global_options,
                cli=cli,
            )
        except PLUGIN_RUNTIME_ERRORS as exc:
            # Ruff's own run applies these options again and reports the
            # failure as Ruff's; ownership falls back to the other sources.
            # Only the redacted text is logged, never the traceback.
            logger.debug(
                "Deferring ruff option error to its run: "
                f"{type(exc).__name__}: {redact_text(str(exc))}",
            )
    return {**options, **cli}


def resolve_run_formatting(
    selected_tools: Collection[str],
    *,
    action: Action,
    paths: Sequence[str],
    config_manager: UnifiedConfigManager,
    lintro_config: LintroConfig,
    tool_option_dict: dict[str, dict[str, object]] | None = None,
    **configure: Any,
) -> PythonFormattingDecision | None:
    """Resolve Ruff/Black ownership for a run and scope Black's blocked result.

    Ownership is resolved before any file discovery, so a blocked Black
    result is built for every run selecting Ruff and Black. Every other tool
    reports "no files" before its version gate, and neither strict mode (#3371)
    nor the no-tool-could-run rule (#3859) may fail on a tool that had nothing
    to check, so where either applies, a missing or outdated Black is reported
    only when Black had files.

    Args:
        selected_tools: Tools selected for this run.
        action: Executed check or format action.
        paths: Scan targets of the run.
        config_manager: Configuration source for Ruff options and Black.
        lintro_config: Loaded configuration, including the strict policy.
        tool_option_dict: ``--tool-options`` overrides, keyed by tool.
        **configure: Remaining :func:`configure_tool_for_execution` arguments
            the run configures its tools with (``exclude``, ``include_venv``,
            ``incremental``, ``diff_base``).

    Returns:
        The decision, or None when Ruff and Black are not both selected.
    """
    options = tool_option_dict or {}
    decision = resolve_python_formatting(
        selected_tools,
        action=action,
        ruff_options=_ruff_options(
            config_manager,
            lintro_config,
            options.get("ruff", {}),
        ),
        cache_root=Path(get_execution_cwd(list(paths))),
        strict_missing_tools=lintro_config.execution.strict_missing_tools,
    )
    if decision is None or not _blocked_black_can_fail_run(
        decision,
        fail_unchecked=lintro_config.execution.fail_if_no_tool_could_run is True,
    ):
        return decision
    # Scoping runs before any tool executes, so nothing it raises may escape:
    # that would abort the other tools. A failure keeps the blocked result,
    # treating Black as having files ("no files" would be a silent pass), and
    # names the failure on Black's row.
    try:
        black = configure_tool_for_execution(
            tool=tool_manager.get_tool("black"),
            tool_name="black",
            config_manager=config_manager,
            tool_option_dict=options,
            action=action,
            selected_tools=set(selected_tools),
            lintro_config=lintro_config,
            paths=paths,
            formatting_decision=decision,
            **{
                "exclude": None,
                "include_venv": False,
                "incremental": False,
                **configure,
            },
        )
    except Exception as exc:
        # Black's own configuration is bad: report it on Black's row, as the
        # per-tool path would, without dropping the blocked result.
        logger.opt(exception=exc).debug("Could not configure black for scoping")
        return _with_scoping_failure(decision, exc, stage="configuration")
    try:
        has_files = bool(_discover_black_files(black, paths))
    except Exception as exc:
        logger.opt(exception=exc).warning(
            f"Could not discover black's files; keeping its result: {exc}",
        )
        # Black is treated as having files, so the blocked result stands; say
        # on Black's own row why the no-files exemption was not applied.
        return _with_scoping_failure(decision, exc, stage="file discovery")
    if has_files:
        return decision
    suffixes = [p.removeprefix("*") for p in black.definition.file_patterns]
    kinds = "/".join(s for s in suffixes if s.startswith(".")) or "Python"
    no_files = ToolResult.from_outcome(
        ToolOutcome(execution=NoFiles()),
        name=black.definition.name,
        output=f"No {kinds} files found to check.",
    )
    return replace(decision, black_result=no_files)


def _with_scoping_failure(
    decision: PythonFormattingDecision,
    exc: Exception,
    *,
    stage: str,
) -> PythonFormattingDecision:
    """Add a failure from scoping Black to Black's blocked result.

    The blocked result stands (Black is treated as having files); the failure
    is added to its output, in the text the per-tool path reports a crash with,
    and to an unavailable result's reason, which is what the summary row and
    JSON ``unavailable_reason`` show.

    Args:
        decision: Decision whose Black result is missing or outdated.
        exc: Error raised while configuring Black or discovering its files.
        stage: What failed, as it reads in the reason (for example
            ``"file discovery"``).

    Returns:
        The decision, with the failure appended to Black's output and reason.
    """
    result = decision.black_result
    if result is None:
        return decision
    error = f"Tool execution failed: {type(exc).__name__}: {exc}"
    output = f"{result.output}\n{error}" if result.output else error
    fields: dict[str, Any] = {"output": output}
    if result.unavailable_reason is not None:
        # One line: the reason fills a table cell and a JSON string.
        message = " ".join(f"{type(exc).__name__}: {exc}".split())
        fields["unavailable_reason"] = (
            f"{result.unavailable_reason}; {stage} failed ({message})"
        )
    return replace(decision, black_result=replace(result, **fields))


def _discover_black_files(black: BaseToolPlugin, paths: Sequence[str]) -> list[str]:
    """Find the files Black would check, without touching its incremental cache.

    Args:
        black: Black plugin configured for this run.
        paths: Scan targets of the run.

    Returns:
        The files Black's own discovery would hand it.
    """
    diff_base = black.options.get("diff_base")
    files = walk_files_with_excludes(
        paths=list(paths),
        file_patterns=list(black.definition.file_patterns),
        exclude_patterns=list(black.exclude_patterns),
        include_venv=black.include_venv,
        diff_base=diff_base if isinstance(diff_base, str) else None,
    )
    if files and black.options.get("incremental"):
        # Read, never write: Black does not run, so its cache must not
        # record these files as checked.
        files = ToolCache.load(black.definition.name).get_changed_files(files)
    return files


def get_tool_display_name(tool_name: str) -> str:
    """Get the canonical display name for a tool.

    Args:
        tool_name: The tool name (case-insensitive).

    Returns:
        The canonical display name for the tool.
    """
    return tool_name.lower()


def get_tool_lookup_keys(tool_name: str) -> set[str]:
    """Get all possible lookup keys for a tool in tool_option_dict.

    Args:
        tool_name: The canonical display name for the tool.

    Returns:
        Set of lowercase keys to check in tool_option_dict.
    """
    return set(_tool_name_lookup_candidates(tool_name.lower()))


def _ordered_tool_keys(tool_name: str) -> list[str]:
    """Get all possible lookup keys for a tool in tool_option_dict.

    Args:
        tool_name: The canonical display name for the tool.

    Returns:
        Lowercase keys in merge order, with the registered spelling last.
    """
    name = _resolve_registered_tool_name(tool_name.lower()) or tool_name.lower()
    return _tool_name_lookup_candidates(name)[::-1]


def _normalize_scan_roots(
    *,
    scan_roots: Sequence[str | Path] | None,
) -> list[Path]:
    """Resolve chk/fmt scan targets to directories used for language detection.

    Args:
        scan_roots: Files or directories from chk/fmt. ``None`` or empty
            falls back to the current working directory. Files use their
            parent directory.

    Returns:
        Deduplicated resolved directory paths, preserving first-seen order.
    """
    candidates: list[Path] = []
    if scan_roots:
        for raw in scan_roots:
            path = Path(raw).resolve()
            candidates.append(path.parent if path.is_file() else path)
    if not candidates:
        candidates.append(Path.cwd().resolve())
    seen: set[Path] = set()
    unique: list[Path] = []
    for path in candidates:
        if path in seen:
            continue
        seen.add(path)
        unique.append(path)
    return unique


def _mapped_language_tool_names(
    *,
    language_map: dict[str, list[str]],
) -> set[str]:
    """Collect hyphen/underscore aliases for every language-mapped tool.

    Args:
        language_map: Manifest ``language_map`` (language → tool names).

    Returns:
        Lowercase registry keys and aliases covered by the language map.
    """
    names: set[str] = set()
    for tool_list in language_map.values():
        for name in tool_list:
            names.update(_tool_name_lookup_candidates(name=name.lower()))
    return names


def _unmapped_native_config_names(
    *,
    roots: list[Path],
    mapped_names: set[str],
) -> set[str]:
    """Include unmapped tools when a native config file exists at a scan root.

    Language-mapped tools stay gated on detection. Tools the map does not
    cover (for example commitlint) still run on a no-config first run when
    their native config is present, instead of vanishing silently.

    Args:
        roots: Directories already used for language detection.
        mapped_names: Tool names (and aliases) present in the language map.

    Returns:
        Lowercase registry keys and aliases to add to the scoped set.
    """
    extra: set[str] = set()
    for name in tool_manager.get_tool_names():
        candidates = _tool_name_lookup_candidates(name=name.lower())
        if name.lower() == ToolName.PYTEST.value.lower():
            continue
        if any(candidate in mapped_names for candidate in candidates):
            continue
        if _is_advisory_tool(name=name):
            continue
        try:
            tool = tool_manager.get_tool(name)
        except (KeyError, ValueError):
            continue
        native_configs = tool.definition.native_configs
        if not native_configs:
            continue
        if any(
            any((root / config_name).exists() for config_name in native_configs)
            for root in roots
        ):
            extra.update(candidates)
    return extra


def _detection_scoped_tool_names(
    *,
    scan_roots: Sequence[str | Path] | None = None,
) -> tuple[list[str], set[str]]:
    """Compute the language-scoped toolset for a no-config first run.

    Detects the languages present in *scan_roots* (default: cwd) and
    resolves them to the union of recommended tool names via the manifest
    registry's language map. Security tools are always included. Unmapped
    tools with a native config at a scan root are included as well.

    Args:
        scan_roots: Files or directories passed to chk/fmt. ``None`` uses
            the current working directory.

    Returns:
        Tuple of ``(detected_languages, scoped_tool_names)`` where
        ``detected_languages`` is the sorted list of detected language
        identifiers and ``scoped_tool_names`` is the lowercase set of tool
        names applicable to those languages.
    """
    from lintro.tools.core.tool_registry import ManifestRegistry
    from lintro.utils.project_detection import detect_project_languages

    roots = _normalize_scan_roots(scan_roots=scan_roots)
    languages: set[str] = set()
    for root in roots:
        languages.update(detect_project_languages(root=root))
    detected_languages = sorted(languages)
    registry = ManifestRegistry.load()
    scoped_tools = registry.tools_for_languages(detected_languages)
    scoped_names: set[str] = set()
    for tool in scoped_tools:
        scoped_names.update(
            _tool_name_lookup_candidates(name=tool.name.lower()),
        )
    scoped_names.update(
        _unmapped_native_config_names(
            roots=roots,
            mapped_names=_mapped_language_tool_names(
                language_map=registry.language_map,
            ),
        ),
    )
    return detected_languages, scoped_names


def format_detection_notice(
    detected_languages: list[str],
    to_run: list[str],
) -> str:
    """Build the informational line for a language-scoped no-config run.

    Groups the selected tools by the detected language they belong to so the
    user sees, e.g., ``(python: bandit, black, mypy, ruff)``.

    Args:
        detected_languages: Languages detected in the project.
        to_run: Tool names selected for execution.

    Returns:
        A single-line notice pointing the user at ``lintro init``.
    """
    from lintro.tools.core.tool_registry import ManifestRegistry

    registry = ManifestRegistry.load()
    language_map = registry.language_map
    security_names = {
        candidate
        for name in language_map.get("security", [])
        for candidate in _tool_name_lookup_candidates(name=name.lower())
    }
    run_aliases: dict[str, str] = {}
    for name in to_run:
        for candidate in _tool_name_lookup_candidates(name=name.lower()):
            run_aliases[candidate] = name

    groups: list[str] = []
    seen: set[str] = set()
    for lang in detected_languages:
        mapped = language_map.get(lang.lower(), [])
        lang_tools: list[str] = []
        for mapped_name in mapped:
            for candidate in _tool_name_lookup_candidates(name=mapped_name.lower()):
                registered = run_aliases.get(candidate)
                if registered is not None and registered not in seen:
                    lang_tools.append(registered)
                    seen.add(registered)
                    break
        lang_tools.sort()
        if lang_tools:
            groups.append(f"{lang}: {', '.join(lang_tools)}")

    remaining = sorted(name for name in to_run if name not in seen)
    if remaining:
        if all(
            any(
                candidate in security_names
                for candidate in _tool_name_lookup_candidates(name=name.lower())
            )
            for name in remaining
        ):
            leftover_label = "security"
        else:
            leftover_label = "other"
        groups.append(f"{leftover_label}: {', '.join(remaining)}")

    detail = "; ".join(groups) if groups else "none"
    return (
        f"No config found — using detected toolset ({detail}). "
        "Run 'lintro init' to customize."
    )


def get_tools_to_run(
    tools: str | ToolsValue | None,
    action: str | Action,
    *,
    ignore_conflicts: bool = False,
    lintro_config: LintroConfig | None = None,
    scan_roots: Sequence[str | Path] | None = None,
) -> ToolsToRunResult:
    """Get the list of tools to run based on the tools string and action.

    ``execution.enabled_tools`` filters default / ``all`` runs only. An
    explicit ``--tools`` list bypasses that allowlist so named tools still
    run; per-tool ``tools.<name>.enabled: false`` continues to apply.

    A no-config default run (``tools`` is None, no config file, and no
    ``tools:`` / ``execution.enabled_tools`` selection from any tier, including
    the user-level global config) is additionally scoped to languages detected
    in *scan_roots* (default: the current working directory). Files use their
    parent directory; multiple roots are unioned. Explicit ``--tools all``
    and any configured project keep the full registry. Tools that are not
    in the language map (for example commitlint) are still selected when
    their native config file is present at a scan root.

    Args:
        tools: Comma-separated tool names, "all", or None.
        action: "check", "fmt", or "test".
        ignore_conflicts: If True, skip conflict checking between tools.
        lintro_config: Optional config override; uses global config when omitted.
        scan_roots: Files or directories to detect languages from. ``None``
            uses ``Path.cwd()``.

    Returns:
        ToolsToRunResult with tools to run and skipped tools with reasons.

    Raises:
        ToolSelectionError: If the selection itself is invalid: an unknown,
            advisory or wrong-verb tool name (a ``ValueError`` subclass).
        ValueError: If pytest is not registered for the test action.
    """
    action = normalize_action(action)
    if action == Action.TEST:
        # Test action only supports pytest
        if tools and tools.lower() != "pytest":
            raise ToolSelectionError(
                (
                    "Only 'pytest' is supported for the test action; "
                    "run 'lintro test' without --tools or "
                    "use '--tools pytest'"
                ),
            )
        # Use tool_manager to trigger discovery before checking registration
        if not tool_manager.is_tool_registered("pytest"):
            raise ValueError("pytest tool is not available")
        # Explicit --tools pytest bypasses execution.enabled_tools; default
        # runs (tools is None) still apply the allowlist. Per-tool
        # tools.pytest.enabled: false always applies.
        config = lintro_config or get_config()
        if tools is None:
            if not config.is_tool_enabled("pytest"):
                reason = _get_disabled_reason(config, "pytest")
                return ToolsToRunResult(
                    skipped=[SkippedTool(name="pytest", reason=reason)],
                )
        elif not config.get_tool_config("pytest").enabled:
            return ToolsToRunResult(
                skipped=[
                    SkippedTool(
                        name="pytest",
                        reason="disabled in config",
                    ),
                ],
            )
        return ToolsToRunResult(to_run=["pytest"])

    # Get lintro config for enabled/disabled tool checking
    config = lintro_config or get_config()

    is_explicit_all = tools == ToolsValue.ALL or (
        isinstance(tools, str) and tools.lower() == "all"
    )

    if tools is None or is_explicit_all:
        # Get all available tools for the action
        if action == Action.FIX:
            available_tools = tool_manager.get_fix_tools()
        else:  # check
            available_tools = tool_manager.get_check_tools()

        # On a no-config default run (``tools`` is None, no config file, and no
        # tool selection from any tier), scope the toolset to languages present
        # in the project. Explicit ``--tools all`` and any configured project
        # keep the full behavior.
        #
        # The gate keys on *tool-selecting* config, not on file presence: a
        # user-level global config that only sets ``ai:`` or ``enforce:`` (or
        # an empty one) must not silently expand a default run to the whole
        # registry, while ``tools:`` or ``execution.enabled_tools`` from either
        # tier is a deliberate selection that does (#1235).
        detected_languages: list[str] = []
        scoped_names: set[str] | None = None
        scoped_by_detection = False
        if (
            tools is None
            and config.config_path is None
            and not config.tools
            and config.execution.enabled_tools is None
        ):
            detected_languages, scoped_names = _detection_scoped_tool_names(
                scan_roots=scan_roots,
            )
            scoped_by_detection = True

        to_run: list[str] = []
        skipped: list[SkippedTool] = []
        not_in_allowlist: list[str] = []
        for name in available_tools:
            if name.lower() == "pytest":
                continue
            # Advisory AI finders belong to 'lintro review'. Excluded silently
            # (not reported as skipped) because they were never part of this
            # verb's tool set (#1308).
            if _is_advisory_tool(name=name):
                continue
            # Silently drop tools that do not apply to detected languages.
            if scoped_names is not None and name.lower() not in scoped_names:
                continue
            # Outside a non-empty allowlist: counted, not listed row by row.
            if not config.is_tool_in_enabled_tools(name):
                not_in_allowlist.append(name)
                continue
            if not config.is_tool_enabled(name):
                reason = _get_disabled_reason(config, name)
                skipped.append(SkippedTool(name=name, reason=reason))
            elif not _selected_by_default(config=config, name=name):
                skipped.append(
                    SkippedTool(name=name, reason=_opt_in_reason(name=name)),
                )
            else:
                to_run.append(name)

        to_run = _apply_conflict_resolution(
            to_run,
            skipped,
            ignore_conflicts=ignore_conflicts,
        )

        return ToolsToRunResult(
            to_run=to_run,
            skipped=skipped,
            detected_languages=detected_languages,
            scoped_by_detection=scoped_by_detection,
            not_in_allowlist=not_in_allowlist,
        )

    # Parse specific tools (accept hyphen or underscore spellings)
    tool_names: list[str] = [name.strip().lower() for name in tools.split(",")]
    to_run = []
    skipped = []

    for raw_name in tool_names:
        # Reject pytest for check/fmt actions (either spelling)
        if raw_name.replace("-", "_") == ToolName.PYTEST.value.lower():
            raise ToolSelectionError(
                "pytest tool is not available for check/fmt actions. "
                "Use 'lintro test' instead.",
            )
        # Resolve hyphen↔underscore aliases to the registered registry key
        resolved_name = _resolve_registered_tool_name(name=raw_name)
        if resolved_name is None:
            available_names = [
                n for n in tool_manager.get_tool_names() if n.lower() != "pytest"
            ]
            raise ToolSelectionError(
                _unknown_tool_error_message(
                    name=raw_name,
                    available_names=available_names,
                ),
            )
        # Advisory AI finders are never runnable from chk/fmt, even when named
        # explicitly: point the user at 'lintro review' instead of silently
        # dropping the tool they asked for (#1308).
        if _is_advisory_tool(name=resolved_name):
            raise ToolSelectionError(_advisory_tool_error_message(name=resolved_name))
        # Explicit --tools bypasses execution.enabled_tools (that allowlist
        # scopes default / --tools all runs only). Still honor per-tool
        # tools.<name>.enabled: false.
        tool_config = config.get_tool_config(resolved_name)
        if not tool_config.enabled:
            skipped.append(
                SkippedTool(name=resolved_name, reason="disabled in config"),
            )
            continue
        # Verify the tool supports the requested action
        if action == Action.FIX:
            tool_instance = tool_manager.get_tool(resolved_name)
            if not tool_instance.definition.can_fix:
                raise ToolSelectionError(
                    f"Tool '{resolved_name}' does not support formatting",
                )
        to_run.append(resolved_name)

    to_run = _apply_conflict_resolution(
        to_run,
        skipped,
        ignore_conflicts=ignore_conflicts,
    )

    return ToolsToRunResult(to_run=to_run, skipped=skipped)
