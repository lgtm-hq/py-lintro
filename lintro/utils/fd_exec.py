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
:data:`_SCRIPT`, which imports nothing from lintro.

A compiled (Nuitka onefile) binary has no interpreter: its
``sys.executable`` names a ``python`` that does not exist. What it can run
again is the extracted payload binary, which Nuitka reports as
``__compiled__.process_exe`` and ``lintro/__main__.py`` records through
:func:`record_compiled_entry`. The payload is started, not the onefile
bootstrapper, because the bootstrapper stays as a second process and the
process id the runner holds would then not be Trivy's. The payload gets
:data:`LAUNCH_ARG`, the descriptor and the command encoded as one
hexadecimal JSON argument (:func:`encode_command`); ``lintro/__main__.py``
sends that to :func:`main` before the CLI is imported. The encoding keeps
the command's own arguments out of the payload's argument vector, where
Nuitka's self-execution guard refuses a bare ``-c``. :func:`main` validates
the shape strictly and runs nothing otherwise; the mode has no CLI option
and no help text.

When no runnable launcher exists, :func:`launcher_command` raises
:class:`LauncherUnavailableError` rather than hand the runner a command that
cannot start.

The descriptor reaches the launcher through :func:`passing_fds`, which the
subprocess executor reads, so no shared signature changes for it.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import sys
from collections.abc import Iterator, Sequence
from contextvars import ContextVar
from typing import NoReturn

#: First argument that makes a compiled lintro binary act as the launcher.
LAUNCH_ARG: str = "--lintro-internal-fd-exec-v1"

#: Exit status when the program cannot be started, as a shell uses.
_CANNOT_RUN: int = 127

#: Exit status when the launcher's own arguments are malformed.
_USAGE: int = 2

#: Characters an encoded command may contain.
_HEX_DIGITS: frozenset[str] = frozenset("0123456789abcdef")

#: What the user of a build that cannot start Trivy is told.
UNSUPPORTED_MESSAGE: str = (
    "Trivy cannot be started from this lintro build: it has no program that "
    "can launch Trivy inside the held directory. Install lintro as a Python "
    "package or use the lintro Docker image to run Trivy."
)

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

#: The compiled payload binary that can act as the launcher, if any.
_compiled_self: str | None = None


class LauncherUnavailableError(RuntimeError):
    """No program that can act as the launcher exists in this build."""


def record_compiled_entry(compiled: object) -> None:
    """Record the compiled payload binary from Nuitka's ``__compiled__``.

    ``lintro/__main__.py`` calls this with its ``__compiled__`` global, or
    None under an interpreter. Only the entry module is compiled for sure;
    the rest of lintro ships as bytecode and has no ``__compiled__``.

    Args:
        compiled: Nuitka's ``__compiled__`` value, or None.
    """
    global _compiled_self
    exe = getattr(compiled, "process_exe", None)
    _compiled_self = exe if isinstance(exe, str) and exe else None


def running_compiled() -> bool:
    """Return whether the entry point recorded a compiled payload binary.

    Returns:
        True when lintro was started as a compiled binary.
    """
    return _compiled_self is not None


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


def _runnable(path: str | None) -> bool:
    """Return whether ``path`` names an executable regular file.

    Args:
        path: Candidate program path.

    Returns:
        True when it can be executed.
    """
    return bool(path) and os.path.isfile(str(path)) and os.access(str(path), os.X_OK)


def encode_command(cmd: Sequence[str]) -> str:
    """Encode a command as the compiled launcher's single argument.

    Args:
        cmd: The program and its arguments.

    Returns:
        Hexadecimal UTF-8 JSON of the list.
    """
    return json.dumps(list(cmd)).encode("utf-8").hex()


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

    Raises:
        LauncherUnavailableError: No runnable launcher exists in this build.
    """
    if compiled:
        if _compiled_self is None or not _runnable(_compiled_self):
            raise LauncherUnavailableError(UNSUPPORTED_MESSAGE)
        return [_compiled_self, LAUNCH_ARG, str(fd), encode_command(cmd)]
    if not _runnable(sys.executable):
        raise LauncherUnavailableError(UNSUPPORTED_MESSAGE)
    return [sys.executable, "-I", "-c", _SCRIPT, str(fd), "--", *cmd]


def _decode(encoded: str) -> list[str] | None:
    """Decode a command made by :func:`encode_command`.

    Args:
        encoded: The encoded argument.

    Returns:
        The command, or None when it is not a non-empty list of strings.
    """
    if not encoded or len(encoded) % 2 or not set(encoded) <= _HEX_DIGITS:
        return None
    try:
        cmd = json.loads(bytes.fromhex(encoded).decode("utf-8"))
    except ValueError:
        return None
    if not isinstance(cmd, list) or not cmd:
        return None
    if not all(isinstance(arg, str) and "\0" not in arg for arg in cmd):
        return None
    return cmd if cmd[0] else None


def _parse(argv: Sequence[str]) -> tuple[int, list[str]] | None:
    """Validate the compiled launcher's arguments.

    Args:
        argv: ``[LAUNCH_ARG, fd, encoded command]``.

    Returns:
        The directory descriptor and the command, or None for any other
        shape, including a descriptor that is not an open directory.
    """
    if len(argv) != 3 or argv[0] != LAUNCH_ARG:
        return None
    fd_text = argv[1]
    if not (fd_text.isascii() and fd_text.isdigit() and len(fd_text) <= 6):
        return None
    cmd = _decode(argv[2])
    if cmd is None:
        return None
    fd = int(fd_text)
    try:
        if not stat.S_ISDIR(os.fstat(fd).st_mode):
            return None
    except OSError:
        return None
    return fd, cmd


def main(argv: Sequence[str]) -> NoReturn:
    """Change into the held directory and become the program.

    Args:
        argv: ``[LAUNCH_ARG, fd, encoded command]`` (see
            :func:`encode_command`). Any other shape exits with status 2
            and runs nothing.
    """
    parsed = _parse(argv)
    if parsed is None:
        sys.stderr.write("lintro: malformed internal launcher arguments\n")
        os._exit(_USAGE)
    fd, cmd = parsed
    os.fchdir(fd)
    os.close(fd)
    try:
        os.execvp(cmd[0], cmd)  # nosec B606 - argv list, no shell
    except OSError as exc:
        sys.stderr.write(f"lintro: cannot run {cmd[0]}: {exc.strerror}\n")
        os._exit(_CANNOT_RUN)
