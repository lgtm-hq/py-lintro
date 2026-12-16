"""How a tool's native config file is chosen for a run (#3677)."""

from __future__ import annotations

from enum import auto

from lintro.enums.hyphenated_str_enum import HyphenatedStrEnum


class NativeConfigStatus(HyphenatedStrEnum):
    """What lintro knows about the native config a tool will load.

    Attributes:
        SELECTED: Lintro names the file on the tool's command line, so the
            path is exactly the one the tool loads.
        GENERATED: A run writes the file from ``defaults.<tool>`` in lintro's
            config and names it on the command line; the report carries its
            content instead of a path.
        NONE: The tool loads no native config file for this run.
        TOOL_DISCOVERY: The tool finds its own config, possibly per file, and
            lintro has not resolved which file that is.
        UNRESOLVED: Lintro built no command line for this run (the tool would
            be skipped, or its plugin does not expose its argv), so nothing
            about its config is confirmed.
    """

    SELECTED = auto()
    GENERATED = auto()
    NONE = auto()
    TOOL_DISCOVERY = auto()
    UNRESOLVED = auto()
