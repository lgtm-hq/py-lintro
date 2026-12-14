"""A cancelled dispatch wakes the waits of its own workers only (#3543).

Each dispatch owns an interruption event (:mod:`lintro.utils.wait_cancel`).
Cancelling one wakes its workers at once; an overlapping dispatch keeps
waiting, and nothing is left set for a later sequential wait, whether or not
the cancelled executor is ever shut down.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import threading
import time
from pathlib import Path
from typing import Any, cast

import pytest
from assertpy import assert_that

from lintro.enums.action import Action
from lintro.models.core.tool_result import ToolResult
from lintro.plugins.base import BaseToolPlugin
from lintro.utils import npx_install_lock
from lintro.utils.async_tool_executor import AsyncToolExecutor
from lintro.utils.npx_install_lock import NpxInstallLockTimeoutError, install_lock
from lintro.utils.wait_cancel import pause, waits_cancelled

from .conftest import MockToolDefinition, MockToolPlugin

#: How long a wait would last without the cancellation.
_LONG = 30.0

#: How long a woken worker may take to finish.
_PROMPT = 1.0


class _LockWaiter:
    """A tool whose check takes the per-pin install lock, as an npx run does."""

    def __init__(self, name: str, cache: Path) -> None:
        """Remember the pin to lock.

        Args:
            name: Tool name.
            cache: Per-pin cache whose lock the check takes.
        """
        self.plugin = MockToolPlugin(definition=MockToolDefinition(name=name))
        self.cache = cache
        self.raised: list[BaseException] = []
        self.done = threading.Event()
        object.__setattr__(self.plugin, "check", self.check)

    def check(
        self,
        paths: list[str],
        options: dict[str, Any] | None = None,
    ) -> ToolResult:
        """Wait up to :data:`_LONG` seconds for the lock, then pass.

        Args:
            paths: Paths to check (unused).
            options: Tool options (unused).

        Returns:
            A passing result once the lock is held.

        Raises:
            NpxInstallLockTimeoutError: The wait was interrupted.
        """
        try:
            with install_lock(
                self.cache,
                shared=True,
                deadline=time.monotonic() + _LONG,
            ):
                return ToolResult(name=self.plugin.definition.name, success=True)
        except NpxInstallLockTimeoutError as exc:
            self.raised.append(exc)
            raise
        finally:
            self.done.set()

    def dispatch(self, executor: AsyncToolExecutor) -> asyncio.Future[Any]:
        """Start this tool alone in its own dispatch on *executor*.

        Args:
            executor: The executor to dispatch on.

        Returns:
            The dispatch, running.
        """
        name = self.plugin.definition.name
        return asyncio.ensure_future(
            executor.run_tools_parallel(
                tools=[(name, cast(BaseToolPlugin, self.plugin))],
                paths=["."],
                action=Action.CHECK,
            ),
        )


def _waiters(monkeypatch: pytest.MonkeyPatch, count: int) -> threading.Event:
    """Report once *count* threads are pausing in the install-lock wait.

    Args:
        monkeypatch: Scoped override of the lock module's pause.
        count: Number of distinct waiting threads to wait for.

    Returns:
        Set once that many threads have paused.
    """
    threads: set[int] = set()
    guard = threading.Lock()
    ready = threading.Event()

    def recorded(seconds: float) -> bool:
        with guard:
            threads.add(threading.get_ident())
            if len(threads) >= count:
                ready.set()
        return pause(seconds)

    monkeypatch.setattr(npx_install_lock, "pause", recorded)
    return ready


def test_cancelling_one_dispatch_leaves_an_overlapping_one_waiting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dispatch A's cancellation never reaches dispatch B on the same lock.

    Args:
        tmp_path: Temporary directory provided by pytest.
        monkeypatch: Scoped override of the lock module's pause.
    """
    cache = tmp_path / "prettier@3.9.4"
    first, second = _LockWaiter("first", cache), _LockWaiter("second", cache)
    both_waiting = _waiters(monkeypatch, 2)
    executors = (AsyncToolExecutor(max_workers=1), AsyncToolExecutor(max_workers=1))
    holder = contextlib.ExitStack()
    holder.enter_context(install_lock(cache, shared=False, deadline=math.inf))

    async def scenario() -> tuple[object, bool, list[tuple[str, ToolResult]]]:
        cancelled = first.dispatch(executors[0])
        waiting = second.dispatch(executors[1])
        assert_that(await asyncio.to_thread(both_waiting.wait, 10)).is_true()
        cancelled.cancel()
        outcomes: list[object] = await asyncio.gather(
            cancelled,
            return_exceptions=True,
        )
        first_ended = await asyncio.to_thread(first.done.wait, _PROMPT)
        executors[0].shutdown()
        # A has stopped and been cleaned up; B is still waiting for the lock.
        assert_that(waiting.done()).is_false()
        assert_that(second.done.is_set()).is_false()
        holder.close()
        return outcomes[0], first_ended, await asyncio.wait_for(waiting, 10)

    try:
        outcome: object
        outcome, first_ended, results = asyncio.run(scenario())
    finally:
        holder.close()
        for executor in executors:
            executor.shutdown()

    assert_that(outcome).is_instance_of(asyncio.CancelledError)
    assert_that(first_ended).is_true()
    assert_that(first.raised).is_length(1)
    assert_that(str(first.raised[0])).contains("interrupted")
    assert_that(second.raised).is_empty()
    assert_that([(name, result.success) for name, result in results]).is_equal_to(
        [("second", True)],
    )


