"""A reviewed file whose diff had secret values scrubbed before the prompt."""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["ScrubbedFile"]


@dataclass(frozen=True, slots=True)
class ScrubbedFile:
    """One file whose diff the secret scrubber rewrote (#3485).

    Attributes:
        path: Repository-relative path of the file.
        redactions: How many values or tokens were replaced by ``[REDACTED]``
            in the diff text the review sent for it.
    """

    path: str
    redactions: int
