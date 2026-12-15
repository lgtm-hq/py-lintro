"""Resolve what ``lintro config explain <tool>`` reports (#3677).

Nothing here re-implements how a run configures a tool. The report is built
by calling the run's own functions in the run's order:

1. ``get_config`` loads the configuration, as ``lintro check`` does.
2. ``get_tools_to_run`` decides whether a default run selects the tool and
   which other tools run beside it (Ruff's formatting depends on Black).
3. ``resolve_run_formatting`` and ``resolve_auto_install`` decide the run-wide
   settings the executor passes on.
4. ``configure_tool_for_execution`` builds the configured plugin copy. It is
   handed an :class:`OptionProvenance`, which every layer of that function
   fills in with the source of the value it applied.
5. ``tool_option_diagnostics`` lists the keys the run ignores, with reasons.
6. The plugin's ``plan_check`` builds the command lines from the same code its
   ``check`` runs.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from lintro.config import LintroConfig, get_config
from lintro.enums.action import Action
from lintro.enums.explain_command_status import ExplainCommandStatus
from lintro.enums.native_config_status import NativeConfigStatus
from lintro.enums.option_source_kind import OptionSourceKind
from lintro.enums.tool_name import ToolName
from lintro.enums.validation_code import ValidationCode
from lintro.models.core.check_plan import (
    CheckPlan,
    NativeConfig,
    PlannedCommand,
    tool_discovery,
)
from lintro.models.core.option_source import OptionProvenance, OptionSource
from lintro.models.core.tool_result import ToolResult
from lintro.plugins.base import BaseToolPlugin
from lintro.tools import tool_manager
from lintro.utils.config import _find_pyproject
from lintro.utils.execution.tool_configuration import (
    configure_tool_for_execution,
    get_tools_to_run,
    registered_tool_name,
    resolve_run_formatting,
    tool_option_diagnostics,
)
from lintro.utils.run_options import CONFIG_SELECTORS
from lintro.utils.tool_executor import resolve_auto_install
from lintro.utils.tool_options import parse_tool_options
from lintro.utils.unified_config import UnifiedConfigManager
from lintro.utils.url_redaction import display_url, redact_argv

#: Bumped only when a field is removed, renamed or changes meaning. New
#: fields may be added without a bump.
EXPLAIN_SCHEMA_VERSION = 1


class ExplainError(Exception):
    """The tool or its configuration cannot be explained."""


@dataclass(frozen=True)
class ExplainedOption:
    """One effective option of the configured tool.

    Attributes:
        name: Plugin option name.
        value: Value in force, with URLs reduced to scheme and host.
        kind: ``run``, ``rule`` or ``rule-without-native-home`` from the
            plugin's classification, or None for an unclassified key.
        source: Where the value came from.
    """

    name: str
    value: object
    kind: str | None
    source: OptionSource


@dataclass(frozen=True)
class ExplainReport:
    """Everything ``lintro config explain`` prints.

    Attributes:
        tool: Registered tool name.
        path: The path the explained check runs on.
        config_file: The project lintro config file selected, if any.
        global_config_file: The user-level ``.lintro-config.yaml``, if loaded.
        pyproject_file: The ``pyproject.toml`` whose ``[tool.lintro]`` tables
            still apply, if one is found.
        selected: Whether a default ``lintro check`` run selects the tool.
        selection_detail: Why not, when it does not.
        options: Effective options, sorted by name.
        ignored: Keys the run does not apply, as run diagnostics.
        native_config: The native config the tool loads.
        command_status: Whether ``commands`` holds the real argv.
        command_detail: Why not, when it does not.
        commands: Command lines the check runs, URLs redacted.
        notes: Further facts from the plugin's plan.
    """

    tool: str
    path: str
    config_file: str | None
    global_config_file: str | None
    pyproject_file: str | None
    selected: bool
    selection_detail: str | None
    options: tuple[ExplainedOption, ...]
    ignored: tuple[Mapping[str, str], ...]
    native_config: NativeConfig
    command_status: ExplainCommandStatus
    command_detail: str | None
    commands: tuple[PlannedCommand, ...]
    notes: tuple[str, ...]


def _redact(value: object) -> object:
    """Reduce URLs in an option value to scheme and host.

    Args:
        value: Option value.

    Returns:
        The value with every URL string shortened, as the run's logs show it.
    """
    if isinstance(value, str):
        return display_url(value)
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    return value


def _selection(
    name: str,
    config: LintroConfig,
    path: str,
) -> tuple[bool, str | None, set[str]]:
    """Decide whether a default ``lintro check <path>`` run selects the tool.

    Args:
        name: Registered tool name.
        config: Loaded configuration.
        path: Scan root.

    Returns:
        Whether it is selected, why not, and the tools selected beside it.
        A tool a default run leaves out is explained as ``--tools <name>``
        would run it.
    """
    result = get_tools_to_run(
        None,
        Action.CHECK,
        lintro_config=config,
        scan_roots=[path],
    )
    selected = set(result.to_run)
    if name in selected:
        return True, None, selected
    reason = next((s.reason for s in result.skipped if s.name == name), None)
    if reason is None and name in result.not_in_allowlist:
        reason = "not listed in execution.enabled_tools"
    detail = (
        f"a default run leaves it out ({reason or 'not selected'}); explained "
        f"as `lintro check --tools {name}` would run it"
    )
    return False, detail, selected | {name}


def _option_source(
    tool: BaseToolPlugin,
    key: str,
    value: object,
    provenance: OptionProvenance,
) -> OptionSource:
    """Find the source of one effective option.

    Args:
        tool: Configured plugin.
        key: Option name.
        value: Value in force.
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


