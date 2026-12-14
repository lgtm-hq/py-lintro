"""Let a Ctrl-C in a parallel run reach waits in its worker threads (#3543).

Python delivers ``KeyboardInterrupt`` to the main thread only. A parallel
run's tools run in pool workers, and a worker waiting for lintro's npx
install lock, npm's lock or a settling cache would otherwise sleep until its
deadline while the main thread, already interrupted, waits for it to finish.

Each parallel dispatch owns one :class:`threading.Event`. The executor binds
it around every tool call it hands a worker (:func:`run_cancellable`), and
sets it when that dispatch is interrupted, before it waits for the workers.
Every wait on the npx path pauses through :func:`pause`, which reads the event
bound to the calling worker, wakes at once when it is set, and lets the wait
give up with its own incomplete-run error.

The event belongs to the dispatch, not the process: interrupting one run
never wakes another run's workers, and nothing is left set once the
dispatch is gone, however it ended. A call with no event bound (a sequential
run, where the wait runs in the main thread the interruption reaches
directly) sleeps exactly as before and is never cancelled. No signal handler
is installed.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from contextvars import ContextVar
from threading import Event
from typing import ParamSpec, TypeVar

_P = ParamSpec("_P")
_T = TypeVar("_T")

#: The interruption event of the dispatch whose tool this thread is running.
_DISPATCH: ContextVar[Event | None] = ContextVar("lintro_wait_cancel", default=None)


def run_cancellable(
    cancel: Event,
    func: Callable[_P, _T],
    *args: _P.args,
    **kwargs: _P.kwargs,
) -> _T:
    """Call *func* with *cancel* as the event its waits pause on.

    Pool threads are reused across dispatches and do not inherit the
    submitting thread's context, so the binding is made here, in the worker,
    and undone when the call returns or raises.

    Args:
        cancel: The dispatch's interruption event.
        func: The tool call.
        *args: Positional arguments for *func*.
        **kwargs: Keyword arguments for *func*.

    Returns:
        Whatever *func* returns.
    """
    token = _DISPATCH.set(cancel)
    try:
        return func(*args, **kwargs)
    finally:
        _DISPATCH.reset(token)


def waits_cancelled() -> bool:
    """Report whether the dispatch running this call was interrupted.

    Returns:
        True only inside a dispatch whose event is set.
    """
    cancel = _DISPATCH.get()
    return cancel is not None and cancel.is_set()


def pause(seconds: float) -> bool:
    """Sleep for up to *seconds*, waking early if the dispatch is interrupted.

    Args:
        seconds: How long to sleep; zero or less does not sleep.

    Returns:
        True when the dispatch running this call was interrupted, so the
        caller stops waiting. Always False with no dispatch bound.
    """
    seconds = max(seconds, 0.0)
    cancel = _DISPATCH.get()
    if cancel is None:
        time.sleep(seconds)
        return False
    return cancel.wait(seconds)
