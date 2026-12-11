"""Registry-fallback notice behaviour for svelte-check (#3629).

Building the registry must not resolve svelte-check's command, because
resolution is what prints the "falling back to bunx" notice. Only selecting
svelte-check for a run may print it.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable, Generator
from pathlib import Path
from unittest.mock import patch

import pytest
from assertpy import assert_that
from loguru import logger

from lintro._tool_versions import get_min_version
from lintro.enums.tool_name import ToolName
from lintro.plugins.discovery import discover_all_tools
from lintro.plugins.execution_preparation import verify_tool_version
from lintro.plugins.registry import ToolRegistry
from lintro.tools.core import command_builders
from lintro.tools.core.node_fallback import reset_registry_fallback_notices
from lintro.tools.svelte_check.definition import SvelteCheckPlugin


@pytest.fixture
def warnings() -> Generator[list[str], None, None]:
    """Collect WARNING-level log messages and reset the one-time notice cache.

    Yields:
        list[str]: Warning messages emitted while the test runs.
    """
    messages: list[str] = []

    def sink(message: object) -> None:
        """Collect a WARNING-level loguru message.

        Args:
            message: Loguru message object carrying the record.
        """
        messages.append(message.record["message"])  # type: ignore[attr-defined]

    reset_registry_fallback_notices()
    sink_id = logger.add(sink, level="WARNING", format="{message}")
    try:
        yield messages
    finally:
        logger.remove(sink_id)
        reset_registry_fallback_notices()


@pytest.fixture
def bunx_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave ``bunx`` as the only way to run svelte-check.

    Args:
        monkeypatch: Scoped PATH and local-install overrides.
    """

    def which(command: str, *args: object, **kwargs: object) -> str | None:
        return "/usr/local/bin/bunx" if Path(command).name == "bunx" else None

    monkeypatch.setattr(shutil, "which", which)
    monkeypatch.setattr(
        command_builders,
        "find_local_node_binary",
        lambda name, *, start=None: None,
    )


def _fallback_notices(messages: list[str]) -> list[str]:
    """Pick the svelte-check registry-fallback notices out of *messages*.

    Args:
        messages: Captured warning messages.

    Returns:
        The messages that announce a svelte-check registry fallback.
    """
    return [
        m for m in messages if "No project-local or PATH install of svelte-check" in m
    ]


def test_building_the_registry_prints_no_svelte_check_notice(
    warnings: list[str],
    bunx_only: None,
) -> None:
    """Building every definition does not announce a svelte-check fallback.

    Args:
        warnings: Captured warning messages.
        bunx_only: Fixture leaving only the registry runner available.
    """
    discover_all_tools()

    definitions = ToolRegistry.get_definitions()

    assert_that(definitions).contains_key("svelte-check")
    assert_that(_fallback_notices(warnings)).is_empty()


def test_svelte_check_version_command_is_static() -> None:
    """The definition names a bare binary and resolves nothing to build it."""
    with patch.object(
        SvelteCheckPlugin,
        "_get_svelte_check_command",
        side_effect=AssertionError("definition resolved the command"),
    ):
        version_command = SvelteCheckPlugin().definition.version_command

    assert_that(version_command).is_equal_to(["svelte-check", "--version"])


def test_selecting_svelte_check_prints_the_notice_once(
    warnings: list[str],
    bunx_only: None,
) -> None:
    """Resolving svelte-check for a run still warns, once per process.

    Args:
        warnings: Captured warning messages.
        bunx_only: Fixture leaving only the registry runner available.
    """
    plugin = SvelteCheckPlugin()

    first = plugin._get_svelte_check_command()
    second = plugin._get_svelte_check_command()

    assert_that(first).is_equal_to(second)
    assert_that(first[0]).is_equal_to("bunx")
    assert_that(_fallback_notices(warnings)).is_length(1)


def test_version_probe_runs_the_project_local_svelte_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    warnings: list[str],
) -> None:
    """The version gate still probes ``node_modules/.bin/svelte-check``.

    The static ``version_command`` is only metadata; the probe resolves the
    binary from the execution directory, so a project-local install wins and
    no fallback notice is printed.

    Args:
        tmp_path: Temporary directory provided by pytest.
        monkeypatch: Scoped PATH override hiding any global install.
        warnings: Captured warning messages.
    """
    project = tmp_path / "project"
    (project / ".git").mkdir(parents=True)
    log = tmp_path / "argv.log"
    binary = project / "node_modules" / ".bin" / "svelte-check"
    binary.parent.mkdir(parents=True)
    version = get_min_version(ToolName.SVELTE_CHECK)
    binary.write_text(
        "#!/bin/sh\n"
        f'printf "%s %s\\n" "$0" "$*" >> "{log}"\n'
        f'printf "{version}\\n"\n',
        encoding="utf-8",
    )
    binary.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    real_which: Callable[..., str | None] = shutil.which

    def which(command: str, *args: object, **kwargs: object) -> str | None:
        if Path(command).name in {"svelte-check", "bunx", "npx"}:
            return None
        return real_which(command, *args, **kwargs)

    monkeypatch.setattr(shutil, "which", which)

    result = verify_tool_version(SvelteCheckPlugin().definition, cwd=project)

    assert_that(result).is_none()
    invocations = log.read_text(encoding="utf-8").splitlines()
    assert_that(invocations).is_not_empty()
    assert_that(invocations[0]).starts_with(str(binary.resolve()))
    assert_that(invocations[0]).ends_with("--version")
    assert_that(_fallback_notices(warnings)).is_empty()