def test_a_sequential_wait_after_an_unshut_cancelled_dispatch_waits_normally(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nothing a cancelled dispatch set reaches a later wait in this thread.

    The cancelled executor is not shut down before the sequential wait, and
    no fixture resets anything in between.

    Args:
        tmp_path: Temporary directory provided by pytest.
        monkeypatch: Scoped override of the lock module's pause.
    """
    cache = tmp_path / "prettier@3.9.4"
    tool = _LockWaiter("cancelled", cache)
    tool_waiting = _waiters(monkeypatch, 1)
    executor = AsyncToolExecutor(max_workers=1)

    async def cancel_once_waiting() -> object:
        dispatch = tool.dispatch(executor)
        assert_that(await asyncio.to_thread(tool_waiting.wait, 10)).is_true()
        dispatch.cancel()
        ended: list[object] = await asyncio.gather(dispatch, return_exceptions=True)
        return ended[0]

    try:
        with install_lock(cache, shared=False, deadline=math.inf):
            outcome: object = asyncio.run(cancel_once_waiting())
        assert_that(tool.done.wait(_PROMPT)).is_true()

        # A sequential run: another holder keeps the lock briefly, and this
        # thread, with no dispatch bound, waits for it instead of giving up.
        held, release = threading.Event(), threading.Event()

        def hold_briefly() -> None:
            with install_lock(cache, shared=False, deadline=math.inf):
                held.set()
                release.wait(10)

        holder = threading.Thread(target=hold_briefly, daemon=True)
        holder.start()
        assert_that(held.wait(10)).is_true()
        threading.Timer(0.2, release.set).start()
        started = time.monotonic()
        with install_lock(cache, shared=False, deadline=started + _LONG) as lock:
            lock.check()
            waited = time.monotonic() - started
        holder.join(timeout=10)
    finally:
        executor.shutdown()

    assert_that(outcome).is_instance_of(asyncio.CancelledError)
    assert_that(tool.raised).is_length(1)
    assert_that(waits_cancelled()).is_false()
    assert_that(waited).is_greater_than_or_equal_to(0.15)


def test_a_cancelled_dispatch_wakes_a_waiting_worker_at_once() -> None:
    """Cancellation wakes the worker, so the pool shuts down promptly."""
    waiting = threading.Event()
    woken: list[bool] = []
    tool = MockToolPlugin(definition=MockToolDefinition(name="waiting"))

    def waiting_check(
        paths: list[str],
        options: dict[str, Any] | None = None,
    ) -> ToolResult:
        waiting.set()
        woken.append(pause(_LONG))
        return ToolResult(name="waiting", success=False)

    object.__setattr__(tool, "check", waiting_check)
    executor = AsyncToolExecutor(max_workers=2)

    async def cancel_once_waiting() -> None:
        dispatch = asyncio.ensure_future(
            executor.run_tools_parallel(
                tools=[("waiting", cast(BaseToolPlugin, tool))],
                paths=["."],
                action=Action.CHECK,
            ),
        )
        assert_that(await asyncio.to_thread(waiting.wait, 10)).is_true()
        dispatch.cancel()
        await dispatch

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cancel_once_waiting())

    started = time.monotonic()
    executor.shutdown()

    assert_that(time.monotonic() - started).is_less_than(_LONG / 3)
    assert_that(woken).is_equal_to([True])
