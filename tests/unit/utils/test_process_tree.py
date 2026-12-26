"""Stopping a tool run must end every process the tool spawned (#3886)."""

from __future__ import annotations

import os
import signal
import subprocess  # nosec B404 - runs this interpreter with fixed scripts
import sys
import textwrap
import threading
import time
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

from lintro.plugins.subprocess_executor import run_subprocess
from lintro.utils import process_tree
from lintro.utils.process_tree import (
    killing_process_tree,
    process_tree_requested,
    run_in_process_tree,
)
from lintro.utils.wait_cancel import run_cancellable

posix_only = pytest.mark.skipif(
    sys.platform == "win32",
    reason="process groups and signals are POSIX",
)

#: Holds a lock for as long as it lives, then reports its pid. A lock is
#: released by any exit, so it tells a dead orphan from a live one even where
#: nothing reaps zombies.
_GRANDCHILD = textwrap.dedent(
    """
    import fcntl, os, sys, time
    from pathlib import Path

    lock = open(sys.argv[1], "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    Path(sys.argv[2] + ".tmp").write_text(str(os.getpid()))
    os.replace(sys.argv[2] + ".tmp", sys.argv[2])
    time.sleep(60)
    """,
)

#: Spawns the grandchild, waits until it holds the lock, then hangs or exits.
_CHILD = textwrap.dedent(
    """
    import os, subprocess, sys, time

    script, lock, ready, mode = sys.argv[1:]
    quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    subprocess.Popen(
        [sys.executable, "-c", script, lock, ready],
        **({} if mode == "holds-pipes" else quiet),
    )
    while not os.path.exists(ready):
        time.sleep(0.01)
    print("spawned", flush=True)
    if mode != "exits":
        time.sleep(60)
    """,
)


class _Tree:
    """A child command that spawns a long-lived grandchild."""

    def __init__(self, directory: Path) -> None:
        """Choose the files the grandchild reports through.

        Args:
            directory: Directory for the lock and ready files.
        """
        self.lock = directory / "lock"
        self.ready = directory / "ready"

    def command(self, mode: str = "holds-pipes") -> list[str]:
        """Build the child command.

        Args:
            mode: ``holds-pipes``, ``quiet`` or ``exits``.

        Returns:
            The argv.
        """
        return [
            sys.executable,
            "-c",
            _CHILD,
            _GRANDCHILD,
            str(self.lock),
            str(self.ready),
            mode,
        ]

    def grandchild_alive(self, *, wait: float = 5.0) -> bool:
        """Report whether the grandchild still holds its lock.

        Args:
            wait: Seconds to allow a killed grandchild to finish exiting.

        Returns:
            False once the lock is free.
        """
        import fcntl

        assert_that(self.ready.exists()).is_true()
        deadline = time.monotonic() + wait
        with self.lock.open() as handle:
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        return True
                    time.sleep(0.02)
                else:
                    return False


@pytest.fixture
def tree(tmp_path: Path) -> Generator[_Tree]:
    """Provide a process tree and reap anything a failing test leaves behind.

    Args:
        tmp_path: Temporary directory.

    Yields:
        _Tree: The tree.
    """
    made = _Tree(tmp_path)
    yield made
    if made.ready.exists() and made.grandchild_alive(wait=0):
        os.kill(int(made.ready.read_text()), signal.SIGKILL)


def _when_ready(tree: _Tree, action: Callable[[], object]) -> threading.Thread:
    """Run *action* from another thread once the grandchild is up.

    Args:
        tree: The tree being waited for.
        action: What to do.

    Returns:
        The started thread.
    """

    def wait_then_act() -> None:
        deadline = time.monotonic() + 30
        while not tree.ready.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        action()

    thread = threading.Thread(target=wait_then_act, daemon=True)
    thread.start()
    return thread


@posix_only
@pytest.mark.parametrize("mode", ["holds-pipes", "quiet"])
def test_timeout_leaves_no_orphan(tree: _Tree, mode: str) -> None:
    """A timed-out run takes its grandchild down with it.

    Args:
        tree: Process tree under test.
        mode: Whether the grandchild shares the captured pipes.
    """
    with pytest.raises(subprocess.TimeoutExpired) as raised:
        run_in_process_tree(tree.command(mode), timeout=3)

    assert_that(raised.value.output).contains("spawned")
    assert_that(tree.grandchild_alive()).is_false()


@posix_only
def test_plugin_subprocess_timeout_kills_the_tree_when_requested(
    tree: _Tree,
) -> None:
    """The shared runner kills the whole tree inside ``killing_process_tree``.

    Args:
        tree: Process tree under test.
    """
    with killing_process_tree(), pytest.raises(subprocess.TimeoutExpired):
        run_subprocess(tree.command(), timeout=3)

    assert_that(tree.grandchild_alive()).is_false()
    assert_that(process_tree_requested()).is_false()


@posix_only
def test_interrupted_parallel_run_kills_the_tree(tree: _Tree) -> None:
    """A cancelled dispatch stops a worker's child long before its deadline.

    Args:
        tree: Process tree under test.
    """
    cancel = threading.Event()
    watcher = _when_ready(tree, cancel.set)

    with pytest.raises(RuntimeError, match="Interrupted while running"):
        run_cancellable(cancel, run_in_process_tree, tree.command(), timeout=60)

    watcher.join(timeout=5)
    assert_that(tree.grandchild_alive()).is_false()


