"""Whether a tool started a run with its own cache populated."""

from __future__ import annotations

from enum import StrEnum, auto


class CacheState(StrEnum):
    """State of a tool's own cache when its run started.

    Attributes:
        COLD: The cache location is known and held nothing.
        WARM: The cache location is known and held entries.
        UNKNOWN: Lintro did not measure it. This is the default: a state is
            never assumed.
    """

    COLD = auto()
    WARM = auto()
    UNKNOWN = auto()
