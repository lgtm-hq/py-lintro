"""Tests for how the facts of a tool run reach its result (#3829)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from assertpy import assert_that

from lintro.enums.action import Action
from lintro.enums.cache_state import CacheState
from lintro.models.core.run_facts import RunFacts
from lintro.models.core.tool_result import ToolResult
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.execution_preparation import PreparedExecution
from lintro.tools.core import snapshots
from lintro.tools.mypy.definition import MypyPlugin
from lintro.utils.async_tool_executor import AsyncToolExecutor
from lintro.utils.execution.run_facts import with_run_facts
from lintro.utils.run_observations import build_observation
from lintro.utils.tool_snapshots import below_minimum_result

_RESULT = ToolResult(name="fake", success=True, duration_seconds=1.0)


@dataclass
class _Tool:
    """Minimal stand-in for a configured tool.

    Attributes:
        options: Configured options.
        definition: Object carrying ``name`` and ``default_timeout``.
        run_facts: Facts a prepared run recorded, if any.
    """

    options: dict[str, Any] = field(default_factory=dict)
    definition: Any = field(
        default_factory=lambda: SimpleNamespace(name="fake", default_timeout=30),
    )
    run_facts: RunFacts | None = None

    def check(self, paths: list[str], options: dict[str, Any]) -> ToolResult:
        """Return a clean result.

        Args:
            paths: Paths to check (ignored).
            options: Check options (ignored).

        Returns:
            A successful result.
        """
        return _RESULT


def test_prepared_facts_are_copied_onto_the_result() -> None:
    """A tool that prepared its run reports exactly what it recorded."""
    facts = RunFacts(
        timeout_budget_seconds=45.0,
        tool_version="1.2.3",
        file_count=9,
        cache_state=CacheState.WARM,
    )

    result = with_run_facts(_Tool(run_facts=facts), _RESULT)

    assert_that(result.run_facts).is_same_as(facts)


def test_unprepared_tool_reports_its_configured_timeout_only() -> None:
    """Without a prepared run only the timeout is known; nothing is guessed."""
    result = with_run_facts(_Tool(options={"timeout": 120}), _RESULT)

    assert_that(result.run_facts).is_equal_to(RunFacts(timeout_budget_seconds=120.0))
    assert_that(result.run_facts).has_cache_state(CacheState.UNKNOWN)


def test_unset_timeout_option_falls_back_to_the_definition_default() -> None:
    """The definition default is the budget when no option overrides it."""
    result = with_run_facts(_Tool(), _RESULT)

    assert_that(result.run_facts).is_equal_to(RunFacts(timeout_budget_seconds=30.0))


@pytest.mark.parametrize(
    "timeout",
    [0, -1, True, "60", float("inf"), float("nan")],
    ids=["zero", "negative", "bool", "text", "inf", "nan"],
)
def test_unusable_timeout_leaves_the_result_without_facts(timeout: object) -> None:
    """A value that is no finite positive number is not reported as a budget.

    Args:
        timeout: Invalid timeout option.
    """
    result = with_run_facts(_Tool(options={"timeout": timeout}), _RESULT)

    assert_that(result).is_same_as(_RESULT)


def test_unconfigured_tool_leaves_the_result_unchanged() -> None:
    """A tool that could not be configured contributes no facts."""
    assert_that(with_run_facts(None, _RESULT)).is_same_as(_RESULT)


def test_existing_facts_are_kept() -> None:
    """Facts already on a result are never overwritten."""
    facts = RunFacts(timeout_budget_seconds=5.0)
    result = ToolResult(name="fake", success=True, run_facts=facts)

    kept = with_run_facts(_Tool(options={"timeout": 999}), result)

    assert_that(kept.run_facts).is_same_as(facts)


def test_async_executor_attaches_facts_without_touching_the_timeout() -> None:
    """The parallel path reports the configured timeout and leaves it as set."""
    tool = _Tool(options={"timeout": 60})
    executor = AsyncToolExecutor(max_workers=1)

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

    assert_that(result.run_facts).is_equal_to(RunFacts(timeout_budget_seconds=60.0))
    assert_that(tool.options).is_equal_to({"timeout": 60})


def _prepare(
    plugin: MypyPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    version: str | None = "1.19.0",
) -> None:
    """Prepare a two-file run of ``plugin`` without probing a binary.

    Args:
        plugin: Plugin under test.
        tmp_path: Project directory.
        monkeypatch: Pytest monkeypatch fixture.
        version: Version the version gate is said to have read.
    """
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("y = 2\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "lintro.plugins.execution_preparation.verify_tool_version",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "lintro.plugins.execution_preparation.cached_tool_version",
        lambda *args, **kwargs: version,
    )
    prepared = plugin.prepare([str(tmp_path)], {})
    assert_that(prepared).is_instance_of(PreparedExecution)


def test_prepared_run_records_timeout_version_and_file_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Execution preparation records the facts of the run it resolved.

    Args:
        tmp_path: Temporary project directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    plugin = MypyPlugin()
    plugin.set_options(timeout=75)

    _prepare(plugin, tmp_path, monkeypatch)

    assert_that(plugin.run_facts).is_equal_to(
        RunFacts(
            timeout_budget_seconds=75.0,
            tool_version="1.19.0",
            file_count=2,
            cache_state=CacheState.UNKNOWN,
        ),
    )
    assert_that(plugin.options["timeout"]).is_equal_to(75)


def test_unread_version_is_reported_as_none(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A version the gate did not read stays null.

    Args:
        tmp_path: Temporary project directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    plugin = MypyPlugin()

    _prepare(plugin, tmp_path, monkeypatch, version=None)

    assert_that(plugin.run_facts).is_not_none()
    assert_that(plugin.run_facts).has_tool_version(None)


def test_execution_copy_starts_without_facts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One run's facts never leak into the next run's copy of the plugin.

    Args:
        tmp_path: Temporary project directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    plugin = MypyPlugin()
    _prepare(plugin, tmp_path, monkeypatch)

    assert_that(plugin.copy_for_execution().run_facts).is_none()


@pytest.mark.parametrize(
    ("populate", "expected"),
    [(False, CacheState.COLD), (True, CacheState.WARM)],
    ids=["cold", "warm"],
)
def test_mypy_reads_the_state_of_its_configured_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    populate: bool,
    expected: CacheState,
) -> None:
    """With ``cache_dir`` set, mypy's cache state is read before the run.

    Args:
        tmp_path: Temporary project directory.
        monkeypatch: Pytest monkeypatch fixture.
        populate: Whether the cache directory already holds an entry.
        expected: Expected cache state.
    """
    if populate:
        cache = tmp_path / "mypy-cache" / "3.13"
        cache.mkdir(parents=True)
        (cache / "a.meta.json").write_text("{}", encoding="utf-8")
    plugin = MypyPlugin()
    plugin.set_options(cache_dir="mypy-cache")

    _prepare(plugin, tmp_path, monkeypatch)

    assert_that(plugin.run_facts).has_cache_state(expected)


def test_mypy_reads_a_home_relative_cache_dir_where_mypy_uses_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``~`` cache directory is expanded the way the mypy command expands it.

    The command passes ``cache_dir`` through ``option_path_value``, so mypy
    writes below the home directory. Reading a literal ``~`` directory below
    the working directory would report a populated cache as cold.

    Args:
        tmp_path: Temporary directory holding the project and the home.
        monkeypatch: Pytest monkeypatch fixture.
    """
    home = tmp_path / "home"
    project = tmp_path / "project"
    project.mkdir()
    cache = home / ".cache" / "mypy" / "3.13"
    cache.mkdir(parents=True)
    (cache / "a.meta.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    plugin = MypyPlugin()
    plugin.set_options(cache_dir="~/.cache/mypy")

    _prepare(plugin, project, monkeypatch)

    assert_that(plugin._build_command(files=["a.py"])).contains(
        str(home / ".cache" / "mypy"),
    )
    assert_that(plugin.run_facts).has_cache_state(CacheState.WARM)
    assert_that((project / "~").exists()).is_false()


def test_version_refused_tool_keeps_the_version_the_gate_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A tool refused for its version still reports that version.

    The gate read the installed version before refusing it, so the
    observation of the refused run carries it next to the configured timeout.

    Args:
        tmp_path: Temporary project directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    refused = below_minimum_result(
        name="mypy",
        reason="mypy 1.0.0 is below minimum 1.19.0",
        detail="mypy 1.0.0 is below minimum 1.19.0.",
        strict=False,
    )
    monkeypatch.setattr(
        "lintro.plugins.execution_preparation.verify_tool_version",
        lambda *args, **kwargs: refused,
    )
    monkeypatch.setattr(
        "lintro.plugins.execution_preparation.cached_tool_version",
        lambda *args, **kwargs: "1.0.0",
    )
    plugin = MypyPlugin()
    plugin.set_options(timeout=75)

    prepared = plugin.prepare([str(tmp_path)], {})

    assert_that(prepared).is_instance_of(ToolResult)
    result = with_run_facts(plugin, cast(ToolResult, prepared))
    assert_that(result.run_facts).is_equal_to(
        RunFacts(timeout_budget_seconds=75.0, tool_version="1.0.0"),
    )
    observation = build_observation(result)
    assert_that(observation["version"]).is_equal_to("1.0.0")
    assert_that(observation["timeout_budget_s"]).is_equal_to(75.0)
    assert_that(observation["outcome"]).is_equal_to("skipped")


def test_refusal_without_a_read_version_carries_no_facts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing tool has no version, so its early result is left as it was.

    Args:
        tmp_path: Temporary project directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    refused = below_minimum_result(
        name="mypy",
        reason="mypy not found",
        detail="mypy not found.",
        strict=False,
    )
    monkeypatch.setattr(
        "lintro.plugins.execution_preparation.verify_tool_version",
        lambda *args, **kwargs: refused,
    )
    monkeypatch.setattr(
        "lintro.plugins.execution_preparation.cached_tool_version",
        lambda *args, **kwargs: None,
    )

    prepared = MypyPlugin().prepare([str(tmp_path)], {})

    assert_that(prepared).is_same_as(refused)


def test_mypy_cache_state_is_unknown_without_a_configured_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A populated default cache directory is not read as warm.

    Mypy's own configuration may point the cache elsewhere, so the default
    location proves nothing.

    Args:
        tmp_path: Temporary project directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    default_cache = tmp_path / ".mypy_cache" / "3.13"
    default_cache.mkdir(parents=True)
    (default_cache / "a.meta.json").write_text("{}", encoding="utf-8")
    plugin = MypyPlugin()

    _prepare(plugin, tmp_path, monkeypatch)

    assert_that(plugin.run_facts).has_cache_state(CacheState.UNKNOWN)


def test_cached_tool_version_reads_memory_and_never_probes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The version comes from the snapshot already held; nothing is spawned.

    Args:
        tmp_path: Temporary cache root.
        monkeypatch: Pytest monkeypatch fixture.
    """

    def _no_probe(*args: object, **kwargs: object) -> None:
        raise AssertionError("must not probe")

    monkeypatch.setattr(snapshots, "probe_all_tools", _no_probe)
    cache_file = snapshots._cache_file_path(cache_root=tmp_path)
    held = cast(Any, SimpleNamespace(version="1.19.0"))
    monkeypatch.setitem(snapshots._memory_caches, cache_file, {"mypy": held})

    assert_that(
        snapshots.cached_tool_version("MyPy", cache_root=tmp_path),
    ).is_equal_to("1.19.0")
    assert_that(
        snapshots.cached_tool_version("ruff", cache_root=tmp_path),
    ).is_none()
    assert_that(
        snapshots.cached_tool_version("mypy", cache_root=tmp_path / "other"),
    ).is_none()
