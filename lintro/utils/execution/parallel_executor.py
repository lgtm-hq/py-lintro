"""Parallel tool execution utilities.

This module provides functions for running tools in parallel using async
execution.

Mutation is no longer the exception. Since #2606 the scheduler derives
write-conflict edges, so two mutators whose run-scoped candidate sets overlap
are already in different batches and a batch is safe to dispatch
concurrently under any action. The temporary one-tool-at-a-time bridge #2452
shipped is gone with it: what keeps a write from being lost is the batching,
not the dispatch.
"""

from __future__ import annotations

import asyncio
import datetime
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, TypeVar

from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
)

from lintro.enums.action import Action
from lintro.models.core.python_formatting_decision import PythonFormattingDecision
from lintro.models.core.tool_outcome import (
    Checked,
    FixPartial,
    FixUnmeasured,
    ToolOutcome,
)
from lintro.models.core.tool_result import ToolResult
from lintro.tools import tool_manager
from lintro.utils.execution.tool_configuration import configure_tool_for_execution
from lintro.utils.process_tree import killing_trees_on_termination
from lintro.utils.unified_config import UnifiedConfigManager

if TYPE_CHECKING:
    from collections.abc import Coroutine

    from lintro.plugins.base import BaseToolPlugin

_T = TypeVar("_T")


