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
    ProcessTreeRequest,
    killing_process_tree,
    requested_process_tree,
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
    import os, signal, subprocess, sys, time

    script, lock, ready, mode = sys.argv[1:]
    if mode in ("ignores-ctrl-c", "leaves-one"):  # Children inherit it.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    subprocess.Popen(
        [sys.executable, "-c", script, lock, ready],
        start_new_session=mode == "escapes",
        **({} if mode in ("holds-pipes", "escapes", "leaves-one") else quiet),
    )
    if mode == "leaves-one":
        signal.signal(signal.SIGINT, signal.SIG_DFL)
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
            mode: ``holds-pipes``, ``quiet``, ``exits``, ``ignores-ctrl-c``,
                ``leaves-one`` (as ``holds-pipes``, but Ctrl-C ends only the
                child) or
                ``escapes`` (the grandchild holds the pipes from a session of
                its own).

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
    """Provide a process tree and reap anything a failing test leaves behind."""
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
    assert_that(requested_process_tree()).is_none()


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


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Record the pid of every child started through ``subprocess.Popen``.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The pids, filled in as children start.
    """
    pids: list[int] = []

    class Recording(subprocess.Popen):  # type: ignore[type-arg]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            pids.append(self.pid)

    monkeypatch.setattr(subprocess, "Popen", Recording)
    return pids


@pytest.fixture
def ctrl_c() -> Generator[None]:
    """Make ``SIGINT`` raise ``KeyboardInterrupt``, whatever the runner set.

    Yields:
        None: While the default handler is installed.
    """
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    signal.signal(signal.SIGINT, previous)


def _assert_reaped(pid: int) -> None:
    """Assert that no child, running or zombie, is left under *pid*.

    Args:
        pid: Pid of a direct child of this process.
    """
    with pytest.raises(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)


@posix_only
def test_ctrl_c_reaps_a_child_that_ignores_it(
    tree: _Tree,
    spawned: list[int],
    ctrl_c: None,
) -> None:
    """One Ctrl-C kills a child that ignores it and leaves no zombie.

    Args:
        tree: Process tree under test.
        spawned: Pids of started children.
        ctrl_c: Installs the default Ctrl-C handler.
    """
    watcher = _when_ready(tree, lambda: os.kill(os.getpid(), signal.SIGINT))

    with pytest.raises(KeyboardInterrupt):
        run_in_process_tree(tree.command("ignores-ctrl-c"), timeout=60)

    watcher.join(timeout=5)
    _assert_reaped(spawned[0])
    assert_that(tree.grandchild_alive()).is_false()


@posix_only
def test_second_ctrl_c_still_kills_and_reaps(
    tree: _Tree,
    spawned: list[int],
    ctrl_c: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another Ctrl-C during the grace period shortens it, nothing more.

    Args:
        tree: Process tree under test.
        spawned: Pids of started children.
        ctrl_c: Installs the default Ctrl-C handler.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr(process_tree, "INTERRUPT_GRACE_SECONDS", 20.0)
    sent: list[float] = []

    def press_twice() -> None:
        os.kill(os.getpid(), signal.SIGINT)
        time.sleep(1.0)
        os.kill(os.getpid(), signal.SIGINT)
        sent.append(time.monotonic())

    watcher = _when_ready(tree, press_twice)

    with pytest.raises(KeyboardInterrupt):
        run_in_process_tree(tree.command("ignores-ctrl-c"), timeout=60)
    returned = time.monotonic()

    watcher.join(timeout=5)
    _assert_reaped(spawned[0])
    assert_that(tree.grandchild_alive()).is_false()
    assert_that(sent).is_length(1)
    assert_that(returned - sent[0]).is_less_than(10.0)


@posix_only
def test_ctrl_c_right_after_the_spawn_does_not_leak_the_child(
    ctrl_c: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A signal between the spawn and its registration waits its turn.

    Args:
        ctrl_c: Installs the default Ctrl-C handler.
        monkeypatch: Pytest monkeypatch fixture.
    """
    pids: list[int] = []

    class Interrupted(subprocess.Popen):  # type: ignore[type-arg]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            pids.append(self.pid)
            signal.raise_signal(signal.SIGINT)

    monkeypatch.setattr(subprocess, "Popen", Interrupted)
    command = [sys.executable, "-c", "import time; time.sleep(30)"]

    with pytest.raises(KeyboardInterrupt):
        run_in_process_tree(command, timeout=60)

    _assert_reaped(pids[0])


