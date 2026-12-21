"""Tests for per-tool run observations and timeout-budget warnings (#3829)."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.enums.action import Action
from lintro.enums.cache_state import CacheState
from lintro.models.core.run_facts import RunFacts, cache_state_for_dir
from lintro.models.core.tool_outcome import ToolOutcome, Unavailable
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.base_issue import BaseIssue
from lintro.profiling.report import build_profile_data, build_timing_summary
from lintro.utils.execution.run_renderer import (
    _safe_budget_warning_lines,
    _safe_profile_data,
    _safe_profile_report,
    build_run_timing_summary,
)
from lintro.utils.json_output import create_json_output, serialize_tool_result
from lintro.utils.run_observations import (
    BUDGET_WARNING_PCT,
    OBSERVATIONS_VERSION,
    build_budget_warnings,
    build_observation,
    build_observations,
    pct_of_budget,
    reaches_budget_warning,
    render_budget_warning_lines,
)

_OBSERVATION_KEYS = [
    "tool",
    "version",
    "duration_ms",
    "timeout_budget_s",
    "pct_of_budget",
    "file_count",
    "outcome",
    "cache_state",
]


def _ran(
    name: str = "mypy",
    seconds: float = 12.3456,
    *,
    budget: float | None = 60.0,
    success: bool = True,
    cache_state: CacheState = CacheState.UNKNOWN,
) -> ToolResult:
    """Build a result for a tool that ran with recorded facts.

    Args:
        name: Tool name.
        seconds: Measured wall-clock seconds.
        budget: Configured timeout in seconds.
        success: Whether the tool passed.
        cache_state: Recorded cache state.

    Returns:
        A timed result carrying run facts.
    """
    return ToolResult(
        name=name,
        success=success,
        duration_seconds=seconds,
        run_facts=RunFacts(
            timeout_budget_seconds=budget,
            tool_version="1.19.0",
            file_count=42,
            cache_state=cache_state,
        ),
    )


def test_observation_has_the_documented_keys_and_values() -> None:
    """A run with every fact recorded reports each of them, in a fixed order."""
    observation = build_observation(_ran())

    assert_that(list(observation)).is_equal_to(_OBSERVATION_KEYS)
    assert_that(observation).is_equal_to(
        {
            "tool": "mypy",
            "version": "1.19.0",
            "duration_ms": 12346,
            "timeout_budget_s": 60.0,
            "pct_of_budget": 20.6,
            "file_count": 42,
            "outcome": "ok",
            "cache_state": "unknown",
        },
    )


def test_observation_is_deterministic_and_json_serializable() -> None:
    """The same result always yields the same JSON text."""
    first = json.dumps(build_observations([_ran(), _ran("ruff", 0.5)]))
    second = json.dumps(build_observations([_ran(), _ran("ruff", 0.5)]))

    assert_that(first).is_equal_to(second)


def test_observations_keep_the_order_of_the_results() -> None:
    """Observations follow ``results[]``, not the slowest-first profile sort."""
    observations = build_observations([_ran("ruff", 0.5), _ran("mypy", 30.0)])

    assert_that([o["tool"] for o in observations]).is_equal_to(["ruff", "mypy"])


def test_result_without_facts_reports_nulls_and_unknown_cache() -> None:
    """Facts lintro never recorded are null, and the cache state is unknown."""
    observation = build_observation(
        ToolResult(name="ruff", success=True, duration_seconds=1.0),
    )

    assert_that(observation).is_equal_to(
        {
            "tool": "ruff",
            "version": None,
            "duration_ms": 1000,
            "timeout_budget_s": None,
            "pct_of_budget": None,
            "file_count": None,
            "outcome": "ok",
            "cache_state": "unknown",
        },
    )


def test_timed_out_run_reports_timed_out_and_its_elapsed_time() -> None:
    """A timeout is its own outcome and keeps the measured duration."""
    result = ToolResult(
        name="mypy",
        success=False,
        timed_out=True,
        output="mypy execution timed out (30.0s limit exceeded).",
        duration_seconds=30.04,
        run_facts=RunFacts(timeout_budget_seconds=30.0, file_count=7),
    )

    observation = build_observation(result)

    assert_that(observation["outcome"]).is_equal_to("timed_out")
    assert_that(observation["duration_ms"]).is_equal_to(30040)
    assert_that(observation["pct_of_budget"]).is_equal_to(100.1)


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (ToolResult(name="t", success=True, duration_seconds=1.0), "ok"),
        (
            ToolResult(
                name="t",
                success=False,
                issues_count=1,
                issues=[BaseIssue(file="a.py", line=1, message="m")],
                duration_seconds=1.0,
            ),
            "failed",
        ),
        (ToolResult(name="t", skipped=True, skip_reason="disabled"), "skipped"),
        (
            ToolResult.from_outcome(
                ToolOutcome(execution=Unavailable(reason="missing binary")),
                name="t",
            ),
            "unavailable",
        ),
        (ToolResult(name="t", success=True, no_files=True), "not_run"),
    ],
    ids=["ok", "failed", "skipped", "unavailable", "not_run"],
)
def test_outcome_matches_the_status_of_the_same_result(
    result: ToolResult,
    expected: str,
) -> None:
    """Every outcome but a timeout is the ``status`` in ``results[]``.

    Args:
        result: Result under test.
        expected: Expected outcome string.
    """
    observation = build_observation(result)

    assert_that(observation["outcome"]).is_equal_to(expected)
    assert_that(observation["outcome"]).is_equal_to(
        serialize_tool_result(result, action=Action.CHECK)["status"],
    )


def test_tool_that_did_not_run_has_no_duration_or_percentage() -> None:
    """A skipped tool is never reported as a measured zero."""
    result = ToolResult(
        name="bandit",
        skipped=True,
        skip_reason="disabled",
        duration_seconds=0.0,
        run_facts=RunFacts(timeout_budget_seconds=30.0),
    )

    observation = build_observation(result)

    assert_that(observation["duration_ms"]).is_none()
    assert_that(observation["pct_of_budget"]).is_none()
    assert_that(build_budget_warnings([result])).is_empty()


@pytest.mark.parametrize("budget", [None, 0.0, -5.0], ids=["none", "zero", "negative"])
def test_missing_or_non_positive_budget_has_no_percentage_or_warning(
    budget: float | None,
) -> None:
    """Without a positive budget there is no percentage and no warning.

    Args:
        budget: Timeout budget under test.
    """
    result = _ran(seconds=500.0, budget=budget)

    assert_that(pct_of_budget(500.0, budget)).is_none()
    assert_that(build_observation(result)["pct_of_budget"]).is_none()
    assert_that(build_budget_warnings([result])).is_empty()


def test_percentage_is_none_without_a_duration() -> None:
    """A run nobody timed has no percentage."""
    assert_that(pct_of_budget(None, 60.0)).is_none()


@pytest.mark.parametrize(
    "cache_state",
    [CacheState.COLD, CacheState.WARM, CacheState.UNKNOWN],
)
def test_cache_state_is_reported_as_recorded(cache_state: CacheState) -> None:
    """The observation repeats the recorded state as a plain string.

    Args:
        cache_state: Recorded cache state.
    """
    observation = build_observation(_ran(cache_state=cache_state))

    assert_that(observation["cache_state"]).is_equal_to(cache_state.value)
    assert_that(observation["cache_state"]).is_in("cold", "warm", "unknown")


def test_cache_state_for_dir_reads_only_what_is_on_disk(tmp_path: Path) -> None:
    """Missing or empty is cold, populated is warm, anything else is unknown.

    Args:
        tmp_path: Temporary directory.
    """
    empty = tmp_path / "empty"
    empty.mkdir()
    populated = tmp_path / "populated"
    populated.mkdir()
    (populated / "entry.json").write_text("{}", encoding="utf-8")
    a_file = tmp_path / "file"
    a_file.write_text("", encoding="utf-8")

    assert_that(cache_state_for_dir(None)).is_equal_to(CacheState.UNKNOWN)
    assert_that(cache_state_for_dir(tmp_path / "absent")).is_equal_to(CacheState.COLD)
    assert_that(cache_state_for_dir(empty)).is_equal_to(CacheState.COLD)
    assert_that(cache_state_for_dir(str(populated))).is_equal_to(CacheState.WARM)
    assert_that(cache_state_for_dir(a_file)).is_equal_to(CacheState.UNKNOWN)


def test_cache_state_for_dir_does_not_follow_a_symlink(tmp_path: Path) -> None:
    """A symlink to a populated directory is unknown, never warm.

    Args:
        tmp_path: Temporary directory.
    """
    populated = tmp_path / "populated"
    populated.mkdir()
    (populated / "entry.json").write_text("{}", encoding="utf-8")
    link = tmp_path / "link"
    link.symlink_to(populated, target_is_directory=True)
    dangling = tmp_path / "dangling"
    dangling.symlink_to(tmp_path / "absent", target_is_directory=True)

    assert_that(cache_state_for_dir(populated)).is_equal_to(CacheState.WARM)
    assert_that(cache_state_for_dir(link)).is_equal_to(CacheState.UNKNOWN)
    assert_that(cache_state_for_dir(dangling)).is_equal_to(CacheState.UNKNOWN)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="permission bits do not deny root, and need POSIX",
)
def test_cache_state_for_dir_under_an_inaccessible_parent_is_unknown(
    tmp_path: Path,
) -> None:
    """A populated cache whose parent denies lookup is unknown, not cold.

    Args:
        tmp_path: Temporary directory.
    """
    parent = tmp_path / "parent"
    cache = parent / "cache"
    cache.mkdir(parents=True)
    (cache / "entry.json").write_text("{}", encoding="utf-8")
    parent.chmod(0o000)
    try:
        state = cache_state_for_dir(cache)
    finally:
        parent.chmod(0o700)

    assert_that(state).is_equal_to(CacheState.UNKNOWN)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="permission bits do not deny root, and need POSIX",
)
def test_cache_state_for_an_unreadable_directory_is_unknown(tmp_path: Path) -> None:
    """A populated cache that cannot be opened for reading is unknown.

    Args:
        tmp_path: Temporary directory.
    """
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "entry.json").write_text("{}", encoding="utf-8")
    cache.chmod(0o000)
    try:
        state = cache_state_for_dir(cache)
    finally:
        cache.chmod(0o700)

    assert_that(state).is_equal_to(CacheState.UNKNOWN)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (FileNotFoundError(errno.ENOENT, "missing"), CacheState.COLD),
        (PermissionError(errno.EACCES, "denied"), CacheState.UNKNOWN),
        (PermissionError(errno.EPERM, "not permitted"), CacheState.UNKNOWN),
        (OSError(errno.ELOOP, "symlink"), CacheState.UNKNOWN),
        (NotADirectoryError(errno.ENOTDIR, "not a directory"), CacheState.UNKNOWN),
        (OSError(errno.EIO, "io error"), CacheState.UNKNOWN),
    ],
    ids=["enoent", "eacces", "eperm", "eloop", "enotdir", "eio"],
)
def test_cache_state_for_dir_classifies_a_failed_open(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    error: OSError,
    expected: CacheState,
) -> None:
    """Only a missing directory is cold; every other failed open is unknown.

    Args:
        monkeypatch: Replaces the directory open.
        tmp_path: Temporary directory.
        error: What opening the directory raises.
        expected: The state that must be reported.
    """

    def _fail(*args: object, **kwargs: object) -> int:
        raise error

    monkeypatch.setattr(os, "open", _fail)

    assert_that(cache_state_for_dir(tmp_path / "cache")).is_equal_to(expected)


def test_cache_state_for_dir_opens_once_without_following_and_closes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The directory is opened once, no-follow, and its handle is closed.

    Args:
        monkeypatch: Records the directory open and close.
        tmp_path: Temporary directory.
    """
    populated = tmp_path / "populated"
    populated.mkdir()
    (populated / "entry.json").write_text("{}", encoding="utf-8")
    opened: list[tuple[int, int]] = []
    closed: list[int] = []
    real_open = os.open
    real_close = os.close

    def _open(path: str | Path, flags: int, *args: object) -> int:
        fd = real_open(path, flags)
        opened.append((fd, flags))
        return fd

    def _close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    monkeypatch.setattr(os, "open", _open)
    monkeypatch.setattr(os, "close", _close)

    state = cache_state_for_dir(populated)
    monkeypatch.undo()

    assert_that(state).is_equal_to(CacheState.WARM)
    assert_that(opened).is_length(1)
    fd, flags = opened[0]
    for flag in ("O_DIRECTORY", "O_NOFOLLOW"):
        wanted = getattr(os, flag, 0)
        assert_that(flags & wanted).is_equal_to(wanted)
    assert_that(closed).contains(fd)


