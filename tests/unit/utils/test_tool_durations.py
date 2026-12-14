"""Tests for the always-on per-tool timing in lintro's reports (#2335)."""

from __future__ import annotations

import asyncio
import csv
import datetime
import io
from dataclasses import dataclass, field
from pathlib import Path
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
from lintro.utils.execution.run_renderer import _append_step_summary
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
    """The CSV has a ``duration_seconds`` column after ``notes``, empty if unrun.

    The skip columns (#3544) follow it, so the column is found by name.

    Args:
        mixed_results: Mixed results fixture.
    """
    rows = list(csv.reader(io.StringIO(render_csv_report(mixed_results))))
    header, body = rows[0], rows[1:]
    duration_at = header.index("duration_seconds")
    by_tool = {row[0]: row[duration_at] for row in body}

    assert_that(duration_at).is_equal_to(8)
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


@dataclass
class _FakeClocks:
    """Fake monotonic and UTC clocks that move only when told to.

    Attributes:
        monotonic_now: Current fake monotonic reading.
        utc_now: Current fake UTC instant.
    """

    monotonic_now: float = 100.0
    utc_now: datetime.datetime = _T0

    def monotonic(self) -> float:
        """Read the fake monotonic clock.

        Returns:
            The current fake monotonic reading.
        """
        return self.monotonic_now

    def utc(self) -> datetime.datetime:
        """Read the fake UTC clock.

        Returns:
            The current fake UTC instant.
        """
        return self.utc_now

    def advance(self, seconds: float) -> None:
        """Let ``seconds`` pass on both clocks.

        Args:
            seconds: Elapsed seconds.
        """
        self.monotonic_now += seconds
        self.utc_now += datetime.timedelta(seconds=seconds)


@pytest.fixture
def clocks(monkeypatch: pytest.MonkeyPatch) -> _FakeClocks:
    """Install fake monotonic and UTC clocks in the async executor.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The fake clocks the executor now reads.
    """
    fake = _FakeClocks()
    monkeypatch.setattr(
        async_executor_module,
        "time",
        SimpleNamespace(monotonic=fake.monotonic),
    )
    monkeypatch.setattr(async_executor_module, "_utc_now", fake.utc)
    return fake


@dataclass
class _ClockedTool(MockToolPlugin):
    """Mock tool whose ``check`` takes ``seconds`` on the fake clocks.

    Attributes:
        clocks: Fake clocks to advance.
        seconds: Fake seconds one check takes.
        error: Message of a ``ValueError`` raised after the time passes.
        utc_step_after: Seconds the UTC clock alone jumps after the check,
            imitating a wall-clock adjustment.
    """

    clocks: _FakeClocks = field(default_factory=_FakeClocks)
    seconds: float = 0.0
    error: str | None = None
    utc_step_after: float = 0.0

    def check(
        self,
        paths: list[str],
        options: dict[str, Any] | None = None,
    ) -> ToolResult:
        """Spend ``seconds`` of fake time, then return or raise.

        Args:
            paths: Paths to check (ignored).
            options: Check options (ignored).

        Returns:
            The configured check result.

        Raises:
            ValueError: With ``error`` as the message, when set.
        """
        self.clocks.advance(self.seconds)
        if self.error is not None:
            self.clocks.utc_now += datetime.timedelta(seconds=self.utc_step_after)
            raise ValueError(self.error)
        return super().check(paths, options)


def _run_parallel(
    executor: AsyncToolExecutor,
    tools: list[_ClockedTool],
) -> dict[str, ToolResult]:
    """Run ``tools`` through ``run_tools_parallel`` and index by name.

    Args:
        executor: The executor to run on.
        tools: Tools to run, submitted in this order.

    Returns:
        Each tool's result, keyed by tool name.
    """
    pairs = [(tool.definition.name, cast(BaseToolPlugin, tool)) for tool in tools]

    async def run() -> list[tuple[str, ToolResult]]:
        return await executor.run_tools_parallel(
            tools=pairs,
            paths=["."],
            action=Action.CHECK,
        )

    return dict(asyncio.run(run()))


def test_async_executor_records_start_and_duration_from_one_clock(
    clocks: _FakeClocks,
) -> None:
    """The async path stamps the worker's UTC start and monotonic duration.

    Args:
        clocks: Fake clocks fixture.
    """
    clocks.advance(5)
    executor = AsyncToolExecutor(max_workers=1)
    tool = _ClockedTool(
        definition=MockToolDefinition(name="fake"),
        clocks=clocks,
        seconds=7,
    )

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

    assert_that(result.duration_seconds).is_equal_to(7.0)
    assert_that(result.started_at).is_equal_to(_T0 + datetime.timedelta(seconds=5))


