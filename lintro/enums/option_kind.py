"""Who owns a per-tool option: lintro or the tool itself (#3676).

Every option a plugin accepts is either a *run option*, which says whether and
how lintro runs the tool and lives under ``tools.<name>`` in
``.lintro-config.yaml``, or a *rule*, which says what the tool checks or
formats and lives in the tool's own native config. A rule whose tool has no
config file lintro can point at is a *rule without a native home*: it stays
under ``tools.<name>`` because nowhere else can hold it.
"""

from __future__ import annotations

from enum import auto

from lintro.enums.hyphenated_str_enum import HyphenatedStrEnum


class OptionKind(HyphenatedStrEnum):
    """Classification of one per-tool option.

    Attributes:
        RUN: How lintro runs the tool (timeouts, parallelism, scope, the rule
            source to load, failure policy, output). Lintro's to own.
        RULE: What the tool checks or formats. The tool's to own, in its
            native config.
        RULE_WITHOUT_NATIVE_HOME: A rule the tool cannot read from any config
            file, so it stays in ``.lintro-config.yaml``.
    """

    RUN = auto()
    RULE = auto()
    RULE_WITHOUT_NATIVE_HOME = auto()
