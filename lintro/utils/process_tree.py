"""Run a tool so that stopping it also stops everything it spawned (#3886).

``subprocess.run`` kills only the direct child when its timeout expires, so a
test runner's own subprocesses survive as orphans. A plugin that spawns such a
tool makes its call inside :func:`killing_process_tree`, and the child then
owns its tree: a session of its own on POSIX, whose process group can be
signalled, and a Job Object on Windows (:mod:`lintro.utils.windows_job`). The
shared runner does the same for every tool :func:`can_own_process_tree` allows
(#3980).

On POSIX a descendant that calls ``setsid()`` (or moves to another process
group) is no longer in that group. It is not killed, and nothing here waits
for it either.

Three rules keep the cleanup sound:

- The child stays unreaped until its group has been signalled for the last
  time. Its pid, which is the group id, cannot be reused before that.
- Signals that arrive while the child is being started or torn down are held
  back (:class:`_SignalGate`), so none can skip a step.
- Nothing waits without a limit. Output is read by daemon threads that own
  their pipe, so one a stray process holds open is abandoned, never closed
  from outside, which blocks on Windows for as long as the read does.

A child in its own session no longer receives the signals sent to lintro's
process group (Ctrl-C, a CI runner's ``SIGTERM``), so they are passed on here,
by the signal handler itself: it reaches a tool whichever thread runs it.
"""

from __future__ import annotations

import contextlib
import ctypes
import io
import os
import signal
import subprocess  # nosec B404 - subprocess used safely with shell=False
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import PureWindowsPath
from types import FrameType, TracebackType
from typing import IO, Any

from loguru import logger

from lintro.utils.wait_cancel import waits_cancelled
from lintro.utils.windows_job import CREATE_SUSPENDED, WindowsJob

#: How often a running child checks whether its parallel run was interrupted.
POLL_SECONDS: float = 0.1
#: How often a wait for a process to exit looks again.
EXIT_POLL_SECONDS: float = 0.01
#: How long to collect the output of a tree that has just been killed.
DRAIN_SECONDS: float = 1.0
#: How long an interrupted child has to tear down, as ``subprocess.run`` allows.
INTERRUPT_GRACE_SECONDS: float = 0.25
#: How long a killed child may take to die before it is given up on.
REAP_SECONDS: float = 5.0
#: How long the Windows fallback may take.
TASKKILL_SECONDS: float = 5.0

_READ_BYTES: int = 65536


@dataclass(frozen=True)
class ProcessTreeRequest:
    """How the captured calls in a :func:`killing_process_tree` block run.

    Attributes:
        deadline: :func:`time.monotonic` time by which they must be done.
        end_leftovers: Whether processes that outlive a finished child are
            ended too.
        on_line: Called from another thread with each line of output as it
            arrives. Stderr is then merged into stdout.
    """

    deadline: float | None = None
    end_leftovers: bool = False
    on_line: Callable[[str], None] | None = None


_REQUESTED: ContextVar[ProcessTreeRequest | None] = ContextVar(
    "lintro_process_tree_request",
    default=None,
)


@contextlib.contextmanager
def killing_process_tree(
    *,
    deadline: float | None = None,
    end_leftovers: bool = False,
    on_line: Callable[[str], None] | None = None,
) -> Iterator[None]:
    """Make captured text-mode calls in this block own their process tree.

    A nested block keeps what the outer one asked for: the earlier deadline
    holds, and leftovers are ended if either says so.

    Args:
        deadline: :func:`time.monotonic` time by which the calls must be done.
            Being absolute, it also covers the work before the spawn.
        end_leftovers: Also end processes that outlive a finished child.
        on_line: Called with each line of output; see
            :class:`ProcessTreeRequest`. Not inherited by a nested block.

    Yields:
        None: Context in which :func:`requested_process_tree` is set.
    """
    outer = _REQUESTED.get()
    if outer is not None:
        end_leftovers = end_leftovers or outer.end_leftovers
        if outer.deadline is not None:
            deadline = (
                outer.deadline if deadline is None else min(outer.deadline, deadline)
            )
    token = _REQUESTED.set(ProcessTreeRequest(deadline, end_leftovers, on_line))
    try:
        yield
    finally:
        _REQUESTED.reset(token)


