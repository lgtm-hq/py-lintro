"""Tests for the always-on per-tool timing in lintro's reports (#2335)."""

from __future__ import annotations

import asyncio
import csv
import datetime
import io
from itertools import count
from types import SimpleNamespace
from typing import Any, cast

import pytest
from assertpy import assert_that

import lintro.utils.async_tool_executor as async_executor_module
from lintro.enums.action import Action
from lintro.enums.output_format import OutputFormat
from lintro.models.core.tool_outcome import ToolOutcome, Unavailable
from lintro.models.core.tool_result import ToolResult
from lintro.plugins.base import BaseToolPlugin
from lintro.profiling.report import (
    build_timing_summary,
    render_slowest_tools_line,
)
from lintro.utils.async_tool_executor import AsyncToolExecutor
from lintro.utils.json_output import create_json_output, serialize_tool_result
from lintro.utils.output.file_writer import (
    JsonReportExtras,
    render_csv_report,
    render_markdown_report,
    write_output_file,
)

from .async_tool_executor.conftest import MockToolDefinition, MockToolPlugin

_T0 = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.UTC)


def _ran(name: str, seconds: float, *, offset: float = 0.0) -> ToolResult:
    """Build a result for a tool that ran.

    Args:
        name: Tool name.
        seconds: Measured wall-clock seconds.
        offset: Seconds after ``_T0`` the tool started.

    Returns:
        A timed, successful result.
    """
    return ToolResult(
        name=name,
        success=True,
        duration_seconds=seconds,
        started_at=_T0 + datetime.timedelta(seconds=offset),
    )


@pytest.fixture
def mixed_results() -> list[ToolResult]:
    """Provide timed, skipped, unavailable, no-files and timed-out results.

    Returns:
        Results covering every way a tool can fail to produce a measurement.
    """
    return [
        _ran("ruff", 0.4),
        _ran("pydoclint", 92.0, offset=0.4),
        ToolResult(
            name="bandit",
            skipped=True,
            skip_reason="not installed",
            duration_seconds=0.0,
            started_at=_T0,
        ),
        ToolResult.from_outcome(
            ToolOutcome(execution=Unavailable(reason="missing binary")),
            name="hadolint",
            duration_seconds=0.01,
            started_at=_T0,
        ),
        ToolResult(
            name="taplo",
            success=True,
            no_files=True,
            duration_seconds=0.02,
            started_at=_T0,
        ),
        ToolResult(
            name="mypy",
            success=False,
            timed_out=True,
            output="mypy execution timed out (30.0s limit exceeded).",
            duration_seconds=30.04,
            started_at=_T0 + datetime.timedelta(seconds=1),
        ),
    ]


def test_ran_tool_serializes_rounded_duration_and_utc_start() -> None:
    """A tool that ran reports its seconds and an ISO 8601 UTC start."""
    data = serialize_tool_result(_ran("ruff", 1.23456), action=Action.CHECK)

    assert_that(data["duration_seconds"]).is_equal_to(1.23)
    assert_that(data["started_at"]).is_equal_to("2026-01-02T03:04:05+00:00")


def test_unmeasured_tool_serializes_null_not_zero() -> None:
    """A result nobody timed reports null for both fields."""
    data = serialize_tool_result(ToolResult(name="ruff"), action=Action.CHECK)

    assert_that(data).contains_entry({"duration_seconds": None})
    assert_that(data).contains_entry({"started_at": None})


@pytest.mark.parametrize("name", ["bandit", "hadolint", "taplo"])
def test_tools_that_did_not_run_serialize_null(
    mixed_results: list[ToolResult],
    name: str,
) -> None:
    """Skipped, unavailable and no-files results are null despite a stored time.

    Args:
        mixed_results: Mixed results fixture.
        name: Tool that did not run.
    """
    result = next(r for r in mixed_results if r.name == name)

    data = serialize_tool_result(result, action=Action.CHECK)

    assert_that(data["duration_seconds"]).is_none()
    assert_that(data["started_at"]).is_none()


