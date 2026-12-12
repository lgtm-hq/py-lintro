"""One line length per Python tool execution (#3068).

``enforce.line_length`` is injected as ``--line-length`` for Ruff and Black,
and wins over every other source. This module resolves the value a tool was
actually given, so that companion passes (Black's E501 supplement) use the
same number, merges option-based flags per setting rather than all or
nothing, and builds the note shown when ``enforce`` overrides a different
native value.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from lintro.models.core.tool_result import ToolResult
from lintro.utils.config import load_tool_config_from_pyproject
from lintro.utils.tool_metadata import ToolNote, with_tool_notes

if TYPE_CHECKING:
    from lintro.config.lintro_config import LintroConfig


class _ToolDefinitionLike(Protocol):
    """The part of a tool definition this module reads."""

    @property
    def name(self) -> str:
        """Return the tool name."""
        ...


class LineLengthTool(Protocol):
    """The part of a Ruff or Black plugin this module reads."""

    options: dict[str, Any]

    @property
    def definition(self) -> _ToolDefinitionLike:
        """Return the tool definition."""
        ...

    def _get_lintro_config(self) -> LintroConfig:
        """Return the run's Lintro configuration."""
        ...

    def _get_enforced_settings(self) -> dict[str, object]:
        """Return the enforced settings."""
        ...


#: Summary shown in the Notes column when ``enforce`` overrides a native value.
LINE_LENGTH_CONFLICT_SUMMARY: str = "enforce.line_length overrides native"


@dataclass(frozen=True)
class ResolvedLineLength:
    """The line length a tool runs with, and where it came from.

    Attributes:
        value: Maximum line length.
        source: Human-readable origin of ``value``.
    """

    value: int
    source: str


def native_line_length(tool_name: str) -> int | None:
    """Read ``line-length`` from the tool's ``[tool.<name>]`` pyproject table.

    Args:
        tool_name: Tool whose native table to read (``black`` or ``ruff``).

    Returns:
        The native line length, or None when the table does not set one.
    """
    native = load_tool_config_from_pyproject(tool_name)
    for key in ("line-length", "line_length"):
        value = native.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def _enforce_source(lintro_config: LintroConfig) -> str:
    """Name the file that set ``enforce.line_length``.

    Args:
        lintro_config: The run's Lintro configuration.

    Returns:
        ``enforce.line_length`` qualified by the config file that set it.
    """
    path = (
        lintro_config.global_config_path
        if "enforce.line_length" in lintro_config.global_contributed_keys
        else lintro_config.config_path
    )
    if path:
        return f"enforce.line_length in {Path(path).name}"
    return "enforce.line_length"


def resolve_line_length(
    tool: LineLengthTool,
    *,
    default: int,
) -> ResolvedLineLength:
    """Resolve the one line length a tool's passes must share.

    Precedence: ``enforce.line_length``, then the tool's ``line_length``
    option, then ``[tool.<name>] line-length``, then ``default``.

    Args:
        tool: The tool plugin about to run.
        default: The tool's built-in line length.

    Returns:
        The resolved value and its source.
    """
    lintro_config = tool._get_lintro_config()
    enforced = lintro_config.enforce.line_length
    if enforced is not None:
        return ResolvedLineLength(enforced, _enforce_source(lintro_config))
    option = tool.options.get("line_length")
    if option is not None and not isinstance(option, bool):
        return ResolvedLineLength(int(str(option)), "line_length option")
    name = tool.definition.name
    native = native_line_length(name)
    if native is not None:
        return ResolvedLineLength(native, f"[tool.{name}] line-length")
    return ResolvedLineLength(default, f"{name} default")


def unenforced_option_args(tool: LineLengthTool) -> list[str]:
    """Return option-based flags for the settings ``enforce`` leaves unset.

    ``enforce`` arguments come from ``_build_config_args``; options fill in
    each remaining setting on its own, so enforcing one setting never drops
    the option value of the other.

    Args:
        tool: The Ruff or Black plugin.

    Returns:
        ``--line-length`` and ``--target-version`` arguments from options.
    """
    enforced = tool._get_enforced_settings()
    args: list[str] = []
    if tool.options.get("line_length") and "line_length" not in enforced:
        args.extend(["--line-length", str(tool.options["line_length"])])
    if tool.options.get("target_version") and "target_python" not in enforced:
        args.extend(["--target-version", str(tool.options["target_version"])])
    return args


def line_length_conflict_note(tool: LineLengthTool) -> ToolNote | None:
    """Describe ``enforce.line_length`` overriding a different native value.

    Args:
        tool: The tool plugin that ran.

    Returns:
        A note naming both values and their sources, or None when they agree
        or one of them is unset.
    """
    lintro_config = tool._get_lintro_config()
    enforced = lintro_config.enforce.line_length
    name = tool.definition.name
    native = native_line_length(name)
    if enforced is None or native is None or native == enforced:
        return None
    return ToolNote(
        summary=LINE_LENGTH_CONFLICT_SUMMARY,
        message=(
            f"{name} used line length {enforced} from "
            f"{_enforce_source(lintro_config)}; it overrides line-length "
            f"{native} in [tool.{name}] of pyproject.toml"
        ),
    )


def with_line_length_conflict_note(
    tool: LineLengthTool,
    result: ToolResult,
) -> ToolResult:
    """Attach the line-length conflict note to a tool's final result.

    Called once on the result a ``check`` or ``fix`` call returns, never per
    pass, so the note appears once per tool.

    Args:
        tool: The tool plugin that produced ``result``.
        result: The tool's final result.

    Returns:
        ``result`` with the note added, or unchanged when there is no
        conflict or the tool did not run.
    """
    if result.skipped or result.unavailable:
        return result
    note = line_length_conflict_note(tool)
    if note is None:
        return result
    return replace(result, metadata=with_tool_notes(result.metadata, [note]))
