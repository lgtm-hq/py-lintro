"""Resolve what ``lintro config explain <tool>`` reports (#3677).

Nothing here re-implements how a run configures a tool. The report is built
by calling the run's own functions in the run's order:

1. ``get_config`` loads the configuration, as ``lintro check`` does.
2. ``get_tools_to_run`` decides whether a default run selects the tool; a
   tool it leaves out goes through the same function as ``--tools <tool>``.
3. ``merge_private_tool_options`` filters ``--tool-options`` as a run does.
4. ``resolve_run_formatting`` and ``auto_install_resolution`` decide the
   run-wide settings the executor passes on.
5. ``configure_tool_for_execution`` builds the configured plugin copy. It is
   handed an :class:`OptionProvenance`, which every layer of that function
   fills in with the source of the value it applied.
6. ``tool_option_diagnostics`` lists the keys the run ignores, with reasons.
7. The plugin's ``plan_check`` builds the command lines from the same code its
   ``check`` runs.

Steps 4 to 7 run inside :func:`read_only_planning`, so explaining a tool runs
no tool and writes no file.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from lintro.cli_utils.config_explain_options import (
    ExplainedOption,
    OverriddenOption,
    RequestedConfig,
    explained_options,
    requested_config,
)
from lintro.config import LintroConfig, get_config
from lintro.enums.action import Action
from lintro.enums.explain_command_status import ExplainCommandStatus
from lintro.enums.native_config_status import NativeConfigStatus
from lintro.enums.tool_name import ToolName
from lintro.enums.validation_code import ValidationCode
from lintro.models.core.check_plan import CheckPlan, NativeConfig, PlannedCommand
from lintro.models.core.option_source import OptionProvenance
from lintro.models.core.python_formatting_decision import PythonFormattingDecision
from lintro.models.core.tool_result import ToolResult
from lintro.plugins.base import BaseToolPlugin
from lintro.tools import tool_manager
from lintro.utils.config import _find_pyproject
from lintro.utils.execution.tool_configuration import (
    PLUGIN_RUNTIME_ERRORS,
    _ordered_tool_keys,
    configure_tool_for_execution,
    get_tools_to_run,
    registered_tool_name,
    resolve_run_formatting,
    tool_option_diagnostics,
)
from lintro.utils.planning import ProbeRefusedError, read_only_planning
from lintro.utils.tool_executor import auto_install_resolution
from lintro.utils.tool_options import merge_private_tool_options, parse_tool_options
from lintro.utils.unified_config import UnifiedConfigManager
from lintro.utils.url_redaction import redact_argv, redact_text

#: Bumped only when a field is removed, renamed or changes meaning. New
#: fields may be added without a bump.
EXPLAIN_SCHEMA_VERSION = 1

#: Code of a ``--tool-options`` key ``lintro check`` drops as reserved.
RESERVED_OPTION_CODE = "reserved_option"


class ExplainError(Exception):
    """The tool or its configuration cannot be explained."""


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
        overridden: Requested values the tool does not get, and what won.
        ignored: Keys the run does not apply, as run diagnostics.
        native_config: The native config the tool loads, as far as confirmed.
        requested_config: The config file a selector option asks for.
        command_status: Whether ``commands`` holds the real argv.
        command_detail: Why not, when it does not.
        commands: Command lines the check runs, URLs redacted.
        notes: Further facts about the plan.
    """

    tool: str
    path: str
    config_file: str | None
    global_config_file: str | None
    pyproject_file: str | None
    selected: bool
    selection_detail: str | None
    options: tuple[ExplainedOption, ...]
    overridden: tuple[OverriddenOption, ...]
    ignored: tuple[Mapping[str, str], ...]
    native_config: NativeConfig
    requested_config: RequestedConfig | None
    command_status: ExplainCommandStatus
    command_detail: str | None
    commands: tuple[PlannedCommand, ...]
    notes: tuple[str, ...]


