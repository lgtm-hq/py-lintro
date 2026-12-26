"""Windows tree ownership, against a scripted ``kernel32`` (#3886)."""

from __future__ import annotations

import ctypes
import subprocess  # nosec B404 - replaced by a recorder, nothing is run
import sys
from typing import Any

import pytest
from assertpy import assert_that

from lintro.utils import process_tree, windows_job
from lintro.utils.windows_job import (
    CREATE_SUSPENDED,
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    ExtendedLimits,
    WindowsJob,
)

_JOB = 77
_CHILD_HANDLE = 55


class _Kernel32:
    """Tracks one job the way Windows would."""

    def __init__(self, failing: str = "") -> None:
        """Start without a job.

        Args:
            failing: Name of the call that reports failure.
        """
        self.failing = failing
        self.members: list[int] = []
        self.flags = 0
        self.open = False
        self.killed: list[int] = []
        self.steps: list[str] = []

    def CreateJobObjectW(  # noqa: N802 - Win32 name
        self,
        _security: None,
        _name: None,
    ) -> int | None:
        """Open the job.

        Args:
            _security: Unused.
            _name: Unused.

        Returns:
            Its handle, or None on failure.
        """
        self.open = self.failing != "CreateJobObjectW"
        return _JOB if self.open else None

    def SetInformationJobObject(  # noqa: N802 - Win32 name
        self,
        _job: int,
        kind: int,
        limits: Any,
        size: int,
    ) -> int:
        """Store the limit flags.

        Args:
            _job: Unused.
            kind: Must be the extended limits class.
            limits: Reference to the structure.
            size: Its size.

        Returns:
            Nonzero on success.
        """
        if self.failing == "SetInformationJobObject":
            return 0
        assert_that(kind).is_equal_to(9)
        assert_that(size).is_equal_to(ctypes.sizeof(ExtendedLimits))
        self.flags = limits._obj.BasicLimitInformation.LimitFlags
        return 1

    def AssignProcessToJobObject(  # noqa: N802 - Win32 name
        self,
        _job: int,
        process: int,
    ) -> int:
        """Add a process.

        Args:
            _job: Unused.
            process: The process handle.

        Returns:
            Nonzero on success.
        """
        if self.failing == "AssignProcessToJobObject":
            return 0
        self.members.append(process)
        self.steps.append("assigned")
        return 1

    def resume(self, process: int) -> bool:
        """Resume a process, standing in for ``NtResumeProcess``.

        Args:
            process: The process handle.

        Returns:
            True on success.
        """
        self.steps.append(f"resumed {process}")
        return self.failing != "NtResumeProcess"

    def TerminateJobObject(  # noqa: N802 - Win32 name
        self,
        _job: int,
        _status: int,
    ) -> int:
        """End the members.

        Args:
            _job: Unused.
            _status: Unused.

        Returns:
            Nonzero on success.
        """
        if self.failing == "TerminateJobObject":
            return 0
        self._end_members()
        return 1

    def CloseHandle(  # noqa: N802 - Win32 name
        self,
        _job: int,
    ) -> int:
        """Close the job, ending its members if it was told to.

        Args:
            _job: Unused.

        Returns:
            Nonzero on success.
        """
        if self.failing == "CloseHandle":
            return 0
        self.open = False
        if self.flags & JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE:
            self._end_members()
        return 1

    def _end_members(self) -> None:
        """Move every member to the killed ones."""
        self.killed += self.members
        self.members = []


