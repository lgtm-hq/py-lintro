"""``lintro config explain <tool>``: each effective setting and its source.

The report itself is resolved by :mod:`lintro.cli_utils.config_explain`; this
module renders it as text or as the versioned JSON documented in
``docs/configuration.md``. Every string it prints, and every log line written
while it runs, has its URLs reduced to scheme and host first: a value lintro
rejected can still carry credentials.
"""

from __future__ import annotations

import json
import math
import shlex
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from enum import Enum
from pathlib import PurePath
from typing import Any

import click
from loguru import logger

from lintro.cli_utils.config_explain import (
    EXPLAIN_SCHEMA_VERSION,
    ExplainError,
    ExplainReport,
    explain_tool,
)
from lintro.exceptions.errors import ConfigurationError
from lintro.models.core.check_plan import PlannedCommand
from lintro.models.core.option_source import OptionSource
from lintro.utils.url_redaction import display_url, is_url, redact_text

#: Above this many file operands the text output collapses them to a count.
_FILES_SHOWN = 5


def _jsonable(value: object) -> Any:
    """Convert a value into strict JSON's types, with URLs redacted.

    Args:
        value: Option value or report field.

    Returns:
        The value with tuples and sets as lists, other objects as text, and
        non-finite floats as text, which strict JSON cannot hold.
    """
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        # A value that is one URL is shortened whole, whatever it contains.
        whole = is_url(value) and not any(char.isspace() for char in value)
        return display_url(value) if whole else redact_text(value)
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, Mapping):
        return {redact_text(str(key)): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_jsonable(item) for item in value), key=str)
    if isinstance(value, PurePath):
        return redact_text(str(value))
    return redact_text(str(value))


def _source(source: OptionSource) -> dict[str, Any]:
    """Render an option source.

    Args:
        source: The source.

    Returns:
        Its JSON object.
    """
    return {
        "kind": str(source.kind),
        "file": source.file,
        "key": source.key,
        "text": source.describe(),
    }


def report_to_json(report: ExplainReport) -> dict[str, Any]:
    """Build the JSON document for a report.

    Args:
        report: The resolved report.

    Returns:
        The document, in the schema of :data:`EXPLAIN_SCHEMA_VERSION`, with
        every string's URLs redacted. The generated config's content is
        redacted too; ``generated.redacted`` says when that changed it, so
        it cannot be replayed as shown.
    """
    native = report.native_config
    generated = native.generated
    requested = report.requested_config
    document: dict[str, Any] = _jsonable(
        {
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
                    "value": option.value,
                    "kind": option.kind,
                    "source": _source(option.source),
                }
                for option in report.options
            ],
            "overridden": [
                {
                    "name": item.name,
                    "value": item.value,
                    "source": _source(item.source),
                    "overridden_by": _source(item.overridden_by),
                }
                for item in report.overridden
            ],
            "ignored": [dict(item) for item in report.ignored],
            "native_config": {
                "status": str(native.status),
                "path": native.path,
                "detail": native.detail,
                "requested": (
                    {
                        "option": requested.option,
                        "value": requested.value,
                        "source": _source(requested.source),
                    }
                    if requested is not None
                    else None
                ),
                "generated": (
                    {"placeholder": generated.placeholder, "suffix": generated.suffix}
                    if generated is not None
                    else None
                ),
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
        },
    )
    if generated is not None:
        content, redacted = _generated_content(generated.content)
        document["native_config"]["generated"]["content"] = content
        document["native_config"]["generated"]["redacted"] = redacted
    return document


def _generated_content(content: str) -> tuple[str, bool]:
    """Redact URLs in a generated config, and say whether any were found.

    Args:
        content: The config a run would write.

    Returns:
        The content to show, and whether redaction changed it, in which case
        it cannot be replayed as shown.
    """
    shown = redact_text(content)
    return shown, shown != content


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


def _option_lines(report: ExplainReport) -> list[str]:
    """Render the effective and overridden options.

    Args:
        report: The resolved report.

    Returns:
        The lines to print.
    """
    lines = ["", "Effective options:"]
    for option in report.options:
        kind = f" [{option.kind}]" if option.kind else ""
        value = json.dumps(_jsonable(option.value), allow_nan=False)
        lines.append(f"  {option.name} = {value}{kind}  <- {option.source.describe()}")
    if report.overridden:
        lines += ["", "Overridden requests:"]
        lines += [
            f"  {item.name} = {json.dumps(_jsonable(item.value), allow_nan=False)} "
            f"({item.source.describe()}), overridden by "
            f"{item.overridden_by.describe()}"
            for item in report.overridden
        ]
    lines += ["", "Ignored keys:"]
    lines += [
        f"  {item.get('location', '')}: {item.get('message', '')}"
        for item in report.ignored
    ] or ["  none"]
    return lines


