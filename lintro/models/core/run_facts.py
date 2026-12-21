"""Facts about one tool run that the timing observations report.

They are recorded where they are known (execution preparation, the plugin,
the executor) and only read by reporting. Nothing here changes a deadline:
``timeout_budget_seconds`` is the timeout the run was configured with.
"""

from __future__ import annotations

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


def cache_state_for_dir(path: str | Path | None) -> CacheState:
    """Read a cache state off a directory lintro knows the tool will use.

    Call it before the tool runs: the tool fills the directory.

    Args:
        path: The cache directory, or ``None`` when its location is not known.

    Returns:
        ``COLD`` for a missing or empty directory, ``WARM`` for one with
        entries, and ``UNKNOWN`` without a path or when it cannot be read.
    """
    if path is None:
        return CacheState.UNKNOWN
    directory = Path(path)
    try:
        if not directory.exists():
            return CacheState.COLD
        if not directory.is_dir():
            return CacheState.UNKNOWN
        return CacheState.WARM if any(directory.iterdir()) else CacheState.COLD
    except OSError:
        return CacheState.UNKNOWN
