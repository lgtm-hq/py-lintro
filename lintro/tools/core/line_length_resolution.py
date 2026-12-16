"""One line length per Python tool execution (#3068).

``enforce.line_length`` is injected as ``--line-length`` for Ruff and Black,
and wins over every other source. This module resolves the explicit value a
tool was given, so that companion passes (Black's E501 supplement) use the
same number, merges option-based flags per setting rather than all or
nothing, and builds the note shown when ``enforce`` overrides a different
native value.

When neither ``enforce`` nor the tool option supplies a value, nothing is
resolved: the tools and the supplement read their own configuration.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from loguru import logger

from lintro.models.core.tool_result import ToolResult
from lintro.utils.config import _find_pyproject, load_tool_config_from_pyproject
from lintro.utils.config_priority import INHERITED_LINE_LENGTH_OPTION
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
    """A line length and where it came from.

    Attributes:
        value: Maximum line length.
        source: Human-readable origin of ``value``.
    """

    value: int
    source: str


#: Ruff's standalone config files, in Ruff's precedence order. Both win over
#: ``[tool.ruff]`` in a ``pyproject.toml`` in the same directory.
RUFF_STANDALONE_CONFIGS: tuple[str, ...] = (".ruff.toml", "ruff.toml")


def _line_length_value(table: dict[str, Any]) -> int | None:
    """Return the integer ``line-length`` from a config table.

    Args:
        table: A ``[tool.<name>]`` table or a standalone Ruff config.

    Returns:
        The line length, or None when the table does not set one.
    """
    for key in ("line-length", "line_length"):
        value = table.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def _read_toml(path: Path) -> dict[str, Any]:
    """Load a TOML file, or an empty table when it cannot be read.

    Args:
        path: TOML file to read.

    Returns:
        The parsed table, or {} on a read or parse error.
    """
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as e:
        logger.debug(f"Could not read {path} for line-length: {e}")
        return {}


def _ruff_native_line_length(config_dir: Path) -> ResolvedLineLength | None:
    """Read ``line-length`` from the Ruff config Ruff itself would pick.

    In one directory Ruff prefers ``.ruff.toml``, then ``ruff.toml``, then
    ``[tool.ruff]`` in ``pyproject.toml``. A standalone file that exists
    wins even when it sets no ``line-length``.

    Args:
        config_dir: Directory of the ``pyproject.toml`` lintro loads.

    Returns:
        The value and the file it came from, or None when unset.
    """
    for name in RUFF_STANDALONE_CONFIGS:
        path = config_dir / name
        if path.is_file():
            value = _line_length_value(_read_toml(path))
            return None if value is None else ResolvedLineLength(value, name)
    value = _line_length_value(load_tool_config_from_pyproject("ruff"))
    if value is None:
        return None
    return ResolvedLineLength(value, "[tool.ruff] of pyproject.toml")


def native_line_length(tool_name: str) -> ResolvedLineLength | None:
    """Read the tool's own ``line-length`` next to the loaded ``pyproject.toml``.

    Black reads ``[tool.black]``. Ruff also reads ``.ruff.toml`` and
    ``ruff.toml`` in the same directory, with Ruff's precedence. Nested
    configs below the working directory, which the tools discover from the
    target files, are not read.

    Args:
        tool_name: Tool whose native config to read (``black`` or ``ruff``).

    Returns:
        The native line length and its file, or None when unset.
    """
    if tool_name == "ruff":
        pyproject = _find_pyproject()
        config_dir = pyproject.parent if pyproject else Path.cwd()
        return _ruff_native_line_length(config_dir)
    value = _line_length_value(load_tool_config_from_pyproject(tool_name))
    if value is None:
        return None
    return ResolvedLineLength(value, f"[tool.{tool_name}] of pyproject.toml")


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


def resolve_line_length(tool: LineLengthTool) -> ResolvedLineLength | None:
    """Resolve the explicit line length a tool's passes must share.

    Precedence: ``enforce.line_length``, then the tool's ``line_length``
    option. With neither, return None so that every pass reads the tool's own
    configuration, exactly as before #3068.

    Args:
        tool: The tool plugin about to run.

    Returns:
        The resolved value and its source, or None when nothing supplies one.
    """
    lintro_config = tool._get_lintro_config()
    enforced = lintro_config.enforce.line_length
    if enforced is not None:
        return ResolvedLineLength(enforced, _enforce_source(lintro_config))
    option = tool.options.get("line_length")
    if option is not None and not isinstance(option, bool):
        return ResolvedLineLength(int(str(option)), "line_length option")
    return None


def inherited_line_length(tool: LineLengthTool) -> int | None:
    """Return a ``line_length`` option that only the native config supplied.

    Config loading fills the option from the tool's own ``[tool.<name>]`` in
    the working directory's ``pyproject.toml`` when nothing else sets it. That
    is not a request made to lintro: the tool reads the same file itself, so it
    must not override a nested project's configuration (#3079).

    Args:
        tool: The tool plugin about to run.

    Returns:
        The inherited value, or None when ``enforce`` or an explicit option
        sets the length, or nothing does.
    """
    if tool._get_lintro_config().enforce.line_length is not None:
        return None
    option = tool.options.get("line_length")
    if option is None or isinstance(option, bool):
        return None
    return int(str(option)) if tool.options.get(INHERITED_LINE_LENGTH_OPTION) else None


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
    if enforced is None or native is None or native.value == enforced:
        return None
    return ToolNote(
        summary=LINE_LENGTH_CONFLICT_SUMMARY,
        message=(
            f"{name} used line length {enforced} from "
            f"{_enforce_source(lintro_config)}; it overrides line-length "
            f"{native.value} in {native.source}"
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
