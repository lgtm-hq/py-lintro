"""``lintro config explain <tool>``: each effective setting and its source.

The report itself is resolved by :mod:`lintro.cli_utils.config_explain`; this
module renders it as text or as the versioned JSON documented in
``docs/configuration.md``.
"""

from __future__ import annotations

import json
import shlex
from enum import Enum
from pathlib import PurePath
from typing import Any

import click

from lintro.cli_utils.config_explain import (
    EXPLAIN_SCHEMA_VERSION,
    ExplainError,
    ExplainReport,
    explain_tool,
)
from lintro.exceptions.errors import ConfigurationError
from lintro.models.core.check_plan import PlannedCommand

#: Above this many file operands the text output collapses them to a count.
_FILES_SHOWN = 5


def _jsonable(value: object) -> Any:
    """Convert an option value into JSON's types.

    Args:
        value: Option value.

    Returns:
        The value, with tuples and sets as lists and other objects as text.
    """
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted(_jsonable(item) for item in value)
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, PurePath):
        return str(value)
    return str(value)


def report_to_json(report: ExplainReport) -> dict[str, Any]:
    """Build the JSON document for a report.

    Args:
        report: The resolved report.

    Returns:
        The document, in the schema of :data:`EXPLAIN_SCHEMA_VERSION`.
    """
    return {
        "schema_version": EXPLAIN_SCHEMA_VERSION,
        "tool": report.tool,
        "path": report.path,
        "config": {
            "file": report.config_file,
            "global_file": report.global_config_file,
            "pyproject": report.pyproject_file,
        },
        "selection": {
            "selected": report.selected,
            "detail": report.selection_detail,
        },
        "options": [
            {
                "name": option.name,
                "value": _jsonable(option.value),
                "kind": option.kind,
                "source": {
                    "kind": str(option.source.kind),
                    "file": option.source.file,
                    "key": option.source.key,
                    "text": option.source.describe(),
                },
            }
            for option in report.options
        ],
        "ignored": [dict(item) for item in report.ignored],
        "native_config": {
            "status": str(report.native_config.status),
            "path": report.native_config.path,
            "detail": report.native_config.detail,
        },
        "command": {
            "status": str(report.command_status),
            "detail": report.command_detail,
            "commands": [
                {
                    "argv": list(command.argv),
                    "files": list(command.files),
                    "cwd": command.cwd,
                }
                for command in report.commands
            ],
            "notes": list(report.notes),
        },
    }


def _shown_argv(command: PlannedCommand) -> str:
    """Render one command line, collapsing a long run of file operands.

    Args:
        command: Planned command.

    Returns:
        The shell-quoted command line.
    """
    argv = list(command.argv)
    files = list(command.files)
    if len(files) > _FILES_SHOWN:
        for start in range(len(argv) - len(files) + 1):
            if argv[start : start + len(files)] == files:
                shown = shlex.join(argv[:start])
                rest = shlex.join(argv[start + len(files) :])
                return " ".join(
                    part for part in (shown, f"<{len(files)} files>", rest) if part
                )
    return shlex.join(argv)


def _text_lines(report: ExplainReport) -> list[str]:
    """Render a report for people.

    Args:
        report: The resolved report.

    Returns:
        The lines to print.
    """
    lines = [
        f"{report.tool}: as `lintro check {report.path}` applies it",
        f"Lintro config: {report.config_file or 'none found (built-in defaults)'}",
    ]
    if report.global_config_file:
        lines.append(f"User config: {report.global_config_file}")
    if report.pyproject_file:
        lines.append(f"[tool.lintro] read from: {report.pyproject_file}")
    if not report.selected:
        lines.append(f"Selection: {report.selection_detail}")
    lines += ["", "Effective options:"]
    for option in report.options:
        kind = f" [{option.kind}]" if option.kind else ""
        lines.append(
            f"  {option.name} = {json.dumps(_jsonable(option.value))}{kind}"
            f"  <- {option.source.describe()}",
        )
    lines += ["", "Ignored keys:"]
    lines += [
        f"  {item.get('location', '')}: {item.get('message', '')}"
        for item in report.ignored
    ] or ["  none"]
    native = report.native_config
    lines += ["", f"Native config: {native.status}"]
    if native.path:
        lines.append(f"  file: {native.path}")
    lines.append(f"  {native.detail}")
    lines += ["", f"Command line: {report.command_status}"]
    if report.command_detail:
        lines.append(f"  {report.command_detail}")
    for command in report.commands:
        lines.append(f"  cwd: {command.cwd}")
        lines.append(f"  {_shown_argv(command)}")
    lines += [f"  note: {note}" for note in report.notes]
    return lines


@click.command("explain")
@click.argument("tool")
@click.option(
    "--path",
    "target",
    type=click.Path(),
    default=".",
    show_default=True,
    help="File or directory the explained check runs on.",
)
@click.option(
    "--tool-options",
    type=str,
    default=None,
    help="Command-line overrides, as `lintro check --tool-options` takes them.",
)
@click.option(
    "--output",
    "output",
    type=click.Choice(["text", "json"], case_sensitive=False),
    default="text",
    show_default=True,
    help="Output format. The JSON schema is in docs/configuration.md.",
)
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    help="Same as --output json.",
)
def config_explain_command(
    tool: str,
    target: str,
    tool_options: str | None,
    output: str,
    json_output: bool,
) -> None:
    """Show each effective setting of TOOL and where it came from.

    Reports the lintro config file in use; every effective option of the
    tool with its value and source (command line, a .lintro-config.yaml key,
    [tool.lintro] in pyproject.toml, or the plugin default); the keys the run
    ignores and why; the native config file the tool loads, or that the tool
    discovers it itself; and the command line the check runs.

    \u000c

    Args:
        tool: Tool to explain.
        target: File or directory the explained check runs on.
        tool_options: Command-line overrides to include.
        output: ``text`` or ``json``.
        json_output: Whether ``--json`` was given.

    Raises:
        SystemExit: With code 1 when the tool or its configuration cannot be
            explained.
    """
    try:
        report = explain_tool(tool, path=target, tool_options=tool_options)
    except (ExplainError, ConfigurationError) as exc:
        click.echo(f"Error: {exc}", err=True)
        raise SystemExit(1) from exc
    if json_output or output.lower() == "json":
        click.echo(json.dumps(report_to_json(report), indent=2))
        return
    click.echo("\n".join(_text_lines(report)))