def _options(
    tool: BaseToolPlugin,
    provenance: OptionProvenance,
) -> tuple[ExplainedOption, ...]:
    """List the configured plugin's effective options with their sources.

    Args:
        tool: Configured plugin.
        provenance: Sources recorded while configuring.

    Returns:
        One entry per public option, sorted by name.
    """
    kinds = getattr(tool.definition, "option_kinds", None) or {}
    explained = []
    for key in sorted(tool.options):
        if key.startswith("_"):
            continue
        value = tool.options[key]
        spec = kinds.get(key)
        explained.append(
            ExplainedOption(
                name=key,
                value=_redact(value),
                kind=str(spec.kind) if spec is not None else None,
                source=_option_source(tool, key, value, provenance),
            ),
        )
    return tuple(explained)


def _selector_native_config(tool: BaseToolPlugin) -> NativeConfig:
    """Describe the native config for a plugin that exposes no plan.

    Args:
        tool: Configured plugin.

    Returns:
        ``selected`` when the plugin's config selector option is set to a
        file; otherwise ``tool-discovery``. Nothing else is claimed.
    """
    name = tool.definition.name
    selector = CONFIG_SELECTORS.get(name)
    if selector is not None:
        value = tool.options.get(selector)
        default = tool.definition.default_options.get(selector)
        if isinstance(value, str) and value and value != default:
            return NativeConfig(
                NativeConfigStatus.SELECTED,
                path=display_url(value),
                detail=f"Set by the {name} {selector} option.",
            )
    return tool_discovery(name)


def _plan(
    tool: BaseToolPlugin,
    path: str,
) -> tuple[ExplainCommandStatus, str | None, CheckPlan | None]:
    """Ask the plugin for the commands its check would run.

    Args:
        tool: Configured plugin.
        path: Path the check runs on.

    Returns:
        The status, why there is no plan when there is none, and the plan.
    """
    try:
        plan = tool.plan_check([path])
    except (ValueError, TypeError, FileNotFoundError) as exc:
        return ExplainCommandStatus.NOT_RUN, f"the check would fail: {exc}", None
    if plan is None:
        detail = (
            f"lintro does not expose {tool.definition.name}'s command line yet; "
            f"`lintro check --tools {tool.definition.name} --debug` logs it"
        )
        return ExplainCommandStatus.NOT_EXPOSED, detail, None
    if isinstance(plan, ToolResult):
        reason = (plan.output or "").strip() or "the check would not run the tool"
        return ExplainCommandStatus.NOT_RUN, reason, None
    return ExplainCommandStatus.RESOLVED, None, plan


