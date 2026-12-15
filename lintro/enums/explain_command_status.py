"""Whether ``lintro config explain`` could show a check's argv (#3677)."""

from __future__ import annotations

from enum import auto

from lintro.enums.hyphenated_str_enum import HyphenatedStrEnum


class ExplainCommandStatus(HyphenatedStrEnum):
    """Whether the command lines in an explain report are the real ones.

    Attributes:
        RESOLVED: The plugin built the argv with the code its check runs.
        NOT_RUN: The check would stop before running the tool (no files,
            version too old, tool missing, or an option error).
        NOT_EXPOSED: The plugin does not expose its command line yet.
    """

    RESOLVED = auto()
    NOT_RUN = auto()
    NOT_EXPOSED = auto()
