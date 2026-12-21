"""A timeout-budget warning never reaches ``--output-format json`` stdout (#3829).

The warning has two forms: a ``Timeout budget warning:`` console line and the
structured ``timeout_budget_warnings`` list. A JSON run must carry only the
second, so the whole of stdout stays one JSON document.

The run is real: Ruff checks one file through the CLI, the executor records
the configured timeout, and the renderers run as shipped. Only the measured
duration is replaced, with 90% of that timeout, because a real run that slow
cannot be produced on demand.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that
from click.testing import CliRunner, Result

from lintro.cli import cli
from lintro.models.core.tool_result import ToolResult
from lintro.utils import async_tool_executor, tool_executor
from lintro.utils.execution.run_facts import with_run_facts

_WARNING_PREFIX = "Timeout budget warning"
_SHARE_OF_BUDGET = 0.9


def _slow_run_facts(tool: object, result: ToolResult) -> ToolResult:
    """Attach the run facts, then report 90% of the timeout as the duration.

    Args:
        tool: The configured tool instance that ran.
        result: The result of the run.

    Returns:
        The result with its real facts and a duration above the warning share.
    """
    with_facts = with_run_facts(tool, result)
    facts = with_facts.run_facts
    if facts is None or facts.timeout_budget_seconds is None:
        return with_facts
    return replace(
        with_facts,
        duration_seconds=facts.timeout_budget_seconds * _SHARE_OF_BUDGET,
    )


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a clean one-file project whose tool run looks slow.

    Args:
        tmp_path: Isolated project directory, also the working directory.
        monkeypatch: Working directory and duration control.

    Returns:
        The project root.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.delenv("LINTRO_PROFILE", raising=False)
    monkeypatch.setattr(tool_executor, "with_run_facts", _slow_run_facts)
    monkeypatch.setattr(async_tool_executor, "with_run_facts", _slow_run_facts)
    (tmp_path / "app.py").write_text('"""Module."""\n\nVALUE = 1\n', encoding="utf-8")
    return tmp_path


def _run(project: Path, *args: str) -> Result:
    """Run ``lintro chk`` with Ruff over the project.

    Args:
        project: Project root to check.
        *args: Extra CLI options.

    Returns:
        The Click result, with stdout and stderr captured separately.
    """
    return CliRunner().invoke(
        cli,
        ["chk", "--tools", "ruff", *args, str(project), "--no-art"],
        catch_exceptions=False,
    )


@pytest.mark.parametrize(
    "profile_args",
    [(), ("--profile",)],
    ids=["without-profile", "with-profile"],
)
def test_json_stdout_is_one_document_with_structured_warnings(
    project: Path,
    profile_args: tuple[str, ...],
) -> None:
    """All of stdout parses as JSON and the warning is only in its fields.

    Args:
        project: Project whose Ruff run used 90% of its timeout budget.
        profile_args: ``--profile`` or nothing.
    """
    result = _run(project, "--output-format", "json", *profile_args)

    # The entire stream, not a slice of it: any console line would break this.
    payload: dict[str, Any] = json.loads(result.stdout)

    warnings: list[dict[str, Any]] = payload["summary"]["timeout_budget_warnings"]
    assert_that(warnings).is_length(1)
    warning = warnings[0]
    assert_that(warning["tool"]).is_equal_to("ruff")
    assert_that(warning["pct_of_budget"]).is_equal_to(90.0)
    assert_that(warning["timeout_budget_s"]).is_greater_than(0)
    assert_that(warning["duration_ms"]).is_equal_to(
        round(warning["timeout_budget_s"] * _SHARE_OF_BUDGET * 1000),
    )
    # The sentence exists only as a JSON string value, never as a console line.
    assert_that(warning["message"]).does_not_contain(_WARNING_PREFIX)
    assert_that(result.stdout).does_not_contain(_WARNING_PREFIX)
    assert_that(result.stdout.lstrip()).starts_with("{")
    assert_that(result.stdout.rstrip()).ends_with("}")

    if profile_args:
        assert_that(payload["profile"]["budget_warnings"]).is_equal_to(warnings)
        observation = payload["profile"]["observations"][0]
        assert_that(observation["tool"]).is_equal_to("ruff")
        assert_that(observation["pct_of_budget"]).is_equal_to(90.0)
    else:
        assert_that(payload).does_not_contain_key("profile")


@pytest.mark.parametrize(
    "profile_args",
    [(), ("--profile",)],
    ids=["without-profile", "with-profile"],
)
def test_console_run_of_the_same_project_prints_the_warning_line(
    project: Path,
    profile_args: tuple[str, ...],
) -> None:
    """The same run prints the line on the console, so the JSON test is live.

    Args:
        project: Project whose Ruff run used 90% of its timeout budget.
        profile_args: ``--profile`` or nothing.
    """
    result = _run(project, *profile_args)

    assert_that(result.output).contains(f"{_WARNING_PREFIX}: ruff took")
    assert_that(result.output).contains("90.0% of its")
