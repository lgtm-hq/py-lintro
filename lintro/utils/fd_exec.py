"""Start a program inside a directory held open by descriptor (#423, Trivy).

lintro runs its tools from a thread pool, and Python code between ``fork``
and ``exec`` in a threaded process can deadlock on a lock another thread
held at the fork. So the change of directory is not done there. A separate,
single-threaded launcher process is started instead. It receives the
directory's descriptor through ``pass_fds``, calls ``fchdir`` on it, closes
it and replaces itself with the program (``execvp``). The program therefore
keeps the launcher's process id: a timeout or kill aimed at the launched
process reaches the program itself, and its exit status and output are the
program's own.

Under a Python interpreter the launcher is ``python -I -c`` with
:data:`_SCRIPT`, which imports nothing from lintro. A compiled lintro binary
has no interpreter to hand ``-c`` to, so it runs itself with
:data:`LAUNCH_ARG` as its first argument; ``lintro/__main__.py`` sends that
to :func:`main` before the CLI is imported. Both take the same arguments:
the descriptor, ``--``, then the program and its arguments.

The descriptor reaches the launcher through :func:`passing_fds`, which the
subprocess executor reads, so no shared signature changes for it.
"""

from __future__ import annotations

import contextlib
import os
import sys
from collections.abc import Iterator, Sequence
from contextvars import ContextVar
from typing import NoReturn

#: First argument that makes a compiled lintro binary act as the launcher.
LAUNCH_ARG: str = "--lintro-internal-fd-exec"

#: Exit status when the program cannot be started, as a shell uses.
_CANNOT_RUN: int = 127

#: The launcher for an interpreter. It must stay equivalent to :func:`main`.
_SCRIPT: str = """\
import os, sys
fd = int(sys.argv[1])
os.fchdir(fd)
os.close(fd)
try:
    os.execvp(sys.argv[3], sys.argv[3:])
except OSError as exc:
    sys.stderr.write("lintro: cannot run %s: %s\\n" % (sys.argv[3], exc.strerror))
    os._exit(127)
"""


#: Descriptors the spawns made in this context hand their child. Empty, the
#: default, leaves every spawn exactly as before.
_PASS_FDS: ContextVar[tuple[int, ...]] = ContextVar("lintro_pass_fds", default=())


@contextlib.contextmanager
def passing_fds(fds: Sequence[int]) -> Iterator[None]:
    """Hand open descriptors to the children spawned inside the block.

    As ``subprocess``'s ``pass_fds``: Trivy's launcher receives the directory
    it starts in. The setting belongs to the calling thread's context only,
    so tools running in other threads are not affected.

    Args:
        fds: Open descriptors the children inherit.

    Yields:
        None: The block runs with the descriptors handed on.
    """
    token = _PASS_FDS.set(tuple(fds))
    try:
        yield
    finally:
        _PASS_FDS.reset(token)


def handed_fds() -> tuple[int, ...]:
    """Return the descriptors spawns in this context hand their child.

    Returns:
        The descriptors set by the innermost :func:`passing_fds`, or none.
    """
    return _PASS_FDS.get()


def launcher_command(fd: int, cmd: Sequence[str], *, compiled: bool) -> list[str]:
    """Return the command that runs ``cmd`` inside the directory ``fd`` holds.

    Run it inside :func:`passing_fds` with ``fd``.

    Args:
        fd: Descriptor of an open directory.
        cmd: The program and its arguments.
        compiled: Whether this is a compiled lintro binary, whose
            ``sys.executable`` takes no ``-c``.

    Returns:
        The launcher command.
    """
    if compiled:
        prefix = [sys.executable, LAUNCH_ARG]
    else:
        prefix = [sys.executable, "-I", "-c", _SCRIPT]
    return [*prefix, str(fd), "--", *cmd]


def main(argv: Sequence[str]) -> NoReturn:
    """Change into the held directory and become the program.

    Args:
        argv: ``[LAUNCH_ARG, fd, "--", program, *args]``, laid out as
            ``sys.argv`` is for :data:`_SCRIPT`.
    """
    fd = int(argv[1])
    os.fchdir(fd)
    os.close(fd)
    try:
        os.execvp(argv[3], list(argv[3:]))  # nosec B606 - argv list, no shell
    except OSError as exc:
        sys.stderr.write(f"lintro: cannot run {argv[3]}: {exc.strerror}\n")
        os._exit(_CANNOT_RUN)
