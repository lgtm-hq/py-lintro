"""A failed Black file check names itself on Black's row in strict mode (#3540).

Lintro decides Ruff/Black ownership before it discovers files, then looks for
Black's files to tell a blocked Black that had nothing to check (no failure)
from one that had files (a strict failure). When that look fails, Black is
treated as having files, so the run keeps failing; the cause belongs on
Black's own row and JSON entry rather than only in the log. Only the
capability probe and the discovery are replaced, so the outcome model, the
renderers and the exit code run as shipped.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, NoReturn

import pytest
from assertpy import assert_that
from click.testing import CliRunner, Result

from lintro.cli import cli
from lintro.config.lintro_config import LintroConfig
from lintro.enums.action import Action
from lintro.models.core.tool_snapshot import ToolSnapshot
from lintro.plugins.base import BaseToolPlugin
from lintro.utils import tool_snapshots
from lintro.utils.execution import tool_configuration
from lintro.utils.execution.tool_configuration import resolve_run_formatting
from lintro.utils.unified_config import UnifiedConfigManager

_UPGRADE_HINT = "Upgrade via: https://example.invalid/upgrade (v2.14.0+)"
_BELOW_MINIMUM = f"below minimum 2.14.0, found 2.0.0. {_UPGRADE_HINT}"
_FAILURE = "ValueError: bad diff base"


def _old_black_ruff_runs(name: str, **kwargs: object) -> ToolSnapshot:
    """Probe Black below the minimum and Ruff runnable.

    Args:
        name: Tool under inspection.
        **kwargs: Ignored probe options.

    Returns:
        Evidence that makes Ruff own Python formatting.
    """
    if name == "black":
        return ToolSnapshot(
            name=name,
            available=True,
            version="2.0.0",
            version_check_passed=False,
            min_version="2.14.0",
            probe_error="black 2.0.0 is below minimum 2.14.0",
            remediation_hint=_UPGRADE_HINT,
            binary_path="/opt/old/black",
        )
    return ToolSnapshot(
        name=name,
        available=True,
        version="0.15.0",
        version_check_passed=True,
        min_version="0.1.0",
    )


def _discovery_fails(black: BaseToolPlugin, paths: Sequence[str]) -> NoReturn:
    """Fail Black's file discovery the way an unresolvable diff base does.

    Args:
        black: Black plugin configured for the run.
        paths: Scan targets of the run.

    Raises:
        ValueError: Always.
    """
    raise ValueError("bad diff base")


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a project with one Python file and a Black whose discovery fails.

    Args:
        tmp_path: Isolated project directory, also the working directory.
        monkeypatch: Probe, discovery and environment control.

    Returns:
        The project root.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LINTRO_ALLOW_VERSION_LAG", raising=False)
    monkeypatch.setattr(tool_snapshots, "get_tool_snapshot", _old_black_ruff_runs)
    monkeypatch.setattr(tool_configuration, "_discover_black_files", _discovery_fails)
    (tmp_path / "app.py").write_text("VALUE = 1\n")
    return tmp_path


def _run(project: Path, *args: str) -> Result:
    """Run ``lintro chk`` over Ruff and Black.

    Args:
        project: Project root to check.
        *args: Extra CLI options.

    Returns:
        The Click result.
    """
    return CliRunner().invoke(
        cli,
        ["chk", "--tools", "ruff,black", *args, str(project), "--no-art"],
        catch_exceptions=False,
    )


def _json_row(output: str, tool: str) -> dict[str, Any]:
    """Pick one tool's object out of ``--output-format json`` stdout.

    Args:
        output: Captured stdout.
        tool: Tool name to select.

    Returns:
        The per-tool JSON object.
    """
    payload = json.loads(output[output.index("{") :])
    rows: list[dict[str, Any]] = payload["results"]
    return next(row for row in rows if row["tool"] == tool)


def test_strict_discovery_failure_is_named_in_blacks_json_entry(
    project: Path,
) -> None:
    """Black's JSON entry carries the real cause; the run fails and Ruff runs.

    Args:
        project: Project whose Black file discovery raises.
    """
    result = _run(project, "--strict-missing-tools", "--output-format", "json")

    assert_that(result.exit_code).is_equal_to(1)
    black = _json_row(result.stdout, "black")
    assert_that(black).contains_entry(
        {"status": "unavailable"},
        {"success": False},
        {"unavailable": True},
        {"skipped": False},
        {"issues_count": 0},
    )
    assert_that(black["unavailable_reason"]).starts_with(_BELOW_MINIMUM)
    assert_that(black["unavailable_reason"]).ends_with(
        f"; file discovery failed ({_FAILURE})",
    )
    assert_that(black["output"]).starts_with("black unavailable: below minimum")
    assert_that(black["output"]).ends_with(f"Tool execution failed: {_FAILURE}")
    ruff = _json_row(result.stdout, "ruff")
    assert_that(ruff).contains_entry({"status": "ok"}, {"success": True})


def test_strict_discovery_failure_is_named_on_blacks_console_row(
    project: Path,
) -> None:
    """Black's summary row says why the no-files exemption was not applied.

    Args:
        project: Project whose Black file discovery raises.
    """
    result = _run(project, "--strict-missing-tools")

    assert_that(result.exit_code).is_equal_to(1)
    row = next(line for line in result.stdout.splitlines() if "UNAVAIL" in line)
    assert_that(row).contains("black", _BELOW_MINIMUM)
    assert_that(row).contains(f"file discovery failed ({_FAILURE})")
    ruff_row = next(
        line for line in result.stdout.splitlines() if line.startswith("| 🦀 ruff")
    )
    assert_that(ruff_row).contains("PASS").does_not_contain(_FAILURE)
    assert_that(result.stdout).contains(f"Tool execution failed: {_FAILURE}")


def test_non_strict_run_never_looks_for_blacks_files(project: Path) -> None:
    """Without strict mode Black stays a skip: nothing to scope, exit 0.

    A blocked Black is only a failure under the missing-tool policy, so the
    run does not discover its files and no failure is reported for it.

    Args:
        project: Project whose Black file discovery would raise.
    """
    result = _run(project, "--output-format", "json")

    assert_that(result.exit_code).is_equal_to(0)
    black = _json_row(result.stdout, "black")
    assert_that(black).contains_entry(
        {"status": "skipped"},
        {"success": True},
        {"skipped": True},
        {"skip_reason": "below minimum 2.14.0, found 2.0.0"},
    )
    assert_that(black).does_not_contain_key("unavailable_reason")
    assert_that(json.dumps(black)).does_not_contain("bad diff base")
    assert_that(json.dumps(black)).does_not_contain("file discovery failed")


def test_strict_discovery_failure_keeps_the_strict_decision(project: Path) -> None:
    """The decision still fails strict mode, with the cause on Black's result.

    Args:
        project: Project whose Black file discovery raises.
    """
    config = LintroConfig()
    config.execution.strict_missing_tools = True

    decision = resolve_run_formatting(
        ["ruff", "black"],
        action=Action.CHECK,
        paths=[str(project)],
        config_manager=UnifiedConfigManager(),
        lintro_config=config,
    )

    if decision is None or decision.black_result is None:
        pytest.fail("A blocked Black must keep its result")
    result = decision.black_result
    assert_that(decision.run_black).is_false()
    assert_that(result.unavailable).is_true()
    assert_that(result.success).is_false()
    assert_that(result.no_files).is_false()
    assert_that(result.output).contains(f"Tool execution failed: {_FAILURE}")
    assert_that(result.unavailable_reason).contains(
        f"file discovery failed ({_FAILURE})",
    )


def test_strict_configuration_failure_is_named_in_the_reason_too(
    project: Path,
) -> None:
    """A Black configuration error reaches the summary row like a discovery one.

    Its text was already on Black's output; the reason, which fills the
    summary row and the JSON ``unavailable_reason``, now names it as well.

    Args:
        project: Project whose Black configuration is invalid.
    """
    result = _run(
        project,
        "--strict-missing-tools",
        "--tool-options",
        "black:line_length=bad",
        "--output-format",
        "json",
    )

    assert_that(result.exit_code).is_equal_to(1)
    black = _json_row(result.stdout, "black")
    assert_that(black["output"]).contains("Tool execution failed: ValueError")
    assert_that(black["unavailable_reason"]).starts_with(_BELOW_MINIMUM)
    assert_that(black["unavailable_reason"]).contains("; configuration failed (")