def test_timed_out_tool_reports_elapsed_time(
    mixed_results: list[ToolResult],
) -> None:
    """A timed-out tool serializes the time it spent before being killed.

    Args:
        mixed_results: Mixed results fixture.
    """
    result = next(r for r in mixed_results if r.name == "mypy")

    data = serialize_tool_result(result, action=Action.CHECK)

    assert_that(data["timed_out"]).is_true()
    assert_that(data["duration_seconds"]).is_equal_to(30.04)


def test_started_at_is_null_when_only_duration_is_known() -> None:
    """A duration without a start instant keeps the start null."""
    result = ToolResult(name="ruff", success=True, duration_seconds=2.0)

    data = serialize_tool_result(result, action=Action.CHECK)

    assert_that(data["duration_seconds"]).is_equal_to(2.0)
    assert_that(data["started_at"]).is_none()


def test_timing_summary_ranks_only_tools_that_ran(
    mixed_results: list[ToolResult],
) -> None:
    """Slowest tools are ordered slowest first and exclude unrun tools.

    Args:
        mixed_results: Mixed results fixture.
    """
    summary = build_timing_summary(mixed_results)

    assert_that(summary["slowest_tools"]).is_equal_to(
        [["pydoclint", 92.0], ["mypy", 30.04], ["ruff", 0.4]],
    )
    assert_that(summary["cumulative_tool_seconds"]).is_equal_to(122.44)


def test_timing_summary_wall_is_first_start_to_last_end(
    mixed_results: list[ToolResult],
) -> None:
    """Wall seconds span the first start to the last end, not the sum.

    Args:
        mixed_results: Mixed results fixture.
    """
    summary = build_timing_summary(mixed_results)

    assert_that(summary["wall_seconds"]).is_equal_to(92.4)


def test_timing_summary_lists_at_most_five_tools() -> None:
    """The slowest-tools list is capped at five entries."""
    results = [_ran(f"tool{i}", float(i)) for i in range(1, 9)]

    summary = build_timing_summary(results)

    assert_that([name for name, _ in summary["slowest_tools"]]).is_equal_to(
        ["tool8", "tool7", "tool6", "tool5", "tool4"],
    )


def test_timing_summary_is_null_when_nothing_ran() -> None:
    """With no measured tool the totals are null and the list is empty."""
    skipped = ToolResult(name="bandit", skipped=True, skip_reason="off")

    summary = build_timing_summary([skipped])

    assert_that(summary).is_equal_to(
        {
            "wall_seconds": None,
            "cumulative_tool_seconds": None,
            "slowest_tools": [],
        },
    )


def test_slowest_tools_line_names_tools_with_seconds(
    mixed_results: list[ToolResult],
) -> None:
    """The github job-summary line lists the slowest tools in order.

    Args:
        mixed_results: Mixed results fixture.
    """
    line = render_slowest_tools_line(mixed_results)

    assert_that(line).is_equal_to(
        "Slowest tools: pydoclint 92.00s, mypy 30.04s, ruff 0.40s",
    )


def test_slowest_tools_line_is_empty_when_nothing_ran() -> None:
    """No measured tool means no line at all."""
    assert_that(render_slowest_tools_line([ToolResult(name="x")])).is_empty()


def test_stdout_json_payload_keeps_summary_keys_and_adds_tool_timing(
    mixed_results: list[ToolResult],
) -> None:
    """``create_json_output`` carries per-tool timing and every old summary key.

    Args:
        mixed_results: Mixed results fixture.
    """
    payload = create_json_output(
        action=Action.CHECK,
        results=mixed_results,
        total_issues=0,
        total_fixed=0,
        total_remaining=0,
        exit_code=0,
    )

    assert_that(payload["summary"]).contains_key(
        "total_issues",
        "timed_out_tools",
        "residual_unknown_tools",
    )
    assert_that([r["duration_seconds"] for r in payload["results"]]).is_equal_to(
        [0.4, 92.0, None, None, None, 30.04],
    )


