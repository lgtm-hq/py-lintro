"""Facts about one tool run that the timing observations report.

They are recorded where they are known (execution preparation, the plugin,
the executor) and only read by reporting. Nothing here changes a deadline:
``timeout_budget_seconds`` is the timeout the run was configured with.
"""

from __future__ import annotations

import errno
import os
from dataclasses import dataclass
from pathlib import Path

from lintro.enums.cache_state import CacheState


@dataclass(frozen=True)
class RunFacts:
    """What lintro knew about a tool run besides its result.

    Attributes:
        timeout_budget_seconds: Configured timeout of one tool command, or
            ``None`` when it could not be read.
        tool_version: Version the version gate read, or ``None``.
        file_count: Number of files discovery handed the tool, or ``None``
            for a tool that selects its own targets.
        cache_state: State of the tool's own cache when the run started.
    """

    timeout_budget_seconds: float | None = None
    tool_version: str | None = None
    file_count: int | None = None
    cache_state: CacheState = CacheState.UNKNOWN


# One open of the directory itself: never through a symlink in the last path
# component, never blocking on a FIFO. A flag the platform lacks is left out.
_CACHE_DIR_OPEN_FLAGS: int = (
    os.O_RDONLY
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
)


def cache_state_for_dir(path: str | Path | None) -> CacheState:
    """Read a cache state off a directory lintro knows the tool will use.

    Call it before the tool runs: the tool fills the directory.

    The directory is opened once and that handle is read, so the answer is
    about one directory even if the path is replaced meanwhile. Only a path
    that is certainly absent is ``COLD``; one that cannot be opened or is a
    symlink is ``UNKNOWN`` rather than guessed. A platform that cannot open
    a directory this way reports ``UNKNOWN``.

    Args:
        path: The cache directory, or ``None`` when its location is not known.

    Returns:
        ``COLD`` for a missing or empty directory, ``WARM`` for one with
        entries, and ``UNKNOWN`` without a path, for a symlink, for a
        non-directory, or when it cannot be opened or read.
    """
    if path is None:
        return CacheState.UNKNOWN
    try:
        fd = os.open(path, _CACHE_DIR_OPEN_FLAGS)
    except OSError as exc:
        # ENOENT alone means absent. A dangling symlink is ELOOP under
        # O_NOFOLLOW; a denied lookup is EACCES. Neither is known to be cold.
        if exc.errno == errno.ENOENT:
            return CacheState.COLD
        return CacheState.UNKNOWN
    except ValueError:
        # An embedded null byte names no directory lintro could look at.
        return CacheState.UNKNOWN
    try:
        with os.scandir(fd) as entries:
            has_entry = next(entries, None) is not None
        return CacheState.WARM if has_entry else CacheState.COLD
    except (OSError, TypeError):
        # TypeError: this platform cannot list a directory by descriptor.
        return CacheState.UNKNOWN
    finally:
        os.close(fd)
