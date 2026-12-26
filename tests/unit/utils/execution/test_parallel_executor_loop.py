"""Tests for loop-aware execution in the parallel executor.

Verify that ``run_tools_parallel`` works both from a normal synchronous
context (CLI path) and from within an already-running event loop (embedded /
library usage), never raising the nested-loop ``RuntimeError``.
"""

from __future__ import annotations

import asyncio
import signal
import sys
from typing import Any, cast

import pytest
from assertpy import assert_that

import lintro.utils.async_tool_executor as async_module
import lintro.utils.execution.parallel_executor as parallel_module
from lintro.enums.action import Action
from lintro.models.core.tool_outcome import (
    Checked,
    FixPartial,
    FixUnmeasured,
    ToolOutcome,
)
from lintro.models.core.tool_result import ToolResult
from lintro.tools import tool_manager
from lintro.utils.execution.parallel_executor import (
    _run_coroutine_blocking,
    run_tools_parallel,
)
from lintro.utils.unified_config import UnifiedConfigManager


class _FakeExecutor:
    """Minimal stand-in for ``AsyncToolExecutor`` avoiding real tool runs."""

    def __init__(self, max_workers: int) -> None:
        """Store the requested worker count.

        Args:
            max_workers: Maximum parallel workers (unused by the fake).
        """
        self.max_workers = max_workers
        self.shutdown_called = False

    async def run_tools_parallel(
        self,
        tools: list[tuple[str, Any]],
        paths: list[str],
        action: Action,
        on_result: Any = None,
        max_fix_retries: int = 3,
        cancel: Any = None,
    ) -> list[tuple[str, ToolResult]]:
        """Return a successful result for each tool without subprocess work.

        Args:
            tools: List of ``(tool_name, tool)`` tuples.
            paths: Paths to process (unused).
            action: Action to perform (unused).
            on_result: Optional per-tool completion callback.
            max_fix_retries: Fix retry budget (unused).
            cancel: The run's interruption event (unused).

        Returns:
            A ``(tool_name, ToolResult)`` tuple for each input tool.
        """
        out: list[tuple[str, ToolResult]] = []
        for name, _tool in tools:
            result = ToolResult(
                name=name,
                success=True,
                output="ok",
                issues_count=0,
            )
            if on_result is not None:
                on_result(name, result)
            out.append((name, result))
        return out

    def shutdown(self) -> None:
        """Record that shutdown was requested."""
        self.shutdown_called = True


