"""Let a Ctrl-C in a parallel run reach waits in worker threads (#3543).

Python delivers ``KeyboardInterrupt`` to the main thread only. A parallel
run's tools run in pool workers, and a worker waiting for lintro's npx
install lock, npm's lock or a settling cache would otherwise sleep until its
deadline while the main thread, already interrupted, waits for it to finish.

This module holds one process-local flag. The parallel executor sets it
(:func:`cancel_waits`) when its main thread is interrupted, before it waits
for the workers, and clears it (:func:`reset_waits`) once they have all
stopped. Every wait on the npx path pauses through :func:`pause`, which wakes
at once when the flag is set, and gives up with its own incomplete-run error.

No signal handler is installed: only the executor's own ``except`` clause
sets the flag. A sequential run never sets it, so its waits behave as before;
there the wait runs in the main thread, which the interruption reaches
directly.

The flag is per process, not per run. Two parallel runs inside one process
(an embedding caller running them on separate threads) share it: when one is
interrupted, the other's waits end as incomplete runs too, and the first to
finish clears it.
"""

from __future__ import annotations

import threading

_CANCELLED = threading.Event()


def cancel_waits() -> None:
    """Wake every pending wait and make later ones give up at once."""
    _CANCELLED.set()


def reset_waits() -> None:
    """Let waits run normally again, once the interrupted run has stopped."""
    _CANCELLED.clear()


def waits_cancelled() -> bool:
    """Report whether the run was interrupted.

    Returns:
        True between :func:`cancel_waits` and :func:`reset_waits`.
    """
    return _CANCELLED.is_set()


def pause(seconds: float) -> bool:
    """Sleep for up to *seconds*, waking early if the run is interrupted.

    Args:
        seconds: How long to sleep; zero or less does not sleep.

    Returns:
        True when the run was interrupted, so the caller stops waiting.
    """
    return _CANCELLED.wait(max(seconds, 0.0))