@posix_only
def test_keyboard_interrupt_kills_the_tree(tree: _Tree) -> None:
    """Ctrl-C reaches a child that sits in its own session.

    Args:
        tree: Process tree under test.
    """
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    watcher = _when_ready(tree, lambda: os.kill(os.getpid(), signal.SIGINT))
    try:
        with pytest.raises(KeyboardInterrupt):
            run_in_process_tree(tree.command(), timeout=60)
    finally:
        watcher.join(timeout=5)
        signal.signal(signal.SIGINT, previous)

    assert_that(tree.grandchild_alive()).is_false()


@posix_only
@pytest.mark.parametrize("signum", ["SIGTERM", "SIGHUP"])
@pytest.mark.parametrize("thread", ["main", "worker"])
def test_terminating_lintro_kills_the_tree(
    tree: _Tree,
    signum: str,
    thread: str,
) -> None:
    """A signal that ends lintro ends the tool's tree first.

    A worker thread cannot install a handler, so the dispatching thread holds
    ``killing_trees_on_termination`` for it, as the parallel executor does.

    Args:
        tree: Process tree under test.
        signum: Name of the signal sent to the lintro stand-in.
        thread: Which thread runs the tool.
    """
    runner = textwrap.dedent(
        """
        import sys, threading
        from lintro.utils.process_tree import (
            killing_trees_on_termination,
            run_in_process_tree,
        )

        thread, command = sys.argv[1], sys.argv[2:]
        if thread == "main":
            run_in_process_tree(command, timeout=60)
        else:
            with killing_trees_on_termination():
                worker = threading.Thread(
                    target=run_in_process_tree,
                    args=(command,),
                    kwargs={"timeout": 60},
                    daemon=True,
                )
                worker.start()
                worker.join()
        """,
    )
    number = getattr(signal, signum)
    lintro = subprocess.Popen(  # nosec B603 - this interpreter, fixed script
        [sys.executable, "-c", runner, thread, *tree.command()],
    )
    try:
        _when_ready(tree, lambda: lintro.send_signal(number)).join(timeout=40)
        returncode = lintro.wait(timeout=10)
    finally:
        lintro.kill()
        lintro.wait()

    assert_that(returncode).is_equal_to(-number)
    assert_that(tree.grandchild_alive()).is_false()


@posix_only
def test_finished_run_leaves_background_processes_and_handlers_alone(
    tree: _Tree,
) -> None:
    """Only a stopped run is torn down, and signal handlers are restored.

    Args:
        tree: Process tree under test.
    """
    before = signal.getsignal(signal.SIGTERM)

    result = run_in_process_tree(tree.command("exits"), timeout=30)

    assert_that(result.returncode).is_equal_to(0)
    assert_that(result.stdout).contains("spawned")
    assert_that(tree.grandchild_alive(wait=0)).is_true()
    assert_that(signal.getsignal(signal.SIGTERM)).is_equal_to(before)


def test_run_that_starts_after_the_interruption_spawns_nothing(
    tmp_path: Path,
) -> None:
    """A dispatch that was already cancelled does not start another child.

    Args:
        tmp_path: Temporary directory.
    """
    marker = tmp_path / "ran"
    cancel = threading.Event()
    cancel.set()
    command = [sys.executable, "-c", f"open({str(marker)!r}, 'w')"]

    with pytest.raises(RuntimeError, match="Interrupted before running"):
        run_cancellable(cancel, run_in_process_tree, command, timeout=30)

    assert_that(marker.exists()).is_false()


def test_completed_run_reports_status_and_both_streams() -> None:
    """The result matches what ``subprocess.run`` would have returned."""
    command = [
        sys.executable,
        "-c",
        "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)",
    ]

    result = run_in_process_tree(command, timeout=30)

    assert_that(result.returncode).is_equal_to(3)
    assert_that(result.stdout.strip()).is_equal_to("out")
    assert_that(result.stderr.strip()).is_equal_to("err")


class _FakeProcess:
    """A child that only records being killed."""

    pid = 4321

    def __init__(self) -> None:
        """Start alive."""
        self.killed = False

    def kill(self) -> None:
        """Record the direct kill."""
        self.killed = True


def test_windows_kills_the_tree_with_taskkill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Windows ends descendants through ``taskkill /T``, then the child.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    commands: list[list[str]] = []

    def record(cmd: list[str], **_kwargs: Any) -> None:
        commands.append(cmd)

    monkeypatch.setenv("SYSTEMROOT", r"D:\Win")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "run", record)
    child = _FakeProcess()

    process_tree.kill_process_tree(child)  # type: ignore[arg-type]

    assert_that(commands).is_equal_to(
        [[r"D:\Win\System32\taskkill.exe", "/F", "/T", "/PID", "4321"]],
    )
    assert_that(child.killed).is_true()


def test_windows_still_kills_the_child_when_taskkill_cannot_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing ``taskkill`` falls back to killing the direct child.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """

    def missing(cmd: list[str], **_kwargs: Any) -> None:
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "run", missing)
    child = _FakeProcess()

    process_tree.kill_process_tree(child)  # type: ignore[arg-type]

    assert_that(child.killed).is_true()
