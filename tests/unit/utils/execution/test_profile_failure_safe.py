"""Profiling must never change a run's output verdict or crash the render (#3691)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Never
from unittest.mock import MagicMock

import pytest
from assertpy import assert_that

import lintro.profiling.report as profiling_report
from lintro.config.config_loader import get_config
from lintro.enums.action import Action
from lintro.models.core.run_artifact import RunArtifact
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.ruff.ruff_issue import RuffIssue
from lintro.utils.execution.run_context import RunContext
from lintro.utils.execution.run_renderer import render_run
from lintro.utils.severity_counts import count_severities


def _context(tmp_path: Path, fake_logger: Any, *, output_format: str) -> RunContext:
    """Build a profiling-enabled run context.

    Args:
        tmp_path: Temporary directory for the run.
        fake_logger: Console logger double.
        output_format: Output format of the run.

    Returns:
        RunContext: A context with ``profile`` on.
    """
    return RunContext(
        action=Action.CHECK,
        selection_action=Action.CHECK,
        dry_run_preview=False,
        output_manager=MagicMock(
            run_dir=tmp_path,
            results_file=tmp_path / "results.json",
        ),
        logger=fake_logger,
        lintro_config=get_config(),
        clean_stdout_output=output_format == "json",
        profile=True,
    )


def _artifact() -> RunArtifact:
    """Build a failing one-tool artifact.

    Returns:
        RunArtifact: An artifact with one finding and a recorded duration.
    """
    results = [
        ToolResult(
            name="ruff",
            success=False,
            issues_count=1,
            issues=[RuffIssue(file="a.py", line=1, code="F401", message="unused")],
            duration_seconds=0.5,
        ),
    ]
    return RunArtifact(
        tool_results=results,
        action=Action.CHECK,
        workspace_root=Path.cwd(),
        severity_counts=count_severities(results),
        total_issues=1,
        total_fixed=0,
        total_remaining=1,
        exit_code=1,
    )


def _explode(_results: list[ToolResult]) -> Never:
    """Stand in for a profiling bug.

    Args:
        _results: Ignored tool results.

    Returns:
        Never: This function always raises.

    Raises:
        RuntimeError: Always.
    """
    raise RuntimeError("profile exploded")


def test_json_render_survives_profile_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_logger: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A profile bug leaves the JSON verdict intact, minus the profile block.

    Args:
        monkeypatch: Pytest fixture for patching modules and attributes.
        tmp_path: Temporary directory for the run.
        fake_logger: Console logger double.
        capsys: Pytest stdout capture.
    """
    monkeypatch.setattr(profiling_report, "build_profile_data", _explode)
    ctx = _context(tmp_path, fake_logger, output_format="json")

    render_run(_artifact(), ctx=ctx, output_format="json")

    payload = json.loads(capsys.readouterr().out)
    assert_that(payload).does_not_contain_key("profile")
    assert_that(payload["summary"]["total_issues"]).is_equal_to(1)
    assert_that(payload["results"][0]["tool"]).is_equal_to("ruff")


def test_grid_render_survives_profile_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_logger: Any,
) -> None:
    """A profile bug does not abort the human render.

    Args:
        monkeypatch: Pytest fixture for patching modules and attributes.
        tmp_path: Temporary directory for the run.
        fake_logger: Console logger double.
    """
    monkeypatch.setattr(profiling_report, "render_profile_report", _explode)
    ctx = _context(tmp_path, fake_logger, output_format="grid")

    render_run(_artifact(), ctx=ctx, output_format="grid")

    texts = [
        str(kwargs.get("text", ""))
        for name, _args, kwargs in fake_logger.calls
        if name == "console_output"
    ]
    assert_that("\n".join(texts)).does_not_contain("CUMULATIVE")