@pytest.fixture
def patched_parallel(monkeypatch: pytest.MonkeyPatch) -> None:
    """Patch heavy collaborators so ``run_tools_parallel`` stays deterministic.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr(async_module, "AsyncToolExecutor", _FakeExecutor)
    monkeypatch.setattr(
        tool_manager,
        "get_parallel_batches",
        lambda tools, **_kwargs: [list(tools)],
    )
    monkeypatch.setattr(
        tool_manager,
        "get_tool",
        lambda name: object(),
    )
    monkeypatch.setattr(
        parallel_module,
        "configure_tool_for_execution",
        lambda **kwargs: kwargs["tool"],
    )


def _invoke() -> list[ToolResult]:
    """Call ``run_tools_parallel`` with a single mock tool.

    Returns:
        The list of ``ToolResult`` objects produced by the executor.
    """
    return run_tools_parallel(
        tools_to_run=["mock_tool"],
        paths=["."],
        action=Action.CHECK,
        config_manager=cast(UnifiedConfigManager, object()),
        tool_option_dict={},
        exclude=None,
        include_venv=False,
        selected_tools=set(),
        max_workers=2,
    )


def test_parallel_executor_from_sync_context(patched_parallel: None) -> None:
    """The executor runs normally from a synchronous context.

    Args:
        patched_parallel: Fixture patching heavy collaborators.
    """
    results = _invoke()

    assert_that(results).is_length(1)
    assert_that(results[0].name).is_equal_to("mock_tool")
    assert_that(results[0].success).is_true()


def test_parallel_executor_inside_running_loop(patched_parallel: None) -> None:
    """The executor returns results when a loop is already running.

    Args:
        patched_parallel: Fixture patching heavy collaborators.
    """

    async def caller() -> list[ToolResult]:
        # A loop is running in this thread; the executor must not crash.
        return _invoke()

    results = asyncio.run(caller())

    assert_that(results).is_length(1)
    assert_that(results[0].name).is_equal_to("mock_tool")
    assert_that(results[0].success).is_true()


def test_run_coroutine_blocking_from_sync_context() -> None:
    """The helper runs a coroutine directly when no loop is running."""

    async def coro() -> int:
        return 21 * 2

    assert_that(_run_coroutine_blocking(coro())).is_equal_to(42)


def test_run_coroutine_blocking_inside_running_loop() -> None:
    """The helper offloads to a worker thread when a loop is running."""

    async def coro() -> str:
        return "done"

    async def caller() -> str:
        return _run_coroutine_blocking(coro())

    assert_that(asyncio.run(caller())).is_equal_to("done")


@pytest.mark.parametrize("action", [Action.CHECK, Action.FIX])
def test_parallel_executor_records_a_failed_result_for_an_uninitializable_tool(
    monkeypatch: pytest.MonkeyPatch,
    action: Action,
) -> None:
    """A tool that cannot be configured fails alone; its batch mate still runs.

    Before #1742 post-check filtering usually left one tool in the main list,
    so the sequential loop handled init failures and this branch was never
    reached. With every selected tool in one list the parallel dispatcher owns
    that case, and must degrade the tool rather than abort the run.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        action: Whether the initialization failure prevents checks or mutation.
    """
    monkeypatch.setattr(async_module, "AsyncToolExecutor", _FakeExecutor)
    monkeypatch.setattr(
        tool_manager,
        "get_parallel_batches",
        lambda tools, **_kwargs: [list(tools)],
    )
    monkeypatch.setattr(tool_manager, "get_tool", lambda name: object())

    def _configure(**kwargs: Any) -> Any:
        """Fail for ruff only.

        Args:
            **kwargs: Keyword arguments the production helper receives.

        Returns:
            The tool, for every name that is not ruff.

        Raises:
            ValueError: When the tool being configured is ruff.
        """
        if kwargs["tool_name"] == "ruff":
            raise ValueError("ruff is not installed")
        return kwargs["tool"]

    monkeypatch.setattr(
        parallel_module,
        "configure_tool_for_execution",
        _configure,
    )

    results = run_tools_parallel(
        tools_to_run=["ruff", "yamllint"],
        paths=["."],
        action=action,
        config_manager=cast(UnifiedConfigManager, object()),
        tool_option_dict={},
        exclude=None,
        include_venv=False,
        selected_tools={"ruff", "yamllint"},
        max_workers=2,
    )

    by_name = {result.name: result for result in results}
    assert_that(sorted(by_name)).is_equal_to(["ruff", "yamllint"])
    assert_that(by_name["ruff"].success).is_false()
    assert_that(by_name["ruff"].output).is_not_none().contains(
        "Failed to initialize tool",
    )
    assert_that(by_name["ruff"].outcome).is_equal_to(
        ToolOutcome(
            Checked(False),
            FixUnmeasured("tool crashed") if action == Action.FIX else FixPartial(),
        ),
    )
    assert_that(by_name["ruff"].fixed_issues_count).is_none()
    assert_that(by_name["ruff"].remaining_issues_count).is_none()
    # Stamped so a crashed tool still appears in ``--profile``.
    assert_that(by_name["ruff"].duration_seconds).is_not_none()
    assert_that(by_name["yamllint"].success).is_true()


def test_parallel_executor_survives_a_batch_where_every_tool_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A batch left with no usable tool is skipped, not dispatched empty.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr(async_module, "AsyncToolExecutor", _FakeExecutor)
    monkeypatch.setattr(
        tool_manager,
        "get_parallel_batches",
        lambda tools, **_kwargs: [list(tools)],
    )

    def _raise(name: str) -> object:
        """Fail to resolve every tool.

        Args:
            name: Tool name being resolved.

        Returns:
            Never returns; the call always raises.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError(f"{name} not available")

    monkeypatch.setattr(tool_manager, "get_tool", _raise)
    monkeypatch.setattr(
        parallel_module,
        "configure_tool_for_execution",
        lambda **kwargs: kwargs["tool"],
    )

    results = run_tools_parallel(
        tools_to_run=["ruff", "black"],
        paths=["."],
        action=Action.CHECK,
        config_manager=cast(UnifiedConfigManager, object()),
        tool_option_dict={},
        exclude=None,
        include_venv=False,
        selected_tools={"ruff", "black"},
        max_workers=2,
    )

    by_name = {result.name: result for result in results}
    assert_that(sorted(by_name)).is_equal_to(["black", "ruff"])
    for name in ("black", "ruff"):
        assert_that(by_name[name].success).is_false()
        assert_that(by_name[name].output).is_not_none().contains(
            "Failed to initialize tool",
        )
        assert_that(by_name[name].duration_seconds).is_not_none()