def requested_process_tree() -> ProcessTreeRequest | None:
    """Return what the enclosing :func:`killing_process_tree` block asked for.

    Returns:
        The request, or None outside such a block.
    """
    return _REQUESTED.get()


def _until(done: Callable[[], bool], seconds: float) -> bool:
    """Wait until *done* holds.

    Args:
        done: Condition to check.
        seconds: How long to wait at most.

    Returns:
        Whether it held in time.
    """
    limit = time.monotonic() + seconds
    while not done():
        if time.monotonic() >= limit:
            return False
        time.sleep(EXIT_POLL_SECONDS)
    return True


def _is_zombie(pid: int) -> bool:
    """Report whether a child exited, leaving it unreaped.

    Args:
        pid: Pid of a child.

    Returns:
        False while it runs.

    Raises:
        OSError: A ``ChildProcessError`` when the child was reaped already.
    """
    if hasattr(os, "waitid"):
        flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
        return os.waitid(os.P_PID, pid, flags) is not None
    # Python before 3.13 leaves ``waitid`` out on macOS. The numbers are
    # ``P_PID`` and ``WEXITED | WNOHANG | WNOWAIT`` there; the status struct
    # starts with the signal number, which stays 0 without a status.
    status = (ctypes.c_int * 64)()
    if ctypes.CDLL(None, use_errno=True).waitid(1, pid, status, 0x4 | 0x1 | 0x20):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
    return status[0] != 0


class _PipeReader(threading.Thread):
    """Collects one output pipe in the background and closes it at its end."""

    def __init__(
        self,
        pipe: IO[bytes],
        on_line: Callable[[str], None] | None = None,
    ) -> None:
        """Take over *pipe*.

        Args:
            pipe: Unbuffered pipe, used by this thread alone from now on.
            on_line: Called with each line as it arrives, without its newline.
        """
        super().__init__(name="lintro-pipe-reader", daemon=True)
        self._pipe = pipe
        self._on_line = on_line
        self._chunks: list[bytes] = []
        self._abandoned = False

    def run(self) -> None:
        """Read until every writer has closed the pipe."""
        with contextlib.suppress(OSError), self._pipe:
            if self._on_line is not None:
                on_line: Callable[[str], None] | None = self._on_line
                for line in io.TextIOWrapper(self._pipe, errors="replace"):
                    if self._abandoned:
                        break
                    self._chunks.append(line.encode())
                    try:
                        if on_line is not None:
                            on_line(line.removesuffix("\n"))
                    except Exception:
                        logger.exception("Line handler failed; it gets no more lines")
                        on_line = None
                return
            while chunk := self._pipe.read(_READ_BYTES):
                if self._abandoned:
                    break
                self._chunks.append(chunk)

    def abandon(self) -> None:
        """Stop collecting. A read in progress ends with the last writer."""
        self._abandoned = True

    def text(self, errors: str | None) -> str:
        """Decode what was collected as ``subprocess`` text mode would.

        Args:
            errors: The ``errors`` handler, or None for strict decoding.

        Returns:
            The text, with universal newlines. Line by line, the last newline
            is left out.
        """
        data = io.BytesIO(b"".join(self._chunks))
        if self._on_line is not None:  # Decoded once already, by ``run``.
            return data.getvalue().decode().removesuffix("\n")
        return io.TextIOWrapper(data, errors=errors).read()