def test_no_warning_at_79_9_percent() -> None:
    """A run at 79.9% of its budget is not reported."""
    result = _ran(seconds=47.94, budget=60.0)

    assert_that(build_observation(result)["pct_of_budget"]).is_equal_to(79.9)
    assert_that(build_budget_warnings([result])).is_empty()
    assert_that(render_budget_warning_lines([result])).is_empty()


def test_no_warning_just_below_80_percent_that_rounds_to_80() -> None:
    """47.976s of 60s is 79.96%: it displays as 80.0 and is not reported.

    The measured seconds are compared, not the rounded percentage, so 48.0s
    of the same budget is the first duration that is reported.
    """
    below = _ran(seconds=47.976, budget=60.0)
    at = _ran(seconds=48.0, budget=60.0)

    assert_that(build_observation(below)["pct_of_budget"]).is_equal_to(80.0)
    assert_that(reaches_budget_warning(47.976, 60.0)).is_false()
    assert_that(build_budget_warnings([below])).is_empty()
    assert_that(render_budget_warning_lines([below])).is_empty()

    assert_that(reaches_budget_warning(48.0, 60.0)).is_true()
    assert_that(build_budget_warnings([at])).is_length(1)
    assert_that(render_budget_warning_lines([at])).is_length(1)
    assert_that([w["tool"] for w in build_budget_warnings([below, at])]).is_equal_to(
        ["mypy"],
    )


