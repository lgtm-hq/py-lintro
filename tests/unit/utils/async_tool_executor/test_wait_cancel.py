"""A cancelled parallel dispatch wakes the waits in its workers (#3543)."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any, cast

import pytest
from assertpy import assert_that

from lintro.enums.action import Action
from lintro.models.core.tool_result import ToolResult
from lintro.plugins.base import BaseToolPlugin
from lintro.utils.async_tool_executor import AsyncToolExecutor
from lintro.utils.wait_cancel import pause, waits_cancelled

from .conftest import MockToolDefinition, MockToolPlugin

#: How long the tool's wait would last without the cancellation.
_LONG = 30.0


def test_a_cancelled_dispatch_wakes_a_waiting_worker_until_shutdown() -> None:
    """Cancellation wakes the worker; the flag holds until the pool stops."""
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

    assert_that(waits_cancelled()).is_true()
    started = time.monotonic()
    executor.shutdown()

    assert_that(time.monotonic() - started).is_less_than(_LONG / 3)
    assert_that(woken).is_equal_to([True])
    assert_that(waits_cancelled()).is_false()
