"""Per-tool status values in JSON reports and ``list-tools`` output."""

from __future__ import annotations

from enum import StrEnum, auto


class ToolResultStatus(StrEnum):
    """Status of one tool in a serialized run or ``list-tools`` listing.

    Attributes:
        OK: The tool ran and succeeded (or is runtime-available with a version).
        FAILED: The tool ran and failed, timed out, or reported issues.
        SKIPPED: The tool was skipped (version gate, disabled, filtered out).
        UNAVAILABLE: The tool binary could not be probed or is missing.
        UNKNOWN: Capability could not be determined (no snapshot or no version).
        NOT_RUN: The tool checked no file: its file discovery matched
            nothing, or it declined. Not a pass and not a skip (#3579).
        PARTIAL: The tool ran and found nothing, but said itself that it could
            not check everything (#3989). It does not fail the run.
    """

    OK = auto()
    FAILED = auto()
    SKIPPED = auto()
    UNAVAILABLE = auto()
    UNKNOWN = auto()
    # Appended last so every earlier value keeps its position.
    NOT_RUN = auto()
    PARTIAL = auto()