class _ProcessTree:
    """A running child, its output, and everything it spawned."""

    def __init__(self, cmd: list[str], popen_kwargs: dict[str, Any]) -> None:
        """Start the child and register it in one step.

        Args:
            cmd: Command to spawn.
            popen_kwargs: Further :class:`subprocess.Popen` arguments.

        Raises:
            OSError: The child could not be started, or Windows would not let
                a Job Object own it.
        """
        on_windows = sys.platform == "win32"
        self.command = cmd[0]
        self.job: WindowsJob | None = None
        #: Set once the child was reaped elsewhere: its pid may be reused.
        self.ownership_lost = False
        #: Set once a Ctrl-C was passed on: what outlives the child must end too.
        self.interrupted = False
        self.readers: list[_PipeReader] = []
        with _LOCK:
            self.process: subprocess.Popen[bytes] = (
                subprocess.Popen(  # nosec B603 - args list, shell=False
                    cmd,
                    stdout=subprocess.PIPE,
                    bufsize=0,
                    start_new_session=not on_windows,
                    # It must not start anything before the job owns it.
                    creationflags=CREATE_SUSPENDED if on_windows else 0,
                    **{"stderr": subprocess.PIPE, **popen_kwargs},
                )
            )
            _RUNNING.add(self)
            if on_windows:
                refusal = f"No Job Object could own {self.command}"
                resumed = False
                try:
                    self.job = WindowsJob.owning(self.process)
                    resumed = self.job is not None and self.job.resume(self.process)
                except (OSError, AttributeError) as exc:
                    raise OSError(refusal) from exc
                finally:
                    # Whatever was raised, no suspended child stays behind.
                    if not resumed:
                        self.end(kill=True)
                if not resumed:
                    raise OSError(refusal)

    def _has_exited(self) -> bool:
        """Report whether the child exited, without reaping it on POSIX.

        ``Popen.poll`` would reap it and so free its pid for reuse while the
        process group may still have to be signalled.

        Returns:
            True once it has exited.
        """
        if self.ownership_lost or self.process.returncode is not None:
            return True
        if sys.platform == "win32":
            return self.process.poll() is not None
        try:
            return _is_zombie(self.process.pid)
        except ChildProcessError:
            # ``SIGCHLD`` is ignored, or something waits for any child.
            self.ownership_lost = True
            return True

    def read_output(self, on_line: Callable[[str], None] | None = None) -> None:
        """Start collecting stdout and stderr.

        Args:
            on_line: Called with each line of output as it arrives.
        """
        for pipe in (self.process.stdout, self.process.stderr):
            if pipe is not None:
                reader = _PipeReader(pipe, on_line)
                reader.start()
                self.readers.append(reader)

    def wait(self, deadline: float, *, for_output: bool = True) -> bool:
        """Wait for the child to exit.

        Args:
            deadline: :func:`time.monotonic` time to stop waiting.
            for_output: Also wait until no process holds the pipes, which a
                descendant can do long after the child exited. A Ctrl-C ends
                that.

        Returns:
            False when the deadline passed first.

        Raises:
            RuntimeError: The parallel run waiting on this child was
                interrupted.
        """
        while True:
            # First, so a run that finished too late still counts as timed out.
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            reading = next((r for r in self.readers if r.is_alive()), None)
            for_output = for_output and not self.interrupted
            if (reading is None or not for_output) and self._has_exited():
                return time.monotonic() < deadline  # The check may be delayed.
            if waits_cancelled():
                raise RuntimeError(f"Interrupted while running {self.command}")
            if reading is None:
                time.sleep(min(EXIT_POLL_SECONDS, remaining))
            else:
                reading.join(min(POLL_SECONDS, remaining))

    def interrupt(self, hurry: Callable[[], bool]) -> None:
        """Give the child a moment to exit after a Ctrl-C.

        It has had the Ctrl-C already, from :class:`_CtrlCRelay` or, on
        Windows, from the console it shares with lintro.

        Args:
            hurry: Whether to stop waiting, because of another Ctrl-C.
        """
        _until(
            lambda: hurry() or self._has_exited(),
            INTERRUPT_GRACE_SECONDS,
        )

    def _signal_group(self, signum: int) -> None:
        """Signal the child's process group while its pid is still ours.

        The child leads its group, so its pid is the group id, and the group
        outlives a leader that exited while descendants remain. Once the child
        is reaped, by anyone, the number may belong to someone else, so what
        is left of the group is then spared.

        Args:
            signum: Signal to send.
        """
        if sys.platform == "win32":
            return
        with _LOCK:
            self._has_exited()  # Notices a child reaped elsewhere.
            if not self.ownership_lost and self.process.returncode is None:
                # macOS answers EPERM for a group of zombies.
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(self.process.pid, signum)

    def kill(self) -> None:
        """Forcefully end the child and its descendants."""
        with _LOCK:
            if sys.platform != "win32":
                self._signal_group(signal.SIGKILL)
            elif self.job is None or not self.job.terminate():
                _taskkill(self.process.pid)
            # Covers a child that left its group, or a failed ``taskkill``.
            if not self._has_exited():
                with contextlib.suppress(OSError):
                    self.process.kill()

    def end(self, *, kill: bool) -> None:
        """Release the child within a bounded time, whatever holds its pipes.

        Args:
            kill: Whether to kill the tree first.
        """
        try:
            if kill:
                self.kill()
        finally:
            self._reap()
            limit = time.monotonic() + DRAIN_SECONDS
            for reader in self.readers:
                reader.join(max(0.0, limit - time.monotonic()))
                reader.abandon()
            if self.job is not None:
                if kill:
                    self.job.close()
                else:
                    self.job.release()

    def _reap(self) -> None:
        """Collect the exit status, so that no zombie stays behind."""
        exited = _until(self._has_exited, REAP_SECONDS)
        with _LOCK:
            # Together, so a signal handler never finds a tree whose child
            # was just reaped by another thread. A Ctrl-C came before this, and
            # what outlived the child ends here, or it finds no tree.
            if self.interrupted:
                self.kill()
            _RUNNING.discard(self)
            self.process.poll()
        if not exited:
            logger.warning(f"Process {self.process.pid} did not exit when killed")

    def output(self, errors: str | None) -> tuple[str, str]:
        """Return the collected text.

        Args:
            errors: The ``errors`` handler, or None for strict decoding.

        Returns:
            Stdout and stderr, which is empty when merged into stdout.
        """
        stdout, *stderr = (reader.text(errors) for reader in self.readers)
        return stdout, "".join(stderr)


