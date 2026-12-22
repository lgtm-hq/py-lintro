"""Suppression status enum for Trivy ignore-file entries."""

from enum import StrEnum, auto


class SuppressionStatus(StrEnum):
    """Classification of a Trivy suppression.

    Attributes:
        ACTIVE: Trivy suppressed a finding this run.
        STALE: The entry matched no finding this run.
        EXPIRED: The entry's expiry date has passed, so Trivy reports the
            finding again.
        NOT_EVALUATED: A scan that read the entry's ignore file has no
            complete verdict, so whether the entry still matches is unknown.
    """

    ACTIVE = auto()
    STALE = auto()
    EXPIRED = auto()
    NOT_EVALUATED = auto()