def test_no_warning_when_only_the_rounded_milliseconds_reach_80_percent() -> None:
    """47.9996s rounds to 48000 ms, which is not what is compared."""
    result = _ran(seconds=47.9996, budget=60.0)

    assert_that(build_observation(result)["duration_ms"]).is_equal_to(48000)
    assert_that(build_budget_warnings([result])).is_empty()


@pytest.mark.parametrize(
    ("seconds", "budget"),
    [(None, 60.0), (48.0, None), (48.0, 0.0), (48.0, -1.0)],
)
def test_no_warning_share_without_a_duration_or_a_positive_budget(
    seconds: float | None,
    budget: float | None,
) -> None:
    """Nothing is reported without both a duration and a positive budget.

    Args:
        seconds: Measured duration, or ``None``.
        budget: Configured timeout, or ``None``.
    """
    assert_that(reaches_budget_warning(seconds, budget)).is_false()


def test_warning_at_exactly_80_percent() -> None:
    """A run at exactly 80.0% of its budget is reported with all four facts."""
    result = _ran(seconds=48.0, budget=60.0)

    assert_that(BUDGET_WARNING_PCT).is_equal_to(80.0)
    assert_that(build_budget_warnings([result])).is_equal_to(
        [
            {
                "tool": "mypy",
                "duration_ms": 48000,
                "timeout_budget_s": 60.0,
                "pct_of_budget": 80.0,
                "message": "mypy took 48.00s, 80.0% of its 60s timeout budget",
            },
        ],
    )
    assert_that(render_budget_warning_lines([result])).is_equal_to(
        [
            "Timeout budget warning: mypy took 48.00s, "
            "80.0% of its 60s timeout budget",
        ],
    )


