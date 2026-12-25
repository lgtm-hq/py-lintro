"""Semgrep enums for severity levels and metrics settings."""

from __future__ import annotations

from enum import StrEnum, auto


class SemgrepSeverity(StrEnum):
    """Supported severity levels for Semgrep filtering."""

    INFO = auto()
    WARNING = auto()
    ERROR = auto()


def normalize_semgrep_severity(value: str | SemgrepSeverity) -> SemgrepSeverity:
    """Normalize user input to a SemgrepSeverity.

    Args:
        value: Existing enum member or string name of the severity.

    Returns:
        SemgrepSeverity: Canonical enum value.

    Raises:
        ValueError: If the value is not a valid severity level.
    """
    if isinstance(value, SemgrepSeverity):
        return value
    try:
        return SemgrepSeverity[value.upper()]
    except (KeyError, AttributeError) as e:
        valid = ", ".join(s.name for s in SemgrepSeverity)
        raise ValueError(
            f"Invalid Semgrep severity '{value}'. Valid values: {valid}",
        ) from e


class SemgrepMetrics(StrEnum):
    """Values Semgrep's ``--metrics`` flag accepts (lowercase only)."""

    AUTO = auto()
    ON = auto()
    OFF = auto()


class SemgrepIncompleteMode(StrEnum):
    """What a scan Semgrep could not fully complete does to the result (#3613).

    ``FAIL`` fails the result as incomplete. ``WARN`` leaves pass or fail to
    the findings and reports the coverage loss as a note.
    """

    FAIL = auto()
    WARN = auto()
