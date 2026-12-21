"""``lintro config explain`` stays safe whatever a plugin or a host hands it (#3677).

A plugin's plan and an application's logging setup come from outside this
command, so they are exercised here with test doubles.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that
from click.testing import CliRunner
from loguru import logger

from lintro.cli import cli
from lintro.enums.native_config_status import NativeConfigStatus
from lintro.models.core.check_plan import CheckPlan, NativeConfig, PlannedCommand
from lintro.tools.ruff.definition import RuffPlugin

# Synthetic credentials, assembled at runtime so no literal looks like one.
_USER = "dummy" + "user"
_PASSWORD = "-".join(["not", "a", "real", "pass"])
_SIGNATURE = "sig" + "=" + "sample" + "key"
SECRET_URL = f"https://{_USER}:{_PASSWORD}@rules.example.test/hidden-team-path/r.yml?{_SIGNATURE}"
SECRET_PARTS = (_USER, _PASSWORD, _SIGNATURE, "hidden-team-path")


@pytest.mark.parametrize("output", ["text", "json"])
def test_plugin_native_config_url_is_redacted(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    output: str,
) -> None:
    """A URL in a plugin's native config path or detail is shortened.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        monkeypatch: Replaces Ruff's plan with a test double.
        output: Output format.
    """
    project({"app.py": "VALUE = 1\n"})

    def _plan(_self: RuffPlugin, _paths: list[str]) -> CheckPlan:
        return CheckPlan(
            commands=(
                PlannedCommand(argv=("ruff", "app.py"), files=("app.py",), cwd="."),
            ),
            native_config=NativeConfig(
                NativeConfigStatus.SELECTED,
                path=SECRET_URL,
                detail=f"Loaded from {SECRET_URL}.",
            ),
        )

    monkeypatch.setattr(RuffPlugin, "plan_check", _plan)

    result = cli_runner.invoke(
        cli,
        ["config", "explain", "ruff", "--path", "app.py", "--output", output],
    )

    assert_that(result.exit_code).is_equal_to(0)
    assert_that(result.stdout).contains("rules.example.test")
    # One item per call (#3770).
    for part in SECRET_PARTS:
        assert_that(result.stdout).does_not_contain(part)


@pytest.fixture
def marked_logs() -> Iterator[list[dict[str, Any]]]:
    """Install a host patcher that marks every record, and collect records.

    Yields:
        list[dict[str, Any]]: The ``extra`` of each record logged.
    """
    seen: list[dict[str, Any]] = []
    logger.configure(patcher=lambda record: record["extra"].update(marker="active"))
    sink = logger.add(lambda message: seen.append(dict(message.record["extra"])))
    try:
        yield seen
    finally:
        logger.remove(sink)
        logger.configure(patcher=lambda _record: None)


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["ruff", "--path", "app.py"], id="success"),
        pytest.param(["no-such-tool"], id="error"),
    ],
)
def test_existing_log_patcher_survives_explain(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    marked_logs: list[dict[str, Any]],
    args: list[str],
) -> None:
    """Explain composes with a host's Loguru patcher and restores it after.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        marked_logs: Records' ``extra``, with the host patcher installed.
        args: Explain arguments.
    """
    project({"app.py": "VALUE = 1\n"})

    cli_runner.invoke(cli, ["config", "explain", *args])
    marked_logs.clear()
    logger.info("after explain")

    assert_that(marked_logs).is_length(1)
    assert_that(marked_logs[0]).contains_entry({"marker": "active"})


@pytest.mark.parametrize(
    "error",
    [OSError, KeyError, RuntimeError, AttributeError],
    ids=lambda error: error.__name__,
)
def test_plugin_setup_failure_is_a_handled_error(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    error: type[Exception],
) -> None:
    """A plugin that fails to apply its options exits 1 with a message.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        monkeypatch: Makes Ruff's option application fail.
        error: Exception the plugin raises.
    """
    project({"app.py": "VALUE = 1\n"})
    real_set_options = RuffPlugin.set_options

    def failing_set_options(self: RuffPlugin, **kwargs: Any) -> None:
        if "timeout" in kwargs:
            raise error(f"storage unavailable at {SECRET_URL}")
        real_set_options(self, **kwargs)

    monkeypatch.setattr(RuffPlugin, "set_options", failing_set_options)

    result = cli_runner.invoke(
        cli,
        [
            "config",
            "explain",
            "ruff",
            "--path",
            "app.py",
            "--tool-options",
            "ruff:timeout=30",
            "--json",
        ],
    )

    assert_that(result.exception).described_as(result.output).is_instance_of(
        SystemExit,
    )
    assert_that(result.exit_code).is_equal_to(1)
    assert_that(result.stderr).contains("storage unavailable")
    for part in SECRET_PARTS:
        assert_that(result.stderr).does_not_contain(part)
