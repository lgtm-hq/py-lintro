"""Async tool execution for parallel linting.

This module provides functionality to run multiple linting tools in parallel
using asyncio and ThreadPoolExecutor for subprocess isolation.
"""

from __future__ import annotations

import asyncio
import datetime
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from loguru import logger

from lintro.exceptions.errors import UnsafeCommandError
from lintro.models.core.tool_result import ToolResult
from lintro.utils.execution.run_facts import with_run_facts
from lintro.utils.incremental_record import finish_incremental_run
from lintro.utils.npx_integrity import NpxIntegrityError
from lintro.utils.wait_cancel import run_cancellable

if TYPE_CHECKING:
    from lintro.enums.action import Action
    from lintro.plugins.base import BaseToolPlugin


def _utc_now() -> datetime.datetime:
    """Return the current timezone-aware UTC instant.

    Returns:
        ``datetime.now(UTC)``; a module function so tests can fake it.
    """
    return datetime.datetime.now(datetime.UTC)


@dataclass
class ToolClock:
    """Start and end of one tool run, sampled inside the worker thread.

    The clock starts when a pool worker actually picks the tool up, not when
    the call is submitted, so time spent queued behind other tools never
    counts as this tool's duration (#2335). ``started_at`` (UTC) and the
    monotonic start are sampled together; the duration comes only from the
    monotonic clock, so a wall-clock step cannot change it.

    Attributes:
        started_at: UTC instant the worker started the tool, or ``None`` if
            it never started.
        duration_seconds: Monotonic seconds from worker start to worker end,
            or ``None`` if the tool never started.
    """

    started_at: datetime.datetime | None = None
    duration_seconds: float | None = None
    _started: float | None = field(default=None, repr=False)

    def start(self) -> None:
        """Sample the UTC and monotonic start together."""
        self.started_at = _utc_now()
        self._started = time.monotonic()

    def stop(self) -> None:
        """Record the elapsed monotonic time since :meth:`start`."""
        if self._started is not None:
            self.duration_seconds = time.monotonic() - self._started

    def elapsed(self) -> float | None:
        """Return the measured duration, or the running time so far.

        Returns:
            ``duration_seconds`` once stopped, the time since the start while
            still running, or ``None`` when the tool never started.
        """
        if self._started is None:
            return None
        if self.duration_seconds is not None:
            return self.duration_seconds
        return time.monotonic() - self._started


def _run_timed(
    clock: ToolClock,
    cancel: threading.Event,
    func: Callable[..., ToolResult],
    *args: Any,
) -> ToolResult:
    """Run ``func`` in a pool worker, timing it on ``clock``.

    Args:
        clock: Clock started when the worker begins and stopped when ``func``
            returns or raises.
        cancel: The dispatch's interruption event, bound for the call so the
            tool's waits wake when the dispatch is interrupted (#3543).
        func: The tool entry point to call.
        *args: Positional arguments for ``func``.

    Returns:
        Whatever ``func`` returns.
    """
    clock.start()
    try:
        return run_cancellable(cancel, func, *args)
    finally:
        clock.stop()


def _get_default_max_workers() -> int:
    """Get default max workers based on CPU count.

    Returns:
        Number of CPUs available, clamped between 1 and 32.
    """
    cpu_count = os.cpu_count() or 4
    return max(1, min(cpu_count, 32))