#: Trees that are running now, in any thread.
_RUNNING: set[_ProcessTree] = set()
#: Held while a child is started and registered, signalled, or reaped, so a
#: signal handler in the main thread never sees a worker halfway through.
#: Reentrant because one termination signal can interrupt another's handler.
_LOCK = threading.RLock()


def _taskkill(pid: int) -> bool:
    """End a Windows process tree that no Job Object holds.

    Args:
        pid: Pid of the child, whose handle is still open.

    Returns:
        True when ``taskkill`` reported success.
    """
    system_root = os.environ.get("SYSTEMROOT", r"C:\Windows")
    taskkill = PureWindowsPath(system_root, "System32", "taskkill.exe")
    try:
        status = subprocess.run(  # nosec B603 - fixed argv, shell=False
            [str(taskkill), "/F", "/T", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=TASKKILL_SECONDS,
            check=False,
        ).returncode
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning(f"taskkill did not run, processes may be left over: {exc}")
        return False
    if status != 0:
        logger.warning(f"taskkill exited {status}, processes may be left over")
    return status == 0


class _SignalGate:
    """Holds signals back while the child is started and torn down.

    Without it a signal could raise after the child was spawned but before it
    was registered, or a second Ctrl-C could skip the kill the first one
    started. Held signals reach their handler when the gate opens or is left.
    A handler that raises leaves the gate closed, so nothing interrupts the
    cleanup it causes.

    Python runs handlers in the main thread only, so elsewhere this does
    nothing.
    """

    def __init__(self) -> None:
        """Start closed."""
        self._held = True
        self._previous: dict[int, Callable[[int, FrameType | None], Any]] = {}
        self.pending: list[int] = []

    def __enter__(self) -> _SignalGate:
        """Take over the signals that have a Python handler.

        Returns:
            This gate.
        """
        if threading.current_thread() is threading.main_thread():
            # Ctrl-C comes first and goes last: it is the one that raises.
            for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGQUIT"):
                signum = getattr(signal, name, None)
                previous = None if signum is None else signal.getsignal(signum)
                if signum is not None and callable(previous):
                    self._previous[signum] = previous
                    signal.signal(signum, self._receive)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Give the signals back and deliver the ones still held.

        Args:
            exc_type: Type of the exception leaving the block, if any.
            exc: The exception.
            traceback: Its traceback.
        """
        self._held = True
        for signum, previous in reversed(self._previous.items()):
            signal.signal(signum, previous)
        held = set(self.pending)
        if exc_type is not None and issubclass(exc_type, KeyboardInterrupt):
            held.discard(signal.SIGINT)
        for signum in sorted(held, key=lambda number: number == signal.SIGINT):
            signal.raise_signal(signum)

    def _receive(self, signum: int, frame: FrameType | None) -> None:
        """Hold a signal back, or pass it on while the gate is open.

        Args:
            signum: The signal.
            frame: The interrupted frame.
        """
        self.pending.append(signum)
        if not self._held:
            self._deliver(frame)

    def _deliver(self, frame: FrameType | None) -> None:
        """Open the gate and hand held signals to their handlers.

        Args:
            frame: The interrupted frame.
        """
        while True:
            self._held = False
            if not self.pending:
                return
            self._held = True
            if self.pending:
                signum = self.pending.pop(0)
                self._previous[signum](signum, frame)

    def open(self) -> None:
        """Let signals through, starting with the held ones."""
        self._deliver(None)

    def hold(self) -> None:
        """Hold back signals from now on."""
        self._held = True


@dataclass(frozen=True)
class _CtrlCRelay:
    """Sends a Ctrl-C to every running tree, then to the handler it wraps.

    Attributes:
        handler: The handler that was installed, which still decides what the
            Ctrl-C does to lintro.
    """

    handler: Callable[[int, FrameType | None], Any]

    def __call__(self, signum: int, frame: FrameType | None) -> None:
        """Pass the signal on.

        Args:
            signum: ``SIGINT``.
            frame: The interrupted frame.
        """
        with _LOCK:
            for tree in list(_RUNNING):
                tree.interrupted = True
                tree._signal_group(signum)
        self.handler(signum, frame)


def can_own_process_tree() -> bool:
    """Report whether a tool started now may leave lintro's process group.

    It may where lintro is sure to pass Ctrl-C on. Python runs handlers in the
    main thread only, so another thread needs the main thread to be inside
    :func:`killing_trees_on_termination`. Elsewhere, as in a library caller's
    own thread, the terminal must keep reaching the tool directly.

    Returns:
        True when it may. Always False on Windows, where this is untested.
    """
    if sys.platform == "win32":
        return False
    ctrl_c = signal.getsignal(signal.SIGINT)
    if threading.current_thread() is threading.main_thread():
        return callable(ctrl_c) or ctrl_c is signal.SIG_IGN
    return signal.getsignal(signal.SIGTERM) is not signal.SIG_DFL and (
        isinstance(ctrl_c, _CtrlCRelay) or ctrl_c is signal.SIG_IGN
    )


@contextlib.contextmanager
def killing_trees_on_termination() -> Iterator[None]:
    """Kill running trees if a signal such as ``SIGTERM`` would end lintro.

    Only a default disposition is replaced, and only from the main thread,
    which is the one place Python allows a handler to be installed, so a
    parallel dispatch enters this on behalf of its workers. The signal is
    raised again once the trees are gone, so lintro still dies from it.
    Ctrl-C keeps its handler, behind a :class:`_CtrlCRelay`.

    Yields:
        None: Context during which the handlers are installed.

    Raises:
        KeyboardInterrupt: Ctrl-C while the handlers were being removed,
            raised once they are.
    """
    if (
        sys.platform == "win32"
        or threading.current_thread() is not threading.main_thread()
    ):
        yield
        return

    def handle(signum: int, _frame: FrameType | None) -> None:
        # Held until lintro is gone, so no worker starts another tree.
        with _LOCK:
            for tree in list(_RUNNING):
                tree.kill()
            signal.signal(signum, signal.SIG_DFL)
            signal.raise_signal(signum)
            os._exit(128 + signum)  # Pid 1, as in a container, survives that.

    replaced: list[tuple[signal.Signals, Any]] = []
    try:
        for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
            if signal.getsignal(signum) is signal.SIG_DFL:
                # Noted first: a Ctrl-C in between must not leak the handler.
                replaced.append((signum, signal.SIG_DFL))
                signal.signal(signum, handle)
        ctrl_c = signal.getsignal(signal.SIGINT)
        if callable(ctrl_c) and not isinstance(ctrl_c, _CtrlCRelay):
            replaced.append((signal.SIGINT, ctrl_c))
            signal.signal(signal.SIGINT, _CtrlCRelay(ctrl_c))
        yield
    finally:
        interrupted = False
        while replaced:
            try:
                signal.signal(*replaced[-1])
                replaced.pop()
            except KeyboardInterrupt:
                interrupted = True
        if interrupted:
            raise KeyboardInterrupt


def _feed(pipe: IO[bytes], data: bytes) -> None:
    """Write *data* to a child's stdin and close it.

    Args:
        pipe: Unbuffered pipe, used by the calling thread alone.
        data: What the child reads.
    """
    # The child may exit, or be killed, without reading all of it.
    with contextlib.suppress(OSError), pipe:
        view = memoryview(data)
        while view:
            view = view[pipe.write(view) :]


def run_in_process_tree(
    cmd: list[str],
    *,
    timeout: float,
    request: ProcessTreeRequest | None = None,
    errors: str | None = None,
    input_bytes: bytes | None = None,
    **popen_kwargs: Any,
) -> subprocess.CompletedProcess[str]:
    """Run *cmd* capturing text output, killing its whole tree if stopped.

    A timeout, an interruption or any other error ends every process in the
    tree. A run that finishes on its own leaves background processes alone
    unless *request* says otherwise.

    Args:
        cmd: Command to spawn, already validated.
        timeout: Seconds the command may run.
        request: An absolute deadline, which holds even when *timeout* would
            allow more, and what to do with leftovers.
        errors: The ``errors`` handler for decoding output, or None for
            strict decoding.
        input_bytes: What the command reads from stdin, if anything.
        **popen_kwargs: Further :class:`subprocess.Popen` arguments.

    Returns:
        The completed process with decoded stdout and stderr.

    Raises:
        subprocess.TimeoutExpired: The command timed out, or the deadline had
            passed before it could start. It carries whatever output was
            collected.
        RuntimeError: The parallel run was interrupted.
        KeyboardInterrupt: Ctrl-C, re-raised once the tree is gone.
    """
    request = request or ProcessTreeRequest()
    deadline = time.monotonic() + timeout
    if request.deadline is not None:
        deadline = min(deadline, request.deadline)
    if waits_cancelled():
        raise RuntimeError(f"Interrupted before running {cmd[0]}")
    if input_bytes is not None:
        popen_kwargs["stdin"] = subprocess.PIPE
    if request.on_line is not None:
        popen_kwargs["stderr"] = subprocess.STDOUT

    with killing_trees_on_termination(), _SignalGate() as gate:
        with _LOCK:
            # Checked while holding the lock, which can take a while to get.
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(cmd, timeout)
            tree = _ProcessTree(cmd, popen_kwargs)
        finished = False
        try:
            # Two levels: a signal that raises before ``hold`` takes effect
            # has closed the gate itself, and still meets the outer handlers.
            try:
                tree.read_output(request.on_line)
                if tree.process.stdin is not None:
                    threading.Thread(
                        target=_feed,
                        args=(tree.process.stdin, input_bytes or b""),
                        daemon=True,
                    ).start()
                gate.open()
                finished = tree.wait(
                    deadline,
                    for_output=not request.end_leftovers,
                )
            finally:
                gate.hold()
        except KeyboardInterrupt:
            finished = False
            tree.interrupt(hurry=lambda: bool(gate.pending))
            raise
        finally:
            tree.end(kill=request.end_leftovers or not finished)

    # A character cut off by the kill must not replace the timeout.
    stdout, stderr = tree.output(errors if finished else "replace")
    if not finished:
        raise subprocess.TimeoutExpired(cmd, timeout, output=stdout, stderr=stderr)
    return subprocess.CompletedProcess(
        cmd,
        tree.process.returncode,
        stdout,
        stderr,
    )
