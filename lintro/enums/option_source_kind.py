"""Where an effective per-tool option value came from (#3677).

``lintro config explain`` names one of these for every option it shows, so a
user can see which of the command line, lintro's own config files or the
plugin's default decided a value.
"""

from __future__ import annotations

from enum import auto

from lintro.enums.hyphenated_str_enum import HyphenatedStrEnum


class OptionSourceKind(HyphenatedStrEnum):
    """Kind of place an effective option value was set.

    Attributes:
        CLI: ``--tool-options`` on the command line.
        LINTRO_CONFIG: A ``tools.<name>`` key in a ``.lintro-config.yaml``
            file, project or user-level.
        PYPROJECT: A ``[tool.lintro]`` or ``[tool.lintro.<name>]`` key in
            ``pyproject.toml``.
        NATIVE_CONFIG: A value lintro read from a tool's own config, such as
            ``[tool.ruff] line-length`` used as the shared line length.
        RUN: A setting of the run itself rather than of the tool, such as the
            Ruff/Black formatting decision or a global command-line flag.
        PLUGIN_DEFAULT: The plugin's declared default; nothing overrode it.
    """

    CLI = auto()
    LINTRO_CONFIG = auto()
    PYPROJECT = auto()
    NATIVE_CONFIG = auto()
    RUN = auto()
    PLUGIN_DEFAULT = auto()