@pytest.mark.parametrize(
    "error",
    [OSError, KeyError, RuntimeError, AttributeError],
    ids=lambda error: error.__name__,
)
def test_plugin_configuration_error_fails_only_that_tool(
    monkeypatch: pytest.MonkeyPatch,
    error: type[Exception],
) -> None:
    """A plugin error while configuring a tool fails that tool, not the run.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        error: Exception the plugin raises while its options are applied.
    """
    monkeypatch.setattr(async_module, "AsyncToolExecutor", _FakeExecutor)
    monkeypatch.setattr(
        tool_manager,
        "get_parallel_batches",
        lambda tools, **_kwargs: [list(tools)],
    )
    monkeypatch.setattr(tool_manager, "get_tool", lambda name: name)

    def _configure(**kwargs: Any) -> object:
        """Fail to configure Ruff and pass every other tool through.

        Args:
            **kwargs: ``configure_tool_for_execution`` arguments.

        Returns:
            The unconfigured tool for tools other than Ruff.

        Raises:
            error: When configuring Ruff.
        """
        if kwargs["tool_name"] == "ruff":
            raise error("plugin storage unavailable")
        return kwargs["tool"]

    monkeypatch.setattr(parallel_module, "configure_tool_for_execution", _configure)

    results = run_tools_parallel(
        tools_to_run=["ruff", "black"],
        paths=["."],
        action=Action.CHECK,
        config_manager=cast(UnifiedConfigManager, object()),
        tool_option_dict={},
        exclude=None,
        include_venv=False,
        selected_tools={"ruff", "black"},
        max_workers=2,
    )

    by_name = {result.name: result for result in results}
    assert_that(by_name["black"].success).is_true()
    assert_that(by_name["ruff"].success).is_false()
    assert_that(by_name["ruff"].output).is_not_none().contains(
        f"{error.__name__}: ",
        "plugin storage unavailable",
    )


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_parallel_dispatch_guards_worker_process_trees(
    monkeypatch: pytest.MonkeyPatch,
    patched_parallel: None,
) -> None:
    """``SIGTERM`` is handled while a batch runs, and restored afterwards.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        patched_parallel: Fixture patching heavy collaborators.
    """
    during: list[object] = []

    class _Recording(_FakeExecutor):
        async def run_tools_parallel(
            self,
            *args: Any,
            **kwargs: Any,
        ) -> list[tuple[str, ToolResult]]:
            during.append(signal.getsignal(signal.SIGTERM))
            return await super().run_tools_parallel(*args, **kwargs)

    monkeypatch.setattr(async_module, "AsyncToolExecutor", _Recording)
    previous = signal.signal(signal.SIGTERM, signal.SIG_DFL)
    try:
        _invoke()
        after = signal.getsignal(signal.SIGTERM)
    finally:
        signal.signal(signal.SIGTERM, previous)

    assert_that(during[0]).is_not_equal_to(signal.SIG_DFL)
    assert_that(after).is_equal_to(signal.SIG_DFL)
