"""Where commitlint reads the commit message it lints (#3620)."""

from __future__ import annotations

from enum import StrEnum, auto

#: The ``commitlint`` tool option that selects the message source.
MESSAGE_FROM_OPTION: str = "message_from"

#: Internal tool option carrying the message bytes lintro read from its own
#: stdin. ``--tool-options`` cannot set it (see ``RESERVED_TOOL_OPTIONS``).
STDIN_MESSAGE_OPTION: str = "_stdin_message"


class CommitlintMessageSource(StrEnum):
    """Values of the ``commitlint:message_from`` tool option.

    Attributes:
        LAST: Lint the repository's latest commit (``commitlint --last``).
        STDIN: Lint one message lintro reads from its own stdin.
    """

    LAST = auto()
    STDIN = auto()


def parse_message_source(value: object) -> CommitlintMessageSource:
    """Read a ``message_from`` value, case-insensitively.

    Args:
        value: The option value as configured or parsed from the CLI.

    Returns:
        The matching message source.

    Raises:
        ValueError: If the value is not ``last`` or ``stdin``.
    """
    text = str(value).strip().lower()
    try:
        return CommitlintMessageSource(text)
    except ValueError:
        allowed = ", ".join(source.value for source in CommitlintMessageSource)
        raise ValueError(
            f"commitlint:{MESSAGE_FROM_OPTION} must be one of: {allowed} "
            f"(got {value!r})",
        ) from None
