"""Write a PR head's blobs to disk without running any git helper (#3759).

``git checkout-index`` applies the head's ``.gitattributes``: a ``filter=``
attribute runs whatever smudge or process driver the user's git config names
for it (git-lfs, for one), in the head's worktree. Driver commands come from
the user's config, not the pull request, but a driver that runs a tool
relative to the worktree runs pull-request code. So the masked head is
written here instead, from raw objects: ``git cat-file --batch`` streams each
blob exactly as stored (no filters, no end-of-line or ``ident`` conversion),
and Python writes it.

The tree starts empty (``--no-checkout``) and every regular file is written
before any symlink exists, so no write can be redirected through a link. Each
file is created exclusively and without following a final symlink; a path
that collides with one already written (two names one case-insensitive
filesystem folds together) is reported, not overwritten.
"""

from __future__ import annotations

import contextlib
import os
import subprocess  # nosec B404 - argv is [resolved git binary, fixed subcommand]
import threading
from collections.abc import Iterator, Sequence
from typing import IO

from lintro.ai.review.context.git_ops import _resolve_executable
from lintro.ai.review.enums.review_context_error_code import ReviewContextErrorCode

__all__ = [
    "SAFE_GIT_CONFIG",
    "IndexEntry",
    "iter_blobs",
    "write_file",
]

#: Config for every git call that touches the head's tree: no repository
#: hook, no filesystem monitor command.
SAFE_GIT_CONFIG: tuple[str, ...] = (
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
)

#: ``(mode, oid, path)`` of one stage-0 index entry.
IndexEntry = tuple[str, str, str]

_EXECUTABLE_MODE = "100755"
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_BINARY = getattr(os, "O_BINARY", 0)


def _feed(stdin: IO[bytes], oids: Sequence[str]) -> None:
    """Write the object ids to ``cat-file``'s input, then close it.

    Runs on its own thread so a large output cannot deadlock the input.

    Args:
        stdin: The process's standard input.
        oids: Object ids, one per line.
    """
    with contextlib.suppress(OSError):
        for oid in oids:
            stdin.write(f"{oid}\n".encode("ascii"))
    with contextlib.suppress(OSError):
        stdin.close()


def _read_exact(stream: IO[bytes], size: int) -> bytes:
    """Read exactly *size* bytes.

    Args:
        stream: The process's standard output.
        size: Bytes to read.

    Returns:
        The bytes.

    Raises:
        OSError: When the stream ends early.
    """
    data = stream.read(size)
    if len(data) != size:
        raise OSError("git cat-file ended early")
    return data


def iter_blobs(worktree: str, oids: Sequence[str]) -> Iterator[bytes]:
    """Yield each blob's raw content, in the order of *oids*.

    Args:
        worktree: The worktree whose object store to read.
        oids: Blob object ids.

    Yields:
        bytes: The stored content of each blob.

    Raises:
        OSError: When git cannot be run, an object is missing, or the
            stream is malformed.
    """
    if not oids:
        return
    git = _resolve_executable(
        command="git",
        code=ReviewContextErrorCode.GIT_UNAVAILABLE,
        message="git is not installed or not on PATH — required for lintro review.",
    )
    process = subprocess.Popen(  # nosec B603 - fixed argv, shell=False
        [git, "-C", worktree, *SAFE_GIT_CONFIG, "cat-file", "--batch"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    if process.stdin is None or process.stdout is None:
        raise OSError("git cat-file pipes unavailable")
    feeder = threading.Thread(target=_feed, args=(process.stdin, oids), daemon=True)
    feeder.start()
    try:
        for oid in oids:
            header = process.stdout.readline().decode("ascii", "replace").split()
            if len(header) != 3 or header[0] != oid or header[1] != "blob":
                raise OSError(f"git cat-file: unexpected header for {oid}")
            yield _read_exact(process.stdout, int(header[2]))
            _read_exact(process.stdout, 1)
    finally:
        process.stdout.close()
        process.kill()
        process.wait()
        feeder.join(timeout=5)


def write_file(root: str, path: str, *, mode: str, content: bytes) -> bool:
    """Create one regular file of the head under *root*.

    Args:
        root: The worktree's resolved absolute path.
        path: The repository-relative path (``/`` separators).
        mode: The index mode, ``100644`` or ``100755``.
        content: The raw blob.

    Returns:
        True when written; False when the path collides with something
        already on disk (a case-folded twin), which is left untouched.
    """
    target = os.path.join(root, *path.split("/"))
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _BINARY
        perms = 0o777 if mode == _EXECUTABLE_MODE else 0o666
        fd = os.open(target, flags, perms)
    except (FileExistsError, NotADirectoryError, IsADirectoryError):
        return False
    with os.fdopen(fd, "wb") as handle:
        handle.write(content)
    return True