def _run_coroutine_blocking(
    coro: Coroutine[object, object, _T],
    *,
    cancel: threading.Event | None = None,
) -> _T:
    """Run a coroutine to completion from a synchronous context.

    This helper guarantees the parallel executor can be embedded inside an
    environment that already owns a running event loop (Jupyter, async web
    frameworks, or a programmatic library caller invoking lintro from async
    code). Loop ownership is only safe to assume at the CLI boundary, so the
    executor must never assume it can create its own loop unconditionally.

    Behavior:
        - No running loop in the current thread: the coroutine runs via
          ``asyncio.run`` on this thread. This keeps the CLI path
          byte-for-byte identical to the previous ``asyncio.run(...)`` call.
        - A loop is already running in the current thread: the coroutine is
          dispatched to a dedicated worker thread with its own fresh event
          loop, avoiding the ``RuntimeError`` that ``asyncio.run`` raises when
          a loop is already running.

    Args:
        coro: The coroutine to execute to completion.
        cancel: The dispatch's interruption event, set if this thread is
            interrupted while it waits for the worker thread (#3543).

    Returns:
        The value returned by the coroutine.

    Raises:
        KeyboardInterrupt: The wait was interrupted; waits in the tool
            workers are cancelled first (#3543).
        asyncio.CancelledError: The wait was cancelled; handled likewise.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        # No running loop in this thread: it is safe to own one here.
        return asyncio.run(coro)

    # A loop is already running in this thread. Run the coroutine on a fresh
    # loop inside a dedicated worker thread and block for its result.
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(asyncio.run, coro)
        try:
            return future.result()
        except (KeyboardInterrupt, asyncio.CancelledError):
            # Wake the tool workers' waits before leaving the pool, which
            # waits for the coroutine and so for them (#3543).
            if cancel is not None:
                cancel.set()
            raise


def run_tools_parallel(
    tools_to_run: list[str],
    paths: list[str],
    action: Action,
    config_manager: UnifiedConfigManager,
    tool_option_dict: dict[str, dict[str, object]],
    exclude: str | None,
    include_venv: bool,
    selected_tools: set[str],
    max_workers: int,
    incremental: bool = False,
    auto_install: bool = False,
    max_fix_retries: int = 3,
    diff_base: str | None = None,
    formatting_decision: PythonFormattingDecision | None = None,
    unsupported_files: dict[str, set[str]] | None = None,
) -> list[ToolResult]:
    """Run tools through the async executor, batch by batch.

    Every tool in a batch runs concurrently, under a mutating action as much
    as a read-only one. Batches are derived from the same DAG that orders a
    sequential run, and since #2606 that DAG separates any two tools whose
    run-scoped write sets overlap, so concurrency inside a batch is a proven
    independence rather than an assumption.

    Args:
        tools_to_run: List of tool names to run.
        paths: List of file paths to process.
        action: Action to perform.
        config_manager: Unified config manager.
        tool_option_dict: Parsed tool options from CLI.
        exclude: Exclude patterns.
        include_venv: Whether to include venv.
        selected_tools: Every tool selected for this run, used to
            resolve per-pattern format authority.
        max_workers: Maximum parallel workers.
        incremental: Whether to only check changed files.
        auto_install: Whether to auto-install Node.js deps if missing.
        max_fix_retries: Maximum fix→verify convergence cycles.
        diff_base: Resolved git base ref for ``--diff`` scanning, or None.
        formatting_decision: Policy resolved once for this invocation.
        unsupported_files: Per-tool file type skips for explicit selections.

    Returns:
        List of ToolResult objects.

    Raises:
        KeyboardInterrupt: The run was interrupted (Ctrl-C). This run's
            interruption event is set first (:mod:`lintro.utils.wait_cancel`,
            #3543), so its workers' waits stop at once; no other run's are
            touched.
        asyncio.CancelledError: The run was cancelled; handled as an
            interruption.
    """
    from loguru import logger

    from lintro.utils.async_tool_executor import AsyncToolExecutor

    # Group tools into batches that can run in parallel. The batching lives on
    # the tool manager because it reads the same derived DAG that orders a
    # sequential run (#1742).
    # Under a mutating action the batching is handed the run's scan scope so
    # overlap is decided by the files each tool would actually be given
    # (#2606) rather than by comparing glob strings. ``incremental`` is
    # deliberately not passed: narrowing the candidate sets could only remove
    # conflict edges, and an overlap missed because a mtime cache called a
    # file unchanged is a lost write. Over-approximating costs one batch.
    batches = tool_manager.get_parallel_batches(
        tools_to_run,
        action=action,
        paths=paths,
        exclude=exclude,
        include_venv=include_venv,
        diff_base=diff_base,
    )
    logger.debug(f"Parallel execution batches: {batches}")

    all_results: list[ToolResult] = []
    executor = AsyncToolExecutor(max_workers=max_workers)
    total_tools = len(tools_to_run)

    # Disable progress when not in a TTY
    disable_progress = not sys.stdout.isatty()

    # This run's own interruption event, bound to its tool workers (#3543).
    cancel = threading.Event()
    try:
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            transient=True,
            disable=disable_progress,
        ) as progress:
            task = progress.add_task(
                f"Running {total_tools} tools...",
                total=total_tools,
            )
            completed_count = 0

            for batch in batches:
                # Prepare tools in batch
                tools_with_instances: list[tuple[str, BaseToolPlugin]] = []

                for tool_name in batch:
                    # A tool that cannot be resolved or configured becomes a
                    # failed result, exactly as it does in the sequential
                    # path. Before #1742 post-check filtering usually left one
                    # tool in the main list, so this branch ran sequentially
                    # and an unresolvable tool never reached here; now every
                    # selected tool stays in one list and this path is live.
                    attempt_started = time.monotonic()
                    attempt_started_at = datetime.datetime.now(datetime.UTC)
                    try:
                        tool = tool_manager.get_tool(tool_name)

                        # Configure tool using shared helper. This returns a
                        # private per-invocation copy so concurrent batch
                        # execution never races on the shared singleton's
                        # options.
                        tool = configure_tool_for_execution(
                            tool=tool,
                            tool_name=tool_name,
                            config_manager=config_manager,
                            tool_option_dict=tool_option_dict,
                            exclude=exclude,
                            include_venv=include_venv,
                            incremental=incremental,
                            action=action,
                            selected_tools=selected_tools,
                            paths=paths,
                            formatting_decision=formatting_decision,
                            auto_install=auto_install,
                            diff_base=diff_base,
                        )
                    except (
                        OSError,
                        KeyError,
                        ValueError,
                        RuntimeError,
                        TypeError,
                        AttributeError,
                    ) as exc:
                        # Same telemetry the sequential path records: a
                        # console line so the failure is visible, and a
                        # duration so a crashed tool still appears in
                        # ``--profile``. The line goes to stderr because this
                        # function has no ``RunContext`` logger to ask about
                        # the output format, and stdout may be carrying JSON
                        # or SARIF.
                        logger.exception(f"Error running {tool_name}")
                        print(
                            f"Error running {tool_name}: {exc}",
                            file=sys.stderr,
                        )
                        all_results.append(
                            ToolResult.from_outcome(
                                ToolOutcome(
                                    execution=Checked(success=False),
                                    accounting=(
                                        FixUnmeasured("tool crashed")
                                        if action == Action.FIX
                                        else FixPartial()
                                    ),
                                ),
                                name=tool_name,
                                output=(
                                    "Failed to initialize tool: "
                                    f"{type(exc).__name__}: {exc}"
                                ),
                                duration_seconds=time.monotonic() - attempt_started,
                                started_at=attempt_started_at,
                            ),
                        )
                        completed_count += 1
                        progress.update(task, completed=completed_count)
                        continue

                    if unsupported_files is not None:
                        tool.unsupported_files = unsupported_files[tool_name]
                    tools_with_instances.append((tool_name, tool))

                if not tools_with_instances:
                    # Every tool in the batch failed to initialize.
                    continue

                # Update progress description for this batch
                batch_names = ", ".join(name for name, _ in tools_with_instances)
                progress.update(
                    task,
                    description=f"Running: {batch_names}",
                )

                # Create callback to update progress on completion
                def on_tool_complete(
                    name: str,
                    result: ToolResult,
                ) -> None:
                    """Update progress when a tool completes.

                    Args:
                        name: Name of the completed tool.
                        result: Result from the tool execution.
                    """
                    nonlocal completed_count
                    completed_count += 1
                    status = "✓" if result.success else "✗"
                    desc = f"{status} {name} done ({completed_count}/{total_tools})"
                    progress.update(
                        task,
                        completed=completed_count,
                        description=desc,
                    )

                # Run the batch with the progress callback. Use the loop-aware
                # runner so the executor works both from the CLI (no running
                # loop) and when embedded in an already-running event loop.
                # The whole batch is one dispatch: the scheduler already
                # proved its members cannot write the same file.
                # A tool in a worker thread cannot guard its own process
                # tree against SIGTERM, so this thread does it (#3886).
                with killing_trees_on_termination():
                    batch_results = _run_coroutine_blocking(
                        executor.run_tools_parallel(
                            tools=tools_with_instances,
                            paths=paths,
                            action=action,
                            on_result=on_tool_complete,
                            max_fix_retries=max_fix_retries,
                            cancel=cancel,
                        ),
                        cancel=cancel,
                    )

                # Collect results
                for _, result in batch_results:
                    all_results.append(result)

    except (KeyboardInterrupt, asyncio.CancelledError):
        # Set before the shutdown below waits for the workers: a worker
        # waiting for an npx lock never sees the interruption itself (#3543).
        cancel.set()
        raise
    finally:
        executor.shutdown()

    return all_results
