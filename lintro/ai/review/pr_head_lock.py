"""The lock a PR head worktree's run holds for its whole life (#2733).

Split out of :mod:`lintro.ai.review.pr_head` (#3759). Each head worktree has a
``<path>.lock`` file beside it; the run that created the tree holds an
exclusive lock on it, and another run's startup sweep removes a tree only after
winning that lock.
"""

from __future__ import annotations

import contextlib
import os
import stat
import sys
from pathlib import Path
from typing import IO

from loguru import logger

__all__ = ["open_lock", "release_lock", "try_lock"]


def open_lock(worktree_path: Path) -> IO[str] | None:
    """Open the lock file beside a worktree, kept open for as long as it is held.

    The lock name is predictable (PR, head, pid), so a checkout could plant
    a symlink there and have the run write through it: the open never
    follows a symlink, and anything but a regular file is refused.

    Args:
        worktree_path: The worktree the lock guards.

    Returns:
        The open lock file (:func:`release_lock` closes it), or ``None`` when
        the path is a symlink or not a regular file.
    """
    lock_path = f"{worktree_path}.lock"
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(lock_path, flags, 0o600)
    except OSError as exc:
        logger.warning("Cannot open {} as a lock file: {}", lock_path, exc)
        return None
    if not stat.S_ISREG(os.fstat(fd).st_mode) or Path(lock_path).is_symlink():
        os.close(fd)
        logger.warning("{} is not a regular file; refusing it as a lock.", lock_path)
        return None
    return os.fdopen(fd, "r+", encoding="utf-8")


def try_lock(fh: IO[str]) -> bool:
    """Take an exclusive, non-blocking lock on ``fh``.

    Args:
        fh: An open lock file.

    Returns:
        True when the lock was taken; False when another process holds it.
    """
    try:
        if sys.platform == "win32":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def release_lock(fh: IO[str] | None) -> None:
    """Release and close a lock file, tolerating one already closed.

    Args:
        fh: The lock file, or ``None``.
    """
    if fh is None or fh.closed:
        return
    with contextlib.suppress(OSError):
        if sys.platform == "win32":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    with contextlib.suppress(OSError):
        fh.close()
