"""Helpers shared by the ``lintro config explain`` tests (#3677)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from click.testing import CliRunner

from lintro.cli import cli

REPO_ROOT = Path(__file__).resolve().parents[4]


@dataclass
class Spawned:
    """Every command a real run spawned through a plugin.

    Attributes:
        calls: ``(tool, argv, cwd)`` per spawn, in order.
    """

    calls: list[tuple[str, tuple[str, ...], str | None]] = field(
        default_factory=list,
    )

    def of(self, tool: str) -> list[tuple[list[str], str | None]]:
        """Return one tool's spawned commands.

        Args:
            tool: Registered tool name.

        Returns:
            ``(argv, cwd)`` for each command the tool's plugin spawned.
        """
        return [(list(argv), cwd) for name, argv, cwd in self.calls if name == tool]


def explain(cli_runner: CliRunner, *args: str) -> dict[str, Any]:
    """Run ``lintro config explain ... --output json`` and parse it.

    Args:
        cli_runner: Click runner.
        *args: Tool name and further arguments.

    Returns:
        The JSON document.

    Raises:
        AssertionError: When the command fails.
    """
    result = cli_runner.invoke(cli, ["config", "explain", *args, "--output", "json"])
    if result.exit_code != 0:
        raise AssertionError(f"explain failed: {result.output}")
    document: dict[str, Any] = json.loads(result.stdout, parse_constant=_not_json)
    return document


def _not_json(token: str) -> None:
    """Reject ``NaN`` and ``Infinity``, which strict JSON does not allow.

    Args:
        token: The constant Python's parser would accept.

    Raises:
        AssertionError: Always.
    """
    raise AssertionError(f"explain printed non-JSON constant {token}")


def sources(document: dict[str, Any]) -> dict[str, tuple[str, str | None]]:
    """Map each option to its source kind and key.

    Args:
        document: Explain JSON.

    Returns:
        ``{name: (source kind, source key)}``.
    """
    return {
        option["name"]: (option["source"]["kind"], option["source"]["key"])
        for option in document["options"]
    }


def explained_argv(document: dict[str, Any]) -> list[tuple[list[str], str | None]]:
    """Return the commands an explain document shows.

    Args:
        document: Explain JSON.

    Returns:
        ``(argv, cwd)`` per command.
    """
    return [
        (command["argv"], command["cwd"]) for command in document["command"]["commands"]
    ]


def run_check(cli_runner: CliRunner, path: str, tools: str, *extra: str) -> None:
    """Run ``lintro check`` for real, apart from the tool subprocess.

    Args:
        cli_runner: Click runner.
        path: Scan target.
        tools: ``--tools`` value.
        *extra: Further ``lintro check`` arguments.
    """
    cli_runner.invoke(
        cli,
        [
            "check",
            path,
            "--tools",
            tools,
            "--no-log",
            "--output-format",
            "json",
            *extra,
        ],
    )