@pytest.mark.parametrize("seconds", [48.01, 59.0, 60.0, 75.0])
def test_warning_above_80_percent(seconds: float) -> None:
    """Every run above the threshold is reported, including past the budget.

    Args:
        seconds: Measured duration against a 60 second budget.
    """
    warnings = build_budget_warnings([_ran(seconds=seconds, budget=60.0)])

    assert_that(warnings).is_length(1)
    assert_that(warnings[0]["pct_of_budget"]).is_greater_than_or_equal_to(80.0)


def test_timed_out_run_is_warned_about() -> None:
    """A timeout used its whole budget, so it is in the warnings too."""
    result = ToolResult(
        name="mypy",
        success=False,
        timed_out=True,
        output="timed out",
        duration_seconds=60.2,
        run_facts=RunFacts(timeout_budget_seconds=60.0),
    )

    assert_that([w["tool"] for w in build_budget_warnings([result])]).is_equal_to(
        ["mypy"],
    )


def test_warning_changes_neither_the_result_nor_its_budget() -> None:
    """Building warnings is read-only: same result, same budget, every time."""
    result = _ran(seconds=59.0, budget=60.0)
    facts = result.run_facts

    first = build_budget_warnings([result])
    second = build_budget_warnings([result])

    assert_that(first).is_equal_to(second)
    assert_that(result.run_facts).is_same_as(facts)
    assert_that(first[0]["timeout_budget_s"]).is_equal_to(60.0)
    assert_that(result.success).is_true()


