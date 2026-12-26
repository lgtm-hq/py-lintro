"""Run a tool so that stopping it also stops everything it spawned (#3886).

``subprocess.run`` kills only the direct child when its timeout expires, so a
test runner's own subprocesses survive as orphans. A plugin that spawns such a
tool makes its call inside :func:`killing_process_tree`, and the child then
starts in its own session on POSIX, where the whole process group can be
signalled. Windows cannot signal a group that way, so the tree is ended with
``taskkill /T``.

A child in its own session no longer receives the signals sent to lintro's
process group (Ctrl-C, a CI runner's ``SIGTERM``), so they are passed on here.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess  # nosec B404 - subprocess used safely with shell=False
import sys
import threading
import time
from collections.abc import Iterator
from contextvars import ContextVar
from pathlib import PureWindowsPath
from types import FrameType
from typing import Any

from lintro.utils.wait_cancel import waits_cancelled

#: How often a running child checks whether its parallel run was interrupted.
POLL_SECONDS: float = 0.1
#: How long to collect the output of a tree that has just been killed.
DRAIN_SECONDS: float = 1.0
#: How long an interrupted child has to tear down, as ``subprocess.run`` allows.
INTERRUPT_GRACE_SECONDS: float = 0.25

_REQUESTED: ContextVar[bool] = ContextVar("lintro_kill_process_tree", default=False)
#: Children whose trees are running now, in any thread of this process.
_RUNNING: set[subprocess.Popen[str]] = set()


@contextlib.contextmanager
def killing_process_tree() -> Iterator[None]:
    """Make captured text-mode calls in this block own their process tree.

    Yields:
        None: Context in which :func:`process_tree_requested` is true.
    """
    token = _REQUESTED.set(True)
    try:
        yield
    finally:
        _REQUESTED.reset(token)


def process_tree_requested() -> bool:
    """Report whether the current call runs inside :func:`killing_process_tree`.

    Returns:
        True inside such a block.
    """
    return _REQUESTED.get()


def kill_process_tree(process: subprocess.Popen[str]) -> None:
    """Forcefully end *process* and its descendants.

    Args:
        process: A child started by :func:`run_in_process_tree`.
    """
    if sys.platform == "win32":
        system_root = os.environ.get("SYSTEMROOT", r"C:\Windows")
        taskkill = PureWindowsPath(system_root, "System32", "taskkill.exe")
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(  # nosec B603 - fixed argv, shell=False
                [str(taskkill), "/F", "/T", "/PID", str(process.pid)],
                capture_output=True,
                timeout=10,
                check=False,
            )
    else:
        # The child leads its group, so its pid is the group id. The group
        # outlives a leader that already exited while descendants remain.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
    # Covers a child that left its group, or a failed ``taskkill``.
    with contextlib.suppress(OSError):
        process.kill()


def _interrupt_process_tree(process: subprocess.Popen[str]) -> None:
    """Pass a Ctrl-C on to the child's group and give it a moment to exit.

    Windows delivers Ctrl-C to the child itself, which shares lintro's console.

    Args:
        process: The child to interrupt.
    """
    if sys.platform != "win32":
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGINT)
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=INTERRUPT_GRACE_SECONDS)


@contextlib.contextmanager
def killing_trees_on_termination() -> Iterator[None]:
    """Kill running trees if ``SIGTERM`` or ``SIGHUP`` would end lintro.

    Only a default disposition is replaced, and only from the main thread,
    which is the one place Python allows a handler to be installed, so a
    parallel dispatch enters this on behalf of its workers. The signal is
    raised again once the trees are gone, so lintro still dies from it.

    Yields:
        None: Context during which the handlers are installed.
    """
    if (
        sys.platform == "win32"
        or threading.current_thread() is not threading.main_thread()
    ):
        yield
        return

    def handle(signum: int, _frame: FrameType | None) -> None:
        for process in list(_RUNNING):
            kill_process_tree(process)
        signal.signal(signum, signal.SIG_DFL)
        signal.raise_signal(signum)

    replaced = [
        signum
        for signum in (signal.SIGTERM, signal.SIGHUP)
        if signal.getsignal(signum) is signal.SIG_DFL
    ]
    for signum in replaced:
        signal.signal(signum, handle)
    try:
        yield
    finally:
        for signum in replaced:
            signal.signal(signum, signal.SIG_DFL)


def _communicate(
    process: subprocess.Popen[str],
    cmd: list[str],
    timeout: float,
) -> tuple[str, str]:
    """Collect the child's output within *timeout*.

    Args:
        process: The running child.
        cmd: Command, for the timeout error.
        timeout: Seconds the child may run.

    Returns:
        Its stdout and stderr.

    Raises:
        subprocess.TimeoutExpired: The deadline passed.
        RuntimeError: The parallel run waiting on this child was interrupted.
    """
    deadline = time.monotonic() + timeout
    while True:
        remaining = max(0.0, deadline - time.monotonic())
        try:
            return process.communicate(timeout=min(POLL_SECONDS, remaining))
        except subprocess.TimeoutExpired:
            if waits_cancelled():
                raise RuntimeError(f"Interrupted while running {cmd[0]}") from None
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(cmd, timeout) from None


def run_in_process_tree(
    cmd: list[str],
    *,
    timeout: float,
    **popen_kwargs: Any,
) -> subprocess.CompletedProcess[str]:
    """Run *cmd* capturing text output, killing its whole tree if stopped.

    A timeout, an interruption or any other error ends every process in the
    tree. A run that finishes on its own leaves background processes alone.

    Args:
        cmd: Command to spawn, already validated.
        timeout: Seconds the command may run.
        **popen_kwargs: Further :class:`subprocess.Popen` arguments.

    Returns:
        The completed process with decoded stdout and stderr.

    Raises:
        subprocess.TimeoutExpired: The command timed out. It carries whatever
            output was collected.
        RuntimeError: The parallel run was interrupted.
        KeyboardInterrupt: Ctrl-C, re-raised once the tree is gone.
        BaseException: Any other error, re-raised once the tree is gone.
    """
    if waits_cancelled():
        raise RuntimeError(f"Interrupted before running {cmd[0]}")

    with (
        killing_trees_on_termination(),
        subprocess.Popen(  # nosec B603 - args list, shell=False
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=sys.platform != "win32",
            **popen_kwargs,
        ) as process,
    ):
        _RUNNING.add(process)
        try:
            stdout, stderr = _communicate(process, cmd, timeout)
        except subprocess.TimeoutExpired:
            kill_process_tree(process)
            stdout, stderr = "", ""
            # A descendant that started its own session can hold the pipes
            # open, and a cut-off character can fail to decode. Neither may
            # replace the timeout.
            with contextlib.suppress(subprocess.TimeoutExpired, UnicodeDecodeError):
                stdout, stderr = process.communicate(timeout=DRAIN_SECONDS)
            raise subprocess.TimeoutExpired(
                cmd,
                timeout,
                output=stdout,
                stderr=stderr,
            ) from None
        except KeyboardInterrupt:
            _interrupt_process_tree(process)
            kill_process_tree(process)
            raise
        except BaseException:
            kill_process_tree(process)
            raise
        finally:
            _RUNNING.discard(process)

    return subprocess.CompletedProcess(cmd, process.returncode, stdout, stderr)