class _Child:
    """A child that only records being killed."""

    pid = 4321
    returncode: int | None = None
    stdout = None
    stderr = None
    _handle = _CHILD_HANDLE

    #: The last child started, for a start that ends in an exception.
    latest: _Child

    def __init__(self, *_args: Any, **kwargs: Any) -> None:
        """Start alive.

        Args:
            *_args: Unused.
            **kwargs: Arguments for ``Popen``.
        """
        self.killed = False
        self.flags = kwargs.get("creationflags", 0)
        _Child.latest = self

    def kill(self) -> None:
        """Record the direct kill."""
        self.killed = True
        self.returncode = 1

    def poll(self) -> int | None:
        """Return the exit status.

        Returns:
            None while alive.
        """
        return self.returncode


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Pretend to be on Windows, where ``taskkill`` finds no process.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The commands run, filled in as they are.
    """
    seen: list[list[str]] = []

    def run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 128)

    monkeypatch.setenv("SYSTEMROOT", r"D:\Win")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", _Child)
    return seen


def _start(
    monkeypatch: pytest.MonkeyPatch,
    kernel32: _Kernel32,
) -> tuple[process_tree._ProcessTree, _Child]:
    """Start a fake child on the fake Windows.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        kernel32: The scripted library.

    Returns:
        The tree and its child.
    """
    monkeypatch.setattr(windows_job, "_load_kernel32", lambda: kernel32)
    monkeypatch.setattr(windows_job, "_resume_process", kernel32.resume)
    tree = process_tree._ProcessTree(["pytest"], {})
    child: Any = tree.process
    return tree, child


def test_limits_match_the_windows_layout() -> None:
    """The structure has the size Windows checks it against."""
    expected = 144 if ctypes.sizeof(ctypes.c_void_p) == 8 else 112

    assert_that(ctypes.sizeof(ExtendedLimits)).is_equal_to(expected)


def test_child_is_in_the_job_before_it_runs(
    monkeypatch: pytest.MonkeyPatch,
    commands: list[list[str]],
) -> None:
    """The child starts suspended and is resumed only as a job member.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        commands: Commands run instead of the job.
    """
    kernel32 = _Kernel32()

    _, child = _start(monkeypatch, kernel32)

    assert_that(child.flags & CREATE_SUSPENDED).is_equal_to(CREATE_SUSPENDED)
    assert_that(kernel32.steps).is_equal_to(["assigned", f"resumed {_CHILD_HANDLE}"])
    assert_that(child.killed).is_false()
    assert_that(commands).is_empty()


def test_killing_ends_the_job_and_needs_no_taskkill(
    monkeypatch: pytest.MonkeyPatch,
    commands: list[list[str]],
) -> None:
    """The Job Object is the first choice for ending the tree.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        commands: Commands run instead of the job.
    """
    kernel32 = _Kernel32()
    tree, child = _start(monkeypatch, kernel32)
    assert_that(kernel32.members).is_equal_to([_CHILD_HANDLE])
    assert_that(kernel32.flags).is_equal_to(JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)

    tree.end(kill=True)

    assert_that(kernel32.killed).is_equal_to([_CHILD_HANDLE])
    assert_that(kernel32.open).is_false()
    assert_that(commands).is_empty()
    assert_that(child.killed).is_true()


def test_finished_run_leaves_the_job_members_running(
    monkeypatch: pytest.MonkeyPatch,
    commands: list[list[str]],
) -> None:
    """Closing the job of a finished child spares background processes.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        commands: Commands run instead of the job.
    """
    kernel32 = _Kernel32()
    tree, child = _start(monkeypatch, kernel32)
    child.returncode = 0

    tree.end(kill=False)

    assert_that(kernel32.open).is_false()
    assert_that(kernel32.killed).is_empty()
    assert_that(child.killed).is_false()
    assert_that(commands).is_empty()


@pytest.mark.parametrize("failing", ["SetInformationJobObject", "CloseHandle"])
def test_background_processes_survive_a_job_that_cannot_be_released(
    monkeypatch: pytest.MonkeyPatch,
    commands: list[list[str]],
    failing: str,
) -> None:
    """A job that would still kill its members is left open instead.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        commands: Commands run instead of the job.
        failing: The call that fails during the release.
    """
    kernel32 = _Kernel32()
    tree, child = _start(monkeypatch, kernel32)
    child.returncode = 0
    kernel32.failing = failing

    tree.end(kill=False)

    assert_that(kernel32.open).is_true()
    assert_that(kernel32.members).is_equal_to([_CHILD_HANDLE])
    assert_that(commands).is_empty()


@pytest.mark.parametrize(
    "failing",
    [
        "CreateJobObjectW",
        "SetInformationJobObject",
        "AssignProcessToJobObject",
        "NtResumeProcess",
    ],
)
def test_child_no_job_can_own_is_ended_without_running(
    monkeypatch: pytest.MonkeyPatch,
    commands: list[list[str]],
    failing: str,
) -> None:
    """The start fails, and the suspended child does not stay behind.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        commands: Commands run instead of the job.
        failing: The call that fails.
    """
    kernel32 = _Kernel32(failing)

    with pytest.raises(OSError, match="No Job Object could own pytest"):
        _start(monkeypatch, kernel32)

    assert_that(_Child.latest.killed).is_true()
    assert_that(kernel32.open).is_false()
    # ``taskkill`` stands in unless there is a job to terminate.
    assert_that(commands).is_length(0 if failing == "NtResumeProcess" else 1)


@pytest.mark.parametrize(
    ("failure", "expected", "message"),
    [
        (OSError("no ntdll"), OSError, "No Job Object could own pytest"),
        (None, OSError, "No Job Object could own pytest"),
        (RuntimeError("audit hook"), RuntimeError, "audit hook"),
    ],
    ids=["no-library", "no-function", "unexpected-error"],
)
def test_child_that_cannot_be_resumed_is_cleaned_up(
    monkeypatch: pytest.MonkeyPatch,
    commands: list[list[str]],
    failure: Exception | None,
    expected: type[Exception],
    message: str,
) -> None:
    """A lookup that raises ends the suspended child and closes its job.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        commands: Commands run instead of the job.
        failure: What loading ``ntdll`` raises, or None if only the function
            is missing.
        expected: Type of the exception the start fails with.
        message: Its message.
    """

    def load(_name: str) -> object:
        if failure is not None:
            raise failure
        return object()

    kernel32 = _Kernel32()
    monkeypatch.setattr(windows_job, "_load_kernel32", lambda: kernel32)
    monkeypatch.setattr(ctypes, "WinDLL", load, raising=False)

    with pytest.raises(expected, match=message):
        process_tree._ProcessTree(["pytest"], {})

    assert_that(_Child.latest.killed).is_true()
    assert_that(kernel32.killed).is_equal_to([_CHILD_HANDLE])
    assert_that(kernel32.open).is_false()
    running = [tree.process for tree in process_tree._RUNNING]
    assert_that(running).does_not_contain(_Child.latest)
    assert_that(commands).is_empty()


def test_failed_job_falls_back_to_taskkill_and_the_child(
    monkeypatch: pytest.MonkeyPatch,
    commands: list[list[str]],
) -> None:
    """If the job cannot be ended, ``taskkill`` and a direct kill follow.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        commands: Commands run instead of the job.
    """
    kernel32 = _Kernel32("TerminateJobObject")
    tree, child = _start(monkeypatch, kernel32)

    tree.end(kill=True)

    assert_that(commands).is_equal_to(
        [[r"D:\Win\System32\taskkill.exe", "/F", "/T", "/PID", "4321"]],
    )
    assert_that(child.killed).is_true()
    assert_that(kernel32.open).is_false()


@pytest.mark.parametrize(("status", "ended"), [(0, True), (128, False)])
def test_taskkill_status_is_reported(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    ended: bool,
) -> None:
    """A nonzero ``taskkill`` status counts as a failure.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        status: Exit status of ``taskkill``.
        ended: Whether the tree is reported as ended.
    """
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **_kwargs: subprocess.CompletedProcess(cmd, status),
    )

    assert_that(process_tree._taskkill(4321)).is_equal_to(ended)


def test_missing_taskkill_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ``taskkill`` that cannot start counts as a failure.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """

    def missing(cmd: list[str], **_kwargs: Any) -> None:
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(subprocess, "run", missing)

    assert_that(process_tree._taskkill(4321)).is_false()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has Job Objects")
def test_no_job_outside_windows() -> None:
    """Asking for a job elsewhere yields none instead of failing."""
    child: Any = _Child()

    assert_that(WindowsJob.owning(child)).is_none()