def test_json_file_summary_carries_timing_block(
    tmp_path: Any,
    mixed_results: list[ToolResult],
) -> None:
    """The ``--output`` JSON file merges the timing block into ``summary``.

    Args:
        tmp_path: Temporary directory.
        mixed_results: Mixed results fixture.
    """
    import json

    target = tmp_path / "report.json"

    write_output_file(
        output_path=str(target),
        output_format=OutputFormat.JSON,
        all_results=mixed_results,
        action=Action.CHECK,
        total_issues=0,
        total_fixed=0,
        json_extras=JsonReportExtras(
            timing_summary=cast(Any, build_timing_summary(mixed_results)),
        ),
    )
    report = json.loads(target.read_text(encoding="utf-8"))

    assert_that(report["summary"]["slowest_tools"][0]).is_equal_to(
        ["pydoclint", 92.0],
    )
    assert_that(list(report["summary"])[-3:]).is_equal_to(
        ["wall_seconds", "cumulative_tool_seconds", "slowest_tools"],
    )
    assert_that(report["results"][0]["duration_seconds"]).is_equal_to(0.4)


def test_csv_report_appends_duration_column(
    mixed_results: list[ToolResult],
) -> None:
    """The CSV gains a trailing ``duration_seconds`` column, empty if unrun.

    Args:
        mixed_results: Mixed results fixture.
    """
    rows = list(csv.reader(io.StringIO(render_csv_report(mixed_results))))
    header, body = rows[0], rows[1:]
    by_tool = {row[0]: row[-1] for row in body}

    assert_that(header[-1]).is_equal_to("duration_seconds")
    assert_that(header[:8]).is_equal_to(
        ["tool", "issues_count", "file", "line", "code", "message", "doc_url", "notes"],
    )
    assert_that(by_tool["pydoclint"]).is_equal_to("92.00")
    assert_that(by_tool["bandit"]).is_equal_to("")
    assert_that(by_tool["mypy"]).is_equal_to("30.04")


def test_markdown_summary_table_has_duration_column(
    mixed_results: list[ToolResult],
) -> None:
    """The Markdown summary shows seconds, with ``-`` for an unrun tool.

    Args:
        mixed_results: Mixed results fixture.
    """
    report = render_markdown_report(mixed_results, Action.CHECK)

    assert_that(report).contains("| Tool | Issues | Duration (s) |")
    assert_that(report).contains("| pydoclint |")
    assert_that(report).contains("| 92.00 |")
    assert_that(report).contains("| bandit |")
    bandit_row = next(line for line in report.splitlines() if "| bandit |" in line)
    assert_that(bandit_row).ends_with("| - |")


def test_async_executor_records_start_and_duration_from_one_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The async path stamps ``started_at`` and a fake-clock duration.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    ticks = count(start=100, step=7)
    monkeypatch.setattr(
        async_executor_module,
        "time",
        SimpleNamespace(monotonic=lambda: float(next(ticks))),
    )
    executor = AsyncToolExecutor(max_workers=1)
    tool = MockToolPlugin(definition=MockToolDefinition(name="fake"))
    before = datetime.datetime.now(datetime.UTC)

    async def run() -> ToolResult:
        return await executor.run_tool_async(
            cast(BaseToolPlugin, tool),
            paths=["."],
            action=Action.CHECK,
        )

    try:
        result = asyncio.run(run())
    finally:
        executor.shutdown()
    after = datetime.datetime.now(datetime.UTC)

    assert_that(result.duration_seconds).is_equal_to(7.0)
    assert_that(result.started_at).is_not_none()
    started = cast(datetime.datetime, result.started_at)
    assert_that(started.tzinfo).is_not_none()
    assert_that(before <= started <= after).is_true()
