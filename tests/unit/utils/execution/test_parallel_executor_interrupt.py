"""Ctrl-C in a parallel run wakes the waits in its workers (#3543).

``KeyboardInterrupt`` reaches the main thread only. ``run_tools_parallel``
gives each run its own interruption event (:mod:`lintro.utils.wait_cancel`)
and sets it before it waits for the workers, so a worker waiting for an npx
lock stops at once. The next run gets a fresh event.
"""

from __future__ import annotations

import signal
import sys
import threading
import time
from typing import Any, cast

import pytest
from assertpy import assert_that

import lintro.utils.async_tool_executor as async_module
import lintro.utils.execution.parallel_executor as parallel_module
from lintro.enums.action import Action
from lintro.models.core.tool_result import ToolResult
from lintro.tools import tool_manager
from lintro.utils.execution.parallel_executor import run_tools_parallel
from lintro.utils.unified_config import UnifiedConfigManager
from lintro.utils.wait_cancel import pause, waits_cancelled

#: How long the stand-in tool's wait would last without the interruption.
_LONG = 30.0


class _RecordingExecutor:
    """Stand-in for ``AsyncToolExecutor`` that sees the run's event at shutdown."""

    #: The interruption event each dispatch was handed.
    events: list[threading.Event] = []

    #: Whether the last dispatch's event was set when each instance shut down.
    set_at_shutdown: list[bool] = []

    #: What the batch dispatch raises, or None to finish normally.
    raises: type[BaseException] | None = None

    def __init__(self, max_workers: int) -> None:
        """Ignore the worker count.

        Args:
            max_workers: Maximum parallel workers (unused).
        """

    async def run_tools_parallel(
        self,
        tools: list[tuple[str, Any]],
        cancel: threading.Event,
        **_kwargs: Any,
    ) -> list[tuple[str, ToolResult]]:
        """Raise the configured interruption, or pass every tool.

        Args:
            tools: List of ``(tool_name, tool)`` tuples.
            cancel: The run's interruption event.
            **_kwargs: Remaining dispatch arguments (unused).

        Returns:
            A passing result per tool.

        Raises:
            KeyboardInterrupt: Configured, as Ctrl-C raises it.
            SystemExit: Configured, as an exit raises it.
        """
        self.events.append(cancel)
        if self.raises is KeyboardInterrupt:
            raise KeyboardInterrupt
        if self.raises is SystemExit:
            raise SystemExit(1)
        return [(name, ToolResult(name=name, success=True)) for name, _ in tools]

    def shutdown(self) -> None:
        """Record whether the run's event was set while the workers stopped."""
        self.set_at_shutdown.append(self.events[-1].is_set())


@pytest.fixture
def recording(monkeypatch: pytest.MonkeyPatch) -> type[_RecordingExecutor]:
    """Run ``run_tools_parallel`` on the recording executor, one batch.

    Args:
        monkeypatch: Scoped overrides of the executor and tool lookup.

    Returns:
        The executor class, its records cleared.
    """
    monkeypatch.setattr(_RecordingExecutor, "events", [])
    monkeypatch.setattr(_RecordingExecutor, "set_at_shutdown", [])
    monkeypatch.setattr(_RecordingExecutor, "raises", None)
    monkeypatch.setattr(async_module, "AsyncToolExecutor", _RecordingExecutor)
    _one_batch(monkeypatch, tool=object())
    return _RecordingExecutor


def _one_batch(monkeypatch: pytest.MonkeyPatch, *, tool: object) -> None:
    """Make every selected tool *tool*, configured as is, in one batch.

    Args:
        monkeypatch: Scoped overrides of the tool lookup.
        tool: The instance every tool name resolves to.
    """
    monkeypatch.setattr(
        tool_manager,
        "get_parallel_batches",
        lambda tools, **_kwargs: [list(tools)],
    )
    monkeypatch.setattr(tool_manager, "get_tool", lambda name: tool)
    monkeypatch.setattr(
        parallel_module,
        "configure_tool_for_execution",
        lambda **kwargs: kwargs["tool"],
    )


def _run() -> list[ToolResult]:
    """Run two tools through ``run_tools_parallel``.

    Returns:
        The results.
    """
    return run_tools_parallel(
        tools_to_run=["first", "second"],
        paths=["."],
        action=Action.CHECK,
        config_manager=cast(UnifiedConfigManager, object()),
        tool_option_dict={},
        exclude=None,
        include_venv=False,
        selected_tools=set(),
        max_workers=2,
    )


@pytest.mark.parametrize("interruption", [KeyboardInterrupt, SystemExit])
def test_an_interrupt_sets_the_runs_event_before_shutdown_only(
    recording: type[_RecordingExecutor],
    interruption: type[BaseException],
) -> None:
    """The run's event is set while its workers stop; the next run's is not.

    ``SystemExit`` in the main thread is not Ctrl-C: it never sets the event,
    so the run shuts down exactly as before.

    Args:
        recording: The recording executor.
        interruption: What ends the batch.
    """
    recording.raises = interruption

    with pytest.raises(interruption):
        _run()

    assert_that(recording.set_at_shutdown).is_equal_to(
        [interruption is KeyboardInterrupt],
    )

    recording.raises = None
    results = _run()

    assert_that([result.success for result in results]).is_equal_to([True, True])
    assert_that(recording.set_at_shutdown[-1]).is_false()
    assert_that(recording.events[-1]).is_not_same_as(recording.events[0])


class _WaitingTool:
    """A tool whose check waits, as one waiting for an npx lock does."""

    def __init__(self) -> None:
        """Start with no wait begun."""
        self.waiting = threading.Event()
        self.recorded = threading.Event()
        self.woken: list[bool] = []
        self.definition = type("Definition", (), {"name": "waiting"})()

    def check(self, paths: list[str], options: dict[str, Any]) -> ToolResult:
        """Wait up to :data:`_LONG` seconds unless the run is interrupted.

        Args:
            paths: Paths to check (unused).
            options: Tool options (unused).

        Returns:
            A failed result, which the interrupted run never reports.
        """
        self.waiting.set()
        self.woken.append(pause(_LONG))
        self.recorded.set()
        return ToolResult(name="waiting", success=False)


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="signal.pthread_kill delivers Ctrl-C's SIGINT on POSIX only",
)
def test_ctrl_c_stops_a_parallel_run_whose_worker_waits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SIGINT ends a real parallel run promptly; its worker's wait wakes.

    Args:
        monkeypatch: Scoped overrides of the tool lookup.
    """
    if threading.current_thread() is not threading.main_thread():
        pytest.skip("SIGINT reaches the main thread only")
    tool = _WaitingTool()
    _one_batch(monkeypatch, tool=tool)
    main = cast(int, threading.main_thread().ident)

    def press_ctrl_c() -> None:
        if tool.waiting.wait(timeout=10):
            signal.pthread_kill(main, signal.SIGINT)

    presser = threading.Thread(target=press_ctrl_c, daemon=True)
    presser.start()
    started = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        _run()
    ended = time.monotonic() - started
    presser.join(timeout=10)

    assert_that(ended).is_less_than(_LONG / 3)
    # Ctrl-C can land while the pool is still registering a worker, and its
    # shutdown then returns a moment before that worker is done (#4018).
    assert_that(tool.recorded.wait(timeout=_LONG / 3)).is_true()
    assert_that(tool.woken).contains(True)
    # Nothing outlives the interrupted run: a later wait sleeps in full.
    assert_that(waits_cancelled()).is_false()
    paused = time.monotonic()
    assert_that(pause(0.05)).is_false()
    assert_that(time.monotonic() - paused).is_greater_than_or_equal_to(0.05)
