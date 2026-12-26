"""Own a child's process tree on Windows through a Job Object (#3886).

Windows has no process group that can be killed as one. A Job Object is the
equivalent: every process a member starts joins the job, ``TerminateJobObject``
ends them all, and ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` ends them if lintro
itself dies, because the kernel closes lintro's handles.

The child is created suspended and resumed once it is in the job, so it cannot
start a process outside of it.
"""

from __future__ import annotations

import ctypes
import subprocess  # nosec B404 - only the Popen type is used
from typing import Any

from loguru import logger

CREATE_SUSPENDED: int = 0x4
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: int = 0x2000
_EXTENDED_LIMIT_INFORMATION: int = 9
_KILLED_EXIT_CODE: int = 1


class _BasicLimits(ctypes.Structure):
    """``JOBOBJECT_BASIC_LIMIT_INFORMATION``."""

    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _IoCounters(ctypes.Structure):
    """``IO_COUNTERS``."""

    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class ExtendedLimits(ctypes.Structure):
    """``JOBOBJECT_EXTENDED_LIMIT_INFORMATION``."""

    _fields_ = [
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _load_kernel32() -> Any:
    """Load ``kernel32`` with the signatures used here.

    Handles are pointer-sized, so relying on the default ``int`` conversion
    would cut them off on 64-bit Windows.

    Returns:
        The library.

    Raises:
        OSError: This is not Windows.
    """
    # Looked up by name: type checkers know it on Windows only.
    load = getattr(ctypes, "WinDLL", None)
    if load is None:
        raise OSError("Job Objects exist on Windows only")
    kernel32 = load("kernel32", use_last_error=True)
    handle, flag = ctypes.c_void_p, ctypes.c_int
    kernel32.CreateJobObjectW.argtypes = [handle, ctypes.c_wchar_p]
    kernel32.CreateJobObjectW.restype = handle
    kernel32.SetInformationJobObject.argtypes = [
        handle,
        ctypes.c_int,
        handle,
        ctypes.c_uint32,
    ]
    kernel32.SetInformationJobObject.restype = flag
    kernel32.AssignProcessToJobObject.argtypes = [handle, handle]
    kernel32.AssignProcessToJobObject.restype = flag
    kernel32.TerminateJobObject.argtypes = [handle, ctypes.c_uint32]
    kernel32.TerminateJobObject.restype = flag
    kernel32.CloseHandle.argtypes = [handle]
    kernel32.CloseHandle.restype = flag
    return kernel32


def _resume_process(handle: int) -> bool:
    """Resume a process that was created suspended.

    ``Popen`` closes the handle ``ResumeThread`` would need, but keeps the
    process handle, which is all ``NtResumeProcess`` takes.

    Args:
        handle: The process handle.

    Returns:
        True when Windows resumed it.
    """
    # Looked up by name: type checkers know it on Windows only.
    resume = getattr(ctypes, "WinDLL")("ntdll").NtResumeProcess  # noqa: B009
    resume.argtypes = [ctypes.c_void_p]
    resume.restype = ctypes.c_int32
    return bool(resume(handle) >= 0)


class WindowsJob:
    """A Job Object that holds one child and everything it starts."""

    def __init__(self, kernel32: Any, handle: int) -> None:
        """Wrap an open job.

        Args:
            kernel32: Library the job was created with.
            handle: The job's handle, owned by this object from now on.
        """
        self._kernel32 = kernel32
        self._handle: int | None = handle

    @classmethod
    def owning(cls, process: subprocess.Popen[bytes]) -> WindowsJob | None:
        """Put *process* in a new job that dies with lintro.

        Args:
            process: A child that was created suspended.

        Returns:
            The job, or None when Windows refused any of the steps.
        """
        try:
            kernel32 = _load_kernel32()
            handle = kernel32.CreateJobObjectW(None, None)
        except OSError as exc:
            logger.debug(f"No Job Object for pid {process.pid}: {exc}")
            return None
        if not handle:
            logger.debug(f"CreateJobObjectW failed for pid {process.pid}")
            return None
        job = cls(kernel32, handle)
        # ``Popen`` keeps the process handle, which is what a job takes.
        child = int(getattr(process, "_handle", 0))
        if job._set_limits(
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        ) and kernel32.AssignProcessToJobObject(handle, child):
            return job
        logger.debug(f"Could not put pid {process.pid} in a Job Object")
        job.close()
        return None

    def resume(self, process: subprocess.Popen[bytes]) -> bool:
        """Let the child run, now that the job owns it.

        Args:
            process: The child, created suspended.

        Returns:
            True when Windows resumed it.
        """
        return _resume_process(int(getattr(process, "_handle", 0)))

    def _set_limits(self, flags: int) -> bool:
        """Replace the job's limit flags.

        Args:
            flags: The new ``LimitFlags``.

        Returns:
            True when Windows accepted them.
        """
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = flags
        return bool(
            self._kernel32.SetInformationJobObject(
                self._handle,
                _EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(limits),
                ctypes.sizeof(limits),
            ),
        )

    def terminate(self) -> bool:
        """End every process in the job.

        Returns:
            True when Windows ended them.
        """
        return self._handle is not None and bool(
            self._kernel32.TerminateJobObject(self._handle, _KILLED_EXIT_CODE),
        )

    def release(self) -> None:
        """Close the job but let the processes still in it run on."""
        if self._handle is not None and not self._set_limits(0):
            # Closing would end them now; an open handle ends them with lintro.
            logger.warning("Background processes will end together with lintro")
            return
        self.close()

    def close(self) -> None:
        """Close the job, which ends whatever is still in it."""
        handle, self._handle = self._handle, None
        if handle is not None and not self._kernel32.CloseHandle(handle):
            logger.warning("Could not close a Job Object, processes may be left over")