@dataclass
class AsyncToolExecutor:
    """Execute tools in parallel using a thread pool.

    Tools are executed in a ThreadPoolExecutor to avoid blocking the event loop,
    since each tool runs as a subprocess which is inherently blocking.

    Attributes:
        max_workers: Maximum number of concurrent tool executions (default: CPU count).
    """

    max_workers: int = field(default_factory=_get_default_max_workers)
    _executor: ThreadPoolExecutor | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        """Initialize the thread pool executor."""
        self._executor = ThreadPoolExecutor(max_workers=self.max_workers)

    def __enter__(self) -> AsyncToolExecutor:
        """Enter context manager.

        Returns:
            AsyncToolExecutor: This executor instance.
        """
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: Any,
    ) -> None:
        """Exit context manager and cleanup resources.

        Args:
            exc_type: Exception type if an exception was raised.
            exc_val: Exception instance if an exception was raised.
            exc_tb: Traceback if an exception was raised.
        """
        self.shutdown()

    async def run_tool_async(
        self,
        tool: BaseToolPlugin,
        paths: list[str],
        action: Action,
        options: dict[str, Any] | None = None,
        max_fix_retries: int = 3,
        *,
        clock: ToolClock | None = None,
        cancel: threading.Event | None = None,
    ) -> ToolResult:
        """Run a single tool asynchronously.

        Args:
            tool: The tool plugin to execute.
            paths: List of file paths to process.
            action: The action to perform (check or fix).
            options: Additional options to pass to the tool.
            max_fix_retries: Maximum fix→verify convergence cycles.
            clock: Clock the worker starts and stops around the tool call. A
                caller passes one to read the timing when the call raises;
                otherwise a private clock is used.
            cancel: The dispatch's interruption event, set here if this call
                is cancelled or interrupted, which wakes the tool's waits in
                the worker (#3543). A private event is used when omitted.

        Returns:
            ToolResult: The result of tool execution.

        Raises:
            RuntimeError: If the executor has been shut down.
            asyncio.CancelledError: The call was cancelled; the worker's
                waits are woken first.
            KeyboardInterrupt: The call was interrupted; likewise.
        """
        from lintro.enums.action import Action

        if self._executor is None:
            raise RuntimeError("Executor has been shut down")

        loop = asyncio.get_running_loop()
        opts = options or {}
        clock = clock if clock is not None else ToolClock()
        cancel = cancel if cancel is not None else threading.Event()

        logger.debug(f"Starting async execution of {tool.definition.name}")
        try:
            if action == Action.FIX:
                from lintro.utils.tool_executor import _run_fix_with_retry

                result = await loop.run_in_executor(
                    self._executor,
                    _run_timed,
                    clock,
                    cancel,
                    _run_fix_with_retry,
                    tool,
                    paths,
                    opts,
                    max_fix_retries,
                )
            else:
                result = await loop.run_in_executor(
                    self._executor,
                    _run_timed,
                    clock,
                    cancel,
                    tool.check,
                    paths,
                    opts,
                )
        except (asyncio.CancelledError, KeyboardInterrupt):
            # Ctrl-C reaches the event loop, never the worker: wake its waits
            # so it stops at once instead of at its deadline (#3543).
            cancel.set()
            raise
        logger.debug(f"Completed async execution of {tool.definition.name}")
        ToolResult.validate_outcome(result)
        from lintro.utils.execution.result_shaping import (
            classify_runner_failure,
            executed_command,
        )
        from lintro.utils.refused_command import mark_refused_command

        result = classify_runner_failure(
            result,
            command=executed_command(tool, result),
        )
        result = mark_refused_command(tool, result, fix=action == Action.FIX)
        # Recorded only once the result is known (#3578). A raised or
        # cancelled run never resumes here, so it records nothing.
        result = finish_incremental_run(tool, result, record=action == Action.CHECK)
        return with_run_facts(
            tool,
            replace(
                result,
                duration_seconds=clock.duration_seconds,
                started_at=clock.started_at,
            ),
        )

    async def run_tools_parallel(
        self,
        tools: list[tuple[str, BaseToolPlugin]],
        paths: list[str],
        action: Action,
        options_per_tool: dict[str, dict[str, Any]] | None = None,
        on_result: Callable[[str, ToolResult], None] | None = None,
        max_fix_retries: int = 3,
        cancel: threading.Event | None = None,
    ) -> list[tuple[str, ToolResult]]:
        """Run multiple tools in parallel.

        Args:
            tools: List of (tool_name, tool_instance) tuples.
            paths: List of file paths to process.
            action: The action to perform.
            options_per_tool: Optional dict mapping tool names to their options.
            on_result: Optional callback called when each tool completes.
            max_fix_retries: Maximum fix→verify convergence cycles.
            cancel: This dispatch's interruption event, which the caller may
                also set; a private one is used when omitted. It is set when
                the dispatch is cancelled or interrupted, or a tool raises a
                fatal exception, so the other tools' waits stop at once
                (#3543). It is never shared with another dispatch.

        Returns:
            List of (tool_name, ToolResult) tuples in completion order.

        Raises:
            asyncio.CancelledError: If a tool task was cancelled; re-raised
                after executor cleanup so cancellation propagates.
            KeyboardInterrupt: If a tool task raised it; re-raised after
                executor cleanup.
            SystemExit: If a tool task raised it; re-raised after executor
                cleanup.
        """
        options = options_per_tool or {}
        cancel = cancel if cancel is not None else threading.Event()

        from lintro.enums.action import Action

        def _make_failed_result(
            name: str,
            message: str,
            *,
            clock: ToolClock,
            execution_failed: bool = False,
        ) -> tuple[str, ToolResult]:
            """Build a failed ``ToolResult`` entry for the given tool.

            Args:
                name: Name of the tool the result belongs to.
                message: Human-readable failure description.
                clock: The tool's worker clock. Its start time and elapsed
                    time are reported, so a crashed tool still appears in the
                    ``--profile`` table and JSON. A tool whose worker never
                    started reports ``None`` for both, never its queue time.
                execution_failed: Mark the result as an execution failure
                    with incomplete findings.

            Returns:
                A ``(tool_name, ToolResult)`` tuple with ``success=False``.
            """
            return (
                name,
                ToolResult(
                    name=name,
                    success=False,
                    output=message,
                    issues_count=0,
                    residual_unknown=action == Action.FIX,
                    residual_unknown_reason=(
                        "tool crashed" if action == Action.FIX else None
                    ),
                    duration_seconds=clock.elapsed(),
                    started_at=clock.started_at,
                    execution_failed=execution_failed,
                ),
            )

        async def run_with_name(
            name: str,
            tool: BaseToolPlugin,
            clock: ToolClock,
        ) -> tuple[str, ToolResult]:
            """Run tool and return result with name.

            Args:
                name: Name of the tool.
                tool: Tool plugin instance to run.
                clock: The tool's worker clock, started only when a pool
                    worker picks the tool up.

            Returns:
                Tuple of (tool_name, ToolResult).

            Raises:
                KeyboardInterrupt: Re-raised so the process can abort.
                SystemExit: Re-raised so process exit is not swallowed.
                asyncio.CancelledError: Re-raised so task cancellation is not
                    treated as a tool failure.
            """
            tool_opts = options.get(name, {})
            try:
                result = await self.run_tool_async(
                    tool,
                    paths,
                    action,
                    tool_opts,
                    max_fix_retries=max_fix_retries,
                    clock=clock,
                    cancel=cancel,
                )
                # Validate inside the per-tool exception boundary, before
                # progress callbacks or aggregation see a mutable plugin result.
                ToolResult.validate_outcome(result)
            except (asyncio.CancelledError, KeyboardInterrupt, SystemExit):
                raise
            except BaseException as exc:
                if isinstance(exc, UnsafeCommandError):
                    # An expected refusal: keep its traceback out of the console.
                    logger.opt(exception=exc).debug(f"Tool {name} was refused: {exc}")
                else:
                    logger.exception(f"Tool {name} failed with exception: {exc}")
                from lintro.utils.refused_command import (
                    command_refusal,
                    mark_refused_command,
                )

                # A recorded refusal leads the output once, from
                # ``mark_refused_command`` below (#3502).
                failed_name, failed = _make_failed_result(
                    name=name,
                    message=(
                        ""
                        if command_refusal(tool) is exc
                        else f"Parallel execution failed: {type(exc).__name__}: {exc}"
                    ),
                    clock=clock,
                    # The npx cache failed its integrity check (#3406).
                    execution_failed=isinstance(exc, NpxIntegrityError),
                )
                # A refused command is an execution failure, not a crash (#3486).
                return failed_name, with_run_facts(
                    tool,
                    mark_refused_command(tool, failed, fix=action == Action.FIX),
                )
            if on_result:
                on_result(name, result)
            return (name, result)

        clocks = [ToolClock() for _ in tools]
        tasks = [
            run_with_name(name, tool, clock)
            for (name, tool), clock in zip(tools, clocks, strict=True)
        ]
        # Cancelling the gather cancels every task, and each sets ``cancel``
        # in ``run_tool_async`` before it re-raises (#3543).
        results = await asyncio.gather(*tasks, return_exceptions=True)

        # ``asyncio.gather(return_exceptions=True)`` aggregates *any* raised
        # value, including ``BaseException`` subclasses that are not
        # ``Exception`` (``CancelledError``, ``KeyboardInterrupt``,
        # ``SystemExit``). Those must never be treated as tool results: fatal
        # control-flow exceptions are re-raised after cleanup, non-fatal
        # per-tool exceptions map to failed results, and only structurally
        # valid ``(str, ToolResult)`` tuples enter the success branch.
        processed_results: list[tuple[str, ToolResult]] = []
        for i, result in enumerate(results):
            tool_name = tools[i][0]

            if isinstance(
                result,
                (asyncio.CancelledError, KeyboardInterrupt, SystemExit),
            ):
                logger.warning(
                    f"Tool {tool_name} raised fatal "
                    f"{type(result).__name__}; propagating after cleanup",
                )
                # The dispatch ends here: wake the other tools' waits so the
                # shutdown below does not wait out their deadlines (#3543).
                cancel.set()
                self.shutdown()
                if isinstance(result, asyncio.CancelledError):
                    raise asyncio.CancelledError(*result.args) from result
                if isinstance(result, KeyboardInterrupt):
                    raise KeyboardInterrupt(*result.args) from result
                raise SystemExit(result.code) from result

            if isinstance(result, BaseException):
                logger.error(f"Tool {tool_name} failed with exception: {result}")
                processed_results.append(
                    _make_failed_result(
                        name=tool_name,
                        message=f"Parallel execution failed: {result}",
                        clock=clocks[i],
                    ),
                )
                continue

            if (
                isinstance(result, tuple)
                and len(result) == 2
                and isinstance(result[0], str)
                and isinstance(result[1], ToolResult)
            ):
                processed_results.append(result)
            else:
                logger.error(
                    f"Tool {tool_name} returned a malformed result "
                    f"({type(result).__name__}); recording as failure",
                )
                processed_results.append(
                    _make_failed_result(
                        name=tool_name,
                        message=(
                            "Parallel execution produced a malformed result: "
                            f"{result!r}"
                        ),
                        clock=clocks[i],
                    ),
                )

        return processed_results

    def shutdown(self) -> None:
        """Shutdown the thread pool executor."""
        if self._executor:
            self._executor.shutdown(wait=True)
            self._executor = None