def test_queued_tool_duration_excludes_time_waiting_for_a_worker(
    clocks: _FakeClocks,
) -> None:
    """A fast tool queued behind a slow one reports only its own run time.

    With one worker the fast check waits 60 s for the slow one to finish.
    Its clock starts when the worker picks it up, so it reports 0.1 s and
    a start 60 s after the run began, and it does not rank first.

    Args:
        clocks: Fake clocks fixture.
    """
    executor = AsyncToolExecutor(max_workers=1)
    slow = _ClockedTool(
        definition=MockToolDefinition(name="slow"),
        clocks=clocks,
        seconds=60,
    )
    fast = _ClockedTool(
        definition=MockToolDefinition(name="fast"),
        clocks=clocks,
        seconds=0.1,
    )

    try:
        results = _run_parallel(executor, [slow, fast])
    finally:
        executor.shutdown()

    assert_that(results["slow"].duration_seconds).is_equal_to(60.0)
    assert_that(results["slow"].started_at).is_equal_to(_T0)
    assert_that(results["fast"].duration_seconds).is_close_to(0.1, 1e-9)
    assert_that(results["fast"].started_at).is_equal_to(
        _T0 + datetime.timedelta(seconds=60),
    )
    summary = build_timing_summary(list(results.values()))
    assert_that(summary["slowest_tools"][0]).is_equal_to(["slow", 60.0])


def test_crashed_tool_keeps_the_start_sampled_by_its_worker(
    clocks: _FakeClocks,
) -> None:
    """A crash reports the worker's own start, not ``now - duration``.

    The UTC clock steps forward an hour as the tool fails. The crash result
    keeps the start sampled when the worker began, and its duration comes
    from the monotonic clock alone.

    Args:
        clocks: Fake clocks fixture.
    """
    executor = AsyncToolExecutor(max_workers=1)
    first = _ClockedTool(
        definition=MockToolDefinition(name="first"),
        clocks=clocks,
        seconds=10,
    )
    crash = _ClockedTool(
        definition=MockToolDefinition(name="crash"),
        clocks=clocks,
        seconds=4,
        error="boom",
        utc_step_after=3600,
    )

    try:
        results = _run_parallel(executor, [first, crash])
    finally:
        executor.shutdown()

    failed = results["crash"]
    assert_that(failed.success).is_false()
    assert_that(failed.output).contains("boom")
    assert_that(failed.duration_seconds).is_equal_to(4.0)
    assert_that(failed.started_at).is_equal_to(_T0 + datetime.timedelta(seconds=10))


def test_tool_failing_before_its_worker_starts_reports_no_timing(
    clocks: _FakeClocks,
) -> None:
    """A tool that never reached a worker has null timing, not queue time.

    Args:
        clocks: Fake clocks fixture.
    """
    executor = AsyncToolExecutor(max_workers=1)
    executor.shutdown()
    tool = _ClockedTool(
        definition=MockToolDefinition(name="never"),
        clocks=clocks,
        seconds=30,
    )
    clocks.advance(45)

    results = _run_parallel(executor, [tool])

    result = results["never"]
    assert_that(result.success).is_false()
    assert_that(result.output).contains("shut down")
    assert_that(result.duration_seconds).is_none()
    assert_that(result.started_at).is_none()
    assert_that(tool.check_called).is_false()


def test_slowest_line_appends_once_to_the_github_step_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The slowest-tools line is appended to an existing job summary once.

    Args:
        tmp_path: Temporary directory fixture.
        monkeypatch: Pytest monkeypatch fixture.
    """
    summary_file = tmp_path / "step_summary.md"
    summary_file.write_text("## Earlier step\n\nkept as is\n", encoding="utf-8")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))

    _append_step_summary("Slowest tools: mypy 30.04s")

    content = summary_file.read_text(encoding="utf-8")
    assert_that(content).starts_with("## Earlier step\n\nkept as is\n")
    assert_that(content.count("Slowest tools:")).is_equal_to(1)
    assert_that(content).ends_with("\nSlowest tools: mypy 30.04s\n")


def test_step_summary_write_failure_does_not_raise(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unwritable summary path is ignored instead of failing the run.

    Args:
        tmp_path: Temporary directory fixture.
        monkeypatch: Pytest monkeypatch fixture.
    """
    missing = tmp_path / "no_such_dir" / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(missing))

    _append_step_summary("Slowest tools: mypy 30.04s")

    assert_that(missing.exists()).is_false()


def test_step_summary_untouched_outside_actions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without ``GITHUB_STEP_SUMMARY`` no file is written.

    Args:
        tmp_path: Temporary directory fixture.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.chdir(tmp_path)

    _append_step_summary("Slowest tools: mypy 30.04s")

    assert_that(list(tmp_path.iterdir())).is_empty()