@posix_only
def test_leftovers_are_ended_before_the_child_is_reaped(
    tree: _Tree,
    spawned: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The group is signalled only while the finished child holds its pid.

    Args:
        tree: Process tree under test.
        spawned: Pids of started children.
        monkeypatch: Pytest monkeypatch fixture.
    """
    signalled: list[int] = []
    killpg = os.killpg

    def checked(pgid: int, signum: int) -> None:
        # Raises ProcessLookupError once the pid was reaped; a zombie is fine.
        os.kill(pgid, 0)
        signalled.append(pgid)
        killpg(pgid, signum)

    monkeypatch.setattr(os, "killpg", checked)

    result = run_in_process_tree(
        tree.command("exits"),
        timeout=30,
        request=ProcessTreeRequest(end_leftovers=True),
    )

    assert_that(result.returncode).is_equal_to(0)
    assert_that(result.stdout).contains("spawned")
    assert_that(signalled).is_equal_to(spawned)
    assert_that(tree.grandchild_alive()).is_false()
    _assert_reaped(spawned[0])


class _WindowsStylePopen(subprocess.Popen):  # type: ignore[type-arg]
    """Reads pipes as ``Popen`` does on Windows: in threads, to their end.

    Closing a buffered pipe waits for the read in progress, which is how a
    surviving pipe holder blocks ``Popen.__exit__`` there.
    """

    def communicate(self, input: Any = None, timeout: float | None = None) -> Any:
        """Wait for the pipes in reader threads, up to *timeout*.

        Args:
            input: Unused.
            timeout: Seconds to wait.

        Returns:
            Empty output.

        Raises:
            subprocess.TimeoutExpired: A pipe is still open.
        """
        if not hasattr(self, "_pipe_threads"):
            self._pipe_threads = [
                threading.Thread(target=pipe.read, daemon=True)
                for pipe in (self.stdout, self.stderr)
                if pipe is not None
            ]
            for thread in self._pipe_threads:
                thread.start()
        limit = time.monotonic() + (timeout or 0)
        for thread in self._pipe_threads:
            thread.join(max(0.0, limit - time.monotonic()))
            if thread.is_alive():
                raise subprocess.TimeoutExpired(self.args, timeout or 0)
        self.wait()
        return "", ""


@posix_only
def test_surviving_pipe_holder_does_not_block_the_cleanup(
    tree: _Tree,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stray process with the pipes open costs the drain time at most.

    Args:
        tree: Process tree under test.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr(subprocess, "Popen", _WindowsStylePopen)
    started = time.monotonic()

    with pytest.raises(subprocess.TimeoutExpired) as raised:
        run_in_process_tree(tree.command("escapes"), timeout=3)

    assert_that(time.monotonic() - started).is_less_than(15.0)
    assert_that(raised.value.output).contains("spawned")
    # It left the group, so it is the documented survivor; the fixture ends it.
    assert_that(tree.grandchild_alive(wait=0)).is_true()


def test_passed_deadline_spawns_nothing(tmp_path: Path) -> None:
    """The absolute deadline wins over a relative timeout with time left.

    Args:
        tmp_path: Temporary directory.
    """
    marker = tmp_path / "ran"
    command = [sys.executable, "-c", f"open({str(marker)!r}, 'w')"]

    with pytest.raises(subprocess.TimeoutExpired):
        run_in_process_tree(
            command,
            timeout=30,
            request=ProcessTreeRequest(deadline=time.monotonic()),
        )

    assert_that(marker.exists()).is_false()


def test_nested_requests_keep_the_stricter_terms() -> None:
    """An inner block cannot extend the deadline or spare leftovers."""
    with killing_process_tree(deadline=5.0, end_leftovers=True):
        with killing_process_tree(deadline=9.0):
            later = requested_process_tree()
        with killing_process_tree(deadline=2.0):
            earlier = requested_process_tree()
        with killing_process_tree():
            unset = requested_process_tree()

    assert_that(later).is_equal_to(ProcessTreeRequest(5.0, True))
    assert_that(earlier).is_equal_to(ProcessTreeRequest(2.0, True))
    assert_that(unset).is_equal_to(ProcessTreeRequest(5.0, True))


@pytest.fixture
def signalled_groups(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Record the process groups that are signalled, without doing it.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The group ids, filled in as they are signalled.
    """
    groups: list[int] = []
    monkeypatch.setattr(os, "killpg", lambda pgid, _signum: groups.append(pgid))
    return groups


@posix_only
def test_group_of_an_automatically_reaped_child_is_not_signalled(
    tree: _Tree,
    signalled_groups: list[int],
) -> None:
    """With ``SIGCHLD`` ignored the kernel frees the pid as the child exits.

    Args:
        tree: Process tree under test.
        signalled_groups: Groups that were signalled.
    """
    previous = signal.signal(signal.SIGCHLD, signal.SIG_IGN)
    try:
        result = run_in_process_tree(
            tree.command("exits"),
            timeout=30,
            request=ProcessTreeRequest(end_leftovers=True),
        )
    finally:
        signal.signal(signal.SIGCHLD, previous)

    assert_that(result.stdout).contains("spawned")
    assert_that(signalled_groups).is_empty()


@posix_only
def test_group_of_a_child_reaped_by_someone_else_is_not_signalled(
    signalled_groups: list[int],
) -> None:
    """A kill notices that the child was reaped since the last look.

    Args:
        signalled_groups: Groups that were signalled.
    """
    tree = process_tree._ProcessTree([sys.executable, "-c", "pass"], {})
    tree.read_output()
    os.waitpid(tree.process.pid, 0)

    tree.end(kill=True)

    assert_that(signalled_groups).is_empty()
    assert_that(process_tree._RUNNING).does_not_contain(tree)


@posix_only
def test_deadline_that_passes_while_waiting_for_the_lock_spawns_nothing(
    spawned: list[int],
) -> None:
    """The deadline is checked again once another thread lets go of the lock.

    Args:
        spawned: Pids of started children.
    """
    held = threading.Event()

    def hold() -> None:
        with process_tree._LOCK:
            held.set()
            time.sleep(1.0)

    holder = threading.Thread(target=hold)
    holder.start()
    held.wait(timeout=10)

    with pytest.raises(subprocess.TimeoutExpired):
        run_in_process_tree([sys.executable, "-c", "pass"], timeout=0.3)

    holder.join(timeout=10)
    assert_that(spawned).is_empty()


def test_child_that_finished_after_the_deadline_timed_out() -> None:
    """Being done when first looked at does not make a late run a success."""
    tree = process_tree._ProcessTree([sys.executable, "-c", "pass"], {})
    try:
        tree.read_output()
        in_time = tree.wait(time.monotonic() + 30)
        late = tree.wait(time.monotonic())
    finally:
        tree.end(kill=True)

    assert_that(in_time).is_true()
    assert_that(late).is_false()


@posix_only
@pytest.mark.parametrize("interrupted_call", [1, 2, 3, 4])
def test_ctrl_c_while_handlers_are_swapped_does_not_leak_them(
    monkeypatch: pytest.MonkeyPatch,
    interrupted_call: int,
) -> None:
    """Both signals end up at their default, whichever step is interrupted.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        interrupted_call: Which of the two installs and two restores raises.
    """
    numbers = (signal.SIGTERM, signal.SIGHUP)
    real = signal.signal
    before = [real(number, signal.SIG_DFL) for number in numbers]
    calls: list[int] = []

    def interrupting(signum: int, handler: Any) -> Any:
        calls.append(signum)
        installing = handler is not signal.SIG_DFL
        if installing:
            real(signum, handler)
        if len(calls) == interrupted_call:
            raise KeyboardInterrupt
        return None if installing else real(signum, handler)

    try:
        monkeypatch.setattr(signal, "signal", interrupting)
        with pytest.raises(KeyboardInterrupt):
            with process_tree.killing_trees_on_termination():
                pass
        after = [signal.getsignal(number) for number in numbers]
    finally:
        for number, handler in zip(numbers, before, strict=True):
            real(number, handler)

    assert_that(after).is_equal_to([signal.SIG_DFL, signal.SIG_DFL])


@posix_only
def test_reaped_child_is_not_signalled_while_poll_cannot_tell(
    signalled_groups: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lost ownership is recorded even if ``Popen`` has no status to show.

    Args:
        signalled_groups: Groups that were signalled.
        monkeypatch: Pytest monkeypatch fixture.
    """
    tree = process_tree._ProcessTree([sys.executable, "-c", "pass"], {})
    tree.read_output()
    child: Any = tree.process
    os.waitpid(child.pid, 0)
    signalled: list[int] = []

    with monkeypatch.context() as patched:
        patched.setattr(os, "kill", lambda pid, _signum: signalled.append(pid))
        # Another thread in ``poll`` holds this, which makes ours return None.
        with child._waitpid_lock:
            tree.kill()
            status = child.returncode
    tree.end(kill=False)

    assert_that(status).is_none()
    assert_that(tree.ownership_lost).is_true()
    assert_that(signalled_groups + signalled).is_empty()


@posix_only
def test_exit_noticed_after_the_deadline_is_a_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An exit check that outlasts the deadline does not report success.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    tree = process_tree._ProcessTree([sys.executable, "-c", "pass"], {})
    try:
        tree.read_output()
        assert_that(tree.wait(time.monotonic() + 30)).is_true()
        is_zombie = process_tree._is_zombie

        def delayed(pid: int) -> bool:
            time.sleep(0.6)
            return is_zombie(pid)

        monkeypatch.setattr(process_tree, "_is_zombie", delayed)
        finished = tree.wait(time.monotonic() + 0.3)
    finally:
        tree.end(kill=True)

    assert_that(finished).is_false()
