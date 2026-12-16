"""The command lines a check will run, built by the plugin itself (#3677).

A plugin that implements ``plan_check`` returns a :class:`CheckPlan` from the
same code its ``check`` uses to build argv, so ``lintro config explain`` shows
exactly what a run would execute instead of a parallel reconstruction.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from lintro.enums.native_config_status import NativeConfigStatus


@dataclass(frozen=True)
class PlannedCommand:
    """One subprocess the check runs.

    Attributes:
        argv: The full command line, file operands included.
        files: The file operands inside ``argv``, relative to ``cwd``.
        cwd: Directory the command runs from.
    """

    argv: tuple[str, ...]
    files: tuple[str, ...]
    cwd: str | None


@dataclass(frozen=True)
class GeneratedConfig:
    """A config file a run writes from ``defaults.<tool>`` before it starts.

    Planning never writes it. The command line holds ``placeholder`` where a
    run passes the file's path; writing ``content`` to a file whose name ends
    in ``suffix`` and putting that path in place of the placeholder replays
    the run's command.

    Attributes:
        tool: Tool the config is for.
        placeholder: The argv entry that stands for the file.
        suffix: File name suffix the tool requires.
        content: The exact content a run writes.
    """

    tool: str
    placeholder: str
    suffix: str
    content: str


@dataclass(frozen=True)
class NativeConfig:
    """The native config file the tool will load, as far as lintro knows.

    Attributes:
        status: How the file is chosen.
        path: The file, only when ``status`` names one lintro passes to the
            tool. Never set for ``tool-discovery``, ``unresolved`` or
            ``generated``.
        detail: One sentence on what decided it.
        generated: For ``generated``, the config a run writes and passes.
    """

    status: NativeConfigStatus
    path: str | None = None
    detail: str = ""
    generated: GeneratedConfig | None = None


TOOL_DISCOVERY_DETAIL = (
    "{tool} finds its own config file, possibly a different one per file; "
    "lintro has not resolved which one it loads."
)


def tool_discovery(tool: str, extra: str = "") -> NativeConfig:
    """Say that the tool discovers its own config.

    Args:
        tool: Tool name.
        extra: Further sentence to append, if any.

    Returns:
        A ``tool-discovery`` entry with no path.
    """
    detail = TOOL_DISCOVERY_DETAIL.format(tool=tool)
    return NativeConfig(
        NativeConfigStatus.TOOL_DISCOVERY,
        detail=f"{detail} {extra}".strip(),
    )


@dataclass(frozen=True)
class CheckPlan:
    """Everything a check would execute for one set of paths.

    Attributes:
        commands: The subprocesses, in the order the check runs them; one
            per batch when the files are split across several invocations.
        native_config: The native config the tool loads.
        notes: Facts about the run that argv alone does not show.
    """

    commands: tuple[PlannedCommand, ...]
    native_config: NativeConfig
    notes: tuple[str, ...] = field(default=())