def test_profile_payload_keeps_existing_keys_and_adds_versioned_observations() -> None:
    """The new keys are appended; every key a consumer reads is unchanged."""
    results = [_ran("ruff", 0.5), _ran("mypy", 48.0)]
    before = build_profile_data(results)

    payload = _safe_profile_data(results)

    assert payload is not None
    assert_that(list(payload)).is_equal_to(
        [*before, "observations_version", "observations", "budget_warnings"],
    )
    for key, value in before.items():
        assert_that(payload).contains_entry({key: value})
    assert_that(payload["observations_version"]).is_equal_to(OBSERVATIONS_VERSION)
    assert_that(OBSERVATIONS_VERSION).is_equal_to(1)
    assert_that([o["tool"] for o in payload["observations"]]).is_equal_to(
        ["ruff", "mypy"],
    )
    assert_that([w["tool"] for w in payload["budget_warnings"]]).is_equal_to(["mypy"])


def test_renderer_profile_payload_carries_observations() -> None:
    """The payload the renderer attaches under ``profile`` has the new keys."""
    payload = _safe_profile_data([_ran("mypy", 48.0)])

    assert_that(payload).is_not_none()
    assert_that(payload).contains_key("tools", "observations", "budget_warnings")


def test_timing_summary_appends_warnings_after_the_existing_keys() -> None:
    """``summary`` gains one key, after the three timing keys it already had."""
    results = [_ran("mypy", 48.0)]
    before = build_timing_summary(results)

    summary = build_run_timing_summary(results)

    assert_that(list(summary)).is_equal_to([*before, "timeout_budget_warnings"])
    assert_that(summary["timeout_budget_warnings"]).is_length(1)


def test_timing_summary_warning_list_is_empty_without_warnings() -> None:
    """The key is always present, so a consumer can read it unconditionally."""
    summary = build_run_timing_summary([_ran("ruff", 0.5)])

    assert_that(summary["timeout_budget_warnings"]).is_empty()


def test_per_tool_json_object_is_unchanged_by_run_facts() -> None:
    """Run facts add nothing to ``results[]`` or to the base summary."""
    plain = ToolResult(name="mypy", success=True, duration_seconds=48.0)
    with_facts = _ran("mypy", 48.0)

    assert_that(serialize_tool_result(with_facts, action=Action.CHECK)).is_equal_to(
        serialize_tool_result(plain, action=Action.CHECK),
    )
    assert_that(
        create_json_output(
            action=Action.CHECK,
            results=[with_facts],
            total_issues=0,
            total_fixed=0,
            total_remaining=0,
            exit_code=0,
        ),
    ).is_equal_to(
        create_json_output(
            action=Action.CHECK,
            results=[plain],
            total_issues=0,
            total_fixed=0,
            total_remaining=0,
            exit_code=0,
        ),
    )


def test_profile_report_ends_with_the_warning_lines() -> None:
    """The human ``--profile`` report names the run that neared its budget."""
    report = _safe_profile_report([_ran("ruff", 0.5), _ran("mypy", 48.0)])

    assert_that(report).contains("Performance Profile")
    assert_that(report).contains(
        "Timeout budget warning: mypy took 48.00s, 80.0% of its 60s timeout budget",
    )
    assert_that(report).does_not_contain("Timeout budget warning: ruff")


def test_profile_report_has_no_warning_section_below_the_threshold() -> None:
    """A run with headroom leaves the report as it was."""
    report = _safe_profile_report([_ran("mypy", 47.94)])

    assert_that(report).does_not_contain("Timeout budget warning")


def test_console_warning_lines_survive_a_broken_builder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failure while building warnings never reaches the run.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """

    def _boom(results: list[ToolResult]) -> list[str]:
        raise RuntimeError("boom")

    monkeypatch.setattr(
        "lintro.utils.run_observations.render_budget_warning_lines",
        _boom,
    )

    assert_that(_safe_budget_warning_lines([_ran("mypy", 59.0)])).is_empty()
