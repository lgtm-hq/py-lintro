"""Stable reasons for a verification pass with no usable answer."""

from enum import StrEnum, auto


class VerificationFailure(StrEnum):
    """One reason per failed pass, without provider text or response content."""

    TIMEOUT = auto()
    BUDGET_EXHAUSTED = auto()
    INVALID_RESPONSE = auto()
    NO_USABLE_VERDICTS = auto()
    INTERRUPTED = auto()
    TURN_LIMIT = auto()
    CALL_FAILED = auto()