def _redacted_commands(plan: CheckPlan | None) -> tuple[PlannedCommand, ...]:
    """Redact credentials in rule URLs before the commands are shown.

    Args:
        plan: The plugin's plan, if any.

    Returns:
        The commands with every URL argument reduced to scheme and host.
    """
    if plan is None:
        return ()
    return tuple(
        PlannedCommand(
            argv=tuple(redact_argv(command.argv)),
            files=command.files,
            cwd=command.cwd,
        )
        for command in plan.commands
    )


def _configure(
    name: str,
    config: LintroConfig,
    path: str,
    overrides: dict[str, dict[str, object]],
    selected: set[str],
) -> tuple[BaseToolPlugin, OptionProvenance]:
    """Configure the tool exactly as the executor does, recording sources.

    Args:
        name: Registered tool name.
        config: Loaded configuration.
        path: Path the check runs on.
        overrides: Parsed ``--tool-options``.
        selected: Tools the run selects.

    Returns:
        The configured plugin copy and the sources recorded for it.

    Raises:
        ExplainError: When the run would reject the configuration.
    """
    toml_path = config._toml_path or _find_pyproject()
    provenance = OptionProvenance(
        project_path=config.config_path,
        global_path=config.global_config_path,
        toml_path=str(toml_path) if toml_path else None,
    )
    manager = UnifiedConfigManager()
    run_settings: dict[str, object] = {
        "exclude": None,
        "include_venv": False,
        "incremental": False,
        "diff_base": None,
    }
    try:
        decision = (
            resolve_run_formatting(
                selected,
                action=Action.CHECK,
                paths=[path],
                config_manager=manager,
                lintro_config=config,
                tool_option_dict=overrides,
                **run_settings,
            )
            if name == ToolName.RUFF.value
            else None
        )
        tool = configure_tool_for_execution(
            tool=tool_manager.get_tool(name),
            tool_name=name,
            config_manager=manager,
            tool_option_dict=overrides,
            exclude=None,
            include_venv=False,
            incremental=False,
            action=Action.CHECK,
            selected_tools=selected,
            auto_install=resolve_auto_install(
                False,
                config.execution.auto_install_deps,
            ),
            lintro_config=config,
            paths=[path],
            formatting_decision=decision,
            provenance=provenance,
        )
    except (ValueError, TypeError) as exc:
        raise ExplainError(
            f"{name}: the run rejects this configuration: {exc}",
        ) from exc
    return tool, provenance


def explain_tool(
    tool_name: str,
    *,
    path: str = ".",
    tool_options: str | None = None,
) -> ExplainReport:
    """Explain the configuration a ``lintro check`` run applies to one tool.

    Args:
        tool_name: Tool to explain; either spelling of a hyphenated name.
        path: File or directory the check runs on.
        tool_options: ``--tool-options`` as ``lintro check`` takes it.

    Returns:
        The report.

    Raises:
        ExplainError: For an unknown tool or a path that does not exist.
    """
    name = registered_tool_name(tool_name)
    if name is None:
        raise ExplainError(f"unknown tool '{tool_name}'")
    if not Path(path).exists():
        raise ExplainError(f"path does not exist: {path}")
    config = get_config(reload=True)
    overrides = parse_tool_options(tool_options)
    is_selected, selection_detail, selected = _selection(name, config, path)
    tool, provenance = _configure(name, config, path, overrides, selected)
    ignored = tuple(
        finding
        for finding in tool_option_diagnostics(config, [name], overrides, explicit=True)
        if finding.get("code") != ValidationCode.OVERRIDDEN_OPTION
    )
    status, detail, plan = _plan(tool, path)
    return ExplainReport(
        tool=name,
        path=path,
        config_file=config.config_path,
        global_config_file=config.global_config_path,
        pyproject_file=provenance.toml_path,
        selected=is_selected,
        selection_detail=selection_detail,
        options=_options(tool, provenance),
        ignored=ignored,
        native_config=(
            plan.native_config if plan is not None else _selector_native_config(tool)
        ),
        command_status=status,
        command_detail=detail,
        commands=_redacted_commands(plan),
        notes=plan.notes if plan is not None else (),
    )