def _selection(
    name: str,
    config: LintroConfig,
    path: str,
) -> tuple[bool, str | None, set[str], str | None]:
    """Select tools as ``lintro check <path>`` would.

    Args:
        name: Registered tool name.
        config: Loaded configuration.
        path: Scan root.

    Returns:
        Whether a default run selects the tool, why not, the tools the
        explained run selects (the default run's, or ``--tools <name>``'s
        when the default run leaves the tool out), and why
        ``--tools <name>`` skips it too, when it does.

    Raises:
        ExplainError: When ``--tools <name>`` itself is rejected.
    """
    default = get_tools_to_run(
        None,
        Action.CHECK,
        lintro_config=config,
        scan_roots=[path],
    )
    if name in default.to_run:
        return True, None, set(default.to_run), None
    reason = next((s.reason for s in default.skipped if s.name == name), None)
    if reason is None and name in default.not_in_allowlist:
        reason = "not listed in execution.enabled_tools"
    try:
        explicit = get_tools_to_run(
            name,
            Action.CHECK,
            lintro_config=config,
            scan_roots=[path],
        )
    except ValueError as exc:
        raise ExplainError(str(exc)) from exc
    left_out = f"a default run leaves it out ({reason or 'not selected'})"
    if name in explicit.to_run:
        detail = f"{left_out}; explained as `lintro check --tools {name}` runs it"
        return False, detail, set(explicit.to_run), None
    skipped = next((s.reason for s in explicit.skipped if s.name == name), None)
    skip = f"`lintro check --tools {name}` skips it: {skipped or 'not selected'}"
    detail = f"{left_out}, and {skip}"
    return False, detail, {name}, skip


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
    name = tool.definition.name
    try:
        plan = tool.plan_check([path])
    except (ValueError, TypeError, OSError) as exc:
        return ExplainCommandStatus.NOT_RUN, f"the check would fail: {exc}", None
    if plan is None:
        detail = (
            f"lintro does not expose {name}'s command line yet; "
            f"`lintro check --tools {name} --debug` logs it"
        )
        return ExplainCommandStatus.NOT_EXPOSED, detail, None
    if isinstance(plan, ToolResult):
        reason = (
            plan.skip_reason
            or (plan.output or "").strip()
            or "the check would not run the tool"
        )
        return ExplainCommandStatus.NOT_RUN, reason, None
    return ExplainCommandStatus.RESOLVED, None, plan


def _native_config(
    plan: CheckPlan | None,
    status: ExplainCommandStatus,
) -> NativeConfig:
    """Report the native config, confirmed only by a resolved plan.

    Args:
        plan: The plugin's plan, if any.
        status: The command status; ``command.detail`` gives its reason.

    Returns:
        The plan's own entry, or ``unresolved`` with the reason.
    """
    if plan is not None:
        return plan.native_config
    why = "the check would not run the tool"
    if status is ExplainCommandStatus.NOT_EXPOSED:
        why = "the plugin does not expose its command line"
    return NativeConfig(
        NativeConfigStatus.UNRESOLVED,
        detail=(
            f"Lintro built no command line for this run ({why}), so it has "
            "not confirmed which config the tool loads."
        ),
    )