def _native_lines(report: ExplainReport) -> list[str]:
    """Render the native config section.

    Args:
        report: The resolved report.

    Returns:
        The lines to print.
    """
    native = report.native_config
    lines = ["", f"Native config: {native.status}"]
    if native.path:
        lines.append(f"  file: {native.path}")
    lines.append(f"  {native.detail}")
    requested = report.requested_config
    if requested is not None:
        lines.append(
            (
                f"  requested by {requested.option} = "
                f"{json.dumps(_jsonable(requested.value), allow_nan=False)} "
                f"({requested.source.describe()}); not confirmed by a command line"
                if native.status == "unresolved"
                else f"  requested by {requested.option} "
                f"({requested.source.describe()})"
            ),
        )
    if native.generated is not None:
        lines.append(
            f"  a run writes this to a temporary *{native.generated.suffix} file "
            f"and passes its path where the command shows "
            f"{native.generated.placeholder}:",
        )
        content, redacted = _generated_content(native.generated.content)
        lines += [f"    {line}" for line in content.splitlines()]
        if redacted:
            lines.append(
                f"  URLs in this content are shortened, so it cannot be replayed "
                f"as shown; the full values are in defaults.{native.generated.tool}.",
            )
    return lines


def _text_lines(report: ExplainReport) -> list[str]:
    """Render a report for people.

    Args:
        report: The resolved report.

    Returns:
        The lines to print, with URLs redacted.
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
    lines += _option_lines(report)
    lines += _native_lines(report)
    lines = [redact_text(line) for line in lines]
    tail = ["", f"Command line: {report.command_status}"]
    if report.command_detail:
        tail.append(f"  {report.command_detail}")
    for command in report.commands:
        tail.append(f"  cwd: {command.cwd}")
        tail.append(f"  {_shown_argv(command)}")
    tail += [f"  note: {note}" for note in report.notes]
    return lines + [redact_text(line) for line in tail]


def _scrub_record(record: Any) -> None:
    """Reduce the URLs in a log record's message.

    Args:
        record: Loguru record, changed in place.
    """
    record["message"] = redact_text(record["message"])


def _set_patcher(patcher: Callable[[Any], None] | None) -> None:
    """Install a Loguru patcher, or remove it when None.

    ``logger.configure(patcher=None)`` leaves the current patcher in place,
    so removal sets it on the core directly, under the core's lock.

    Args:
        patcher: The patcher to install.
    """
    if patcher is not None:
        logger.configure(patcher=patcher)
        return
    core = logger._core  # type: ignore[attr-defined]
    with core.lock:
        core.patcher = None


@contextmanager
def _redacted_logs() -> Iterator[None]:
    """Redact URLs in every log line written while explaining.

    Any patcher already installed keeps running first, and is restored
    afterwards, on success and on error alike.

    Yields:
        None: Control, with the redacting patcher installed.
    """
    original = getattr(logger._core, "patcher", None)  # type: ignore[attr-defined]

    def _patch(record: Any) -> None:
        if original is not None:
            original(record)
        _scrub_record(record)

    _set_patcher(_patch)
    try:
        yield
    finally:
        _set_patcher(original)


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
    [tool.lintro] in pyproject.toml, or the plugin default); requests that
    lost to another setting; the keys the run ignores and why; the native
    config file the tool loads, or that the tool discovers it itself; and the
    command lines the check runs. It runs no tool and writes no file.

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
    with _redacted_logs():
        try:
            report = explain_tool(tool, path=target, tool_options=tool_options)
        except (ExplainError, ConfigurationError) as exc:
            click.echo(f"Error: {redact_text(str(exc))}", err=True)
            raise SystemExit(1) from exc
    if json_output or output.lower() == "json":
        click.echo(json.dumps(report_to_json(report), indent=2, allow_nan=False))
        return
    click.echo("\n".join(_text_lines(report)))