def _redacted_commands(plan: CheckPlan | None) -> tuple[PlannedCommand, ...]:
    """Redact credentials in URLs before the commands are shown.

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
            files=tuple(redact_argv(command.files)),
            cwd=command.cwd,
        )
        for command in plan.commands
    )


def configure_for_planning(
    name: str,
    config: LintroConfig,
    path: str,
    overrides: dict[str, dict[str, object]],
    selected: set[str],
) -> tuple[BaseToolPlugin, OptionProvenance, tuple[str, ...]]:
    """Configure the tool exactly as the executor does, recording sources.

    Args:
        name: Registered tool name.
        config: Loaded configuration.
        path: Path the check runs on.
        overrides: Filtered ``--tool-options``.
        selected: Tools the run selects.

    Returns:
        The configured plugin copy, the sources recorded for it, and notes
        on anything planning could not confirm.

    Raises:
        ExplainError: When the run would reject the configuration, or the
            plugin cannot apply it.
    """
    toml_path = config._toml_path or _find_pyproject()
    auto_install, origin = auto_install_resolution(
        False,
        config.execution.auto_install_deps,
    )
    provenance = OptionProvenance(
        project_path=config.config_path,
        global_path=config.global_config_path,
        toml_path=str(toml_path) if toml_path else None,
        global_keys=frozenset(config.global_contributed_keys),
        auto_install_origin=origin,
    )
    manager = UnifiedConfigManager()
    notes: list[str] = []
    try:
        decision, selected = _formatting_decision(
            name,
            selected,
            path=path,
            manager=manager,
            config=config,
            overrides=overrides,
            notes=notes,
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
            auto_install=auto_install,
            lintro_config=config,
            paths=[path],
            formatting_decision=decision,
            provenance=provenance,
        )
    except (ValueError, TypeError) as exc:
        raise ExplainError(
            f"{name}: the run rejects this configuration: {exc}",
        ) from exc
    except PLUGIN_RUNTIME_ERRORS as exc:
        # The plugin failed while applying its options; a run would report
        # the tool as failed. Explain reports it through its own handler.
        raise ExplainError(
            f"{name}: the plugin could not apply this configuration: "
            f"{type(exc).__name__}: {exc}",
        ) from exc
    return tool, provenance, tuple(notes)


def _formatting_decision(
    name: str,
    selected: set[str],
    *,
    path: str,
    manager: UnifiedConfigManager,
    config: LintroConfig,
    overrides: dict[str, dict[str, object]],
    notes: list[str],
) -> tuple[PythonFormattingDecision | None, set[str]]:
    """Resolve the Ruff/Black decision from cached probes only.

    Args:
        name: Registered tool name.
        selected: Tools the run selects.
        path: Path the check runs on.
        manager: Configuration manager.
        config: Loaded configuration.
        overrides: Filtered ``--tool-options``.
        notes: Receives a note when the decision cannot be confirmed.

    Returns:
        The decision, and the selection to configure with. When a probe the
        decision needs is not cached, Black is left out of that selection so
        configuring Ruff does not probe it either, and the note says so.
    """
    if name != ToolName.RUFF.value:
        return None, selected
    try:
        decision = resolve_run_formatting(
            selected,
            action=Action.CHECK,
            paths=[path],
            config_manager=manager,
            lintro_config=config,
            tool_option_dict=overrides,
            exclude=None,
            include_venv=False,
            incremental=False,
            diff_base=None,
        )
    except ProbeRefusedError as exc:
        notes.append(
            "The Ruff/Black formatting decision is unconfirmed: lintro has no "
            f"cached probe of {', '.join(exc.tools)} and explain runs no tool. "
            "Ruff's format and format_check are shown as configured; a run "
            "where Black passes its probe turns them off. Run `lintro check` "
            "once to cache the probe.",
        )
        return None, selected - {"black"}
    return decision, selected


def _reserved(name: str, dropped: list[str]) -> tuple[dict[str, str], ...]:
    """Report the ``--tool-options`` keys a run drops as reserved.

    Args:
        name: Registered tool name.
        dropped: ``tool:option`` pairs ``merge_private_tool_options`` dropped.

    Returns:
        One diagnostic per pair for this tool.
    """
    aliases = set(_ordered_tool_keys(name))
    return tuple(
        {
            "code": RESERVED_OPTION_CODE,
            "location": f"--tool-options {pair}",
            "message": (
                "reserved for lintro's internal use; lintro check drops it and "
                "warns 'Ignoring reserved internal tool option'"
            ),
        }
        for pair in dropped
        if pair.split(":", 1)[0].lower() in aliases
    )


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
    overrides, dropped = merge_private_tool_options(
        parse_tool_options(tool_options),
        None,
    )
    is_selected, selection_detail, selected, skip = _selection(name, config, path)
    with read_only_planning():
        tool, provenance, notes = configure_for_planning(
            name,
            config,
            path,
            overrides,
            selected,
        )
        # A tool --tools <name> skips gets no command line, as in the run.
        status, detail, plan = (
            (ExplainCommandStatus.NOT_RUN, skip, None)
            if skip is not None
            else _plan(tool, path)
        )
    options, overridden, rejected = explained_options(tool, provenance, config)
    diagnostics = tool_option_diagnostics(config, [name], overrides, explicit=True)
    if plan is not None:
        notes = (
            *notes,
            *plan.notes,
            f"Explain runs no tool, so it has not checked that {name} is "
            "installed and new enough; a run skips it if not.",
        )
    return ExplainReport(
        tool=name,
        path=path,
        config_file=config.config_path,
        global_config_file=config.global_config_path,
        pyproject_file=provenance.toml_path,
        selected=is_selected,
        selection_detail=selection_detail,
        options=options,
        overridden=overridden,
        ignored=(
            *(
                finding
                for finding in diagnostics
                if finding.get("code") != ValidationCode.OVERRIDDEN_OPTION
            ),
            *_reserved(name, dropped),
            *rejected,
        ),
        native_config=_native_config(plan, status),
        requested_config=requested_config(tool, provenance),
        command_status=status,
        command_detail=redact_text(detail) if detail else None,
        commands=_redacted_commands(plan),
        notes=tuple(redact_text(note) for note in notes),
    )
