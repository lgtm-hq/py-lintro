"""Bind one review invocation to the pull request head its caller expects (#3663).

``lintro review --pr N --expect-head-sha SHA`` sets this once, for the whole
process. Context collection refuses a pull request whose head is not *SHA*,
and every GitHub write the reporter makes first re-reads the pull request
and is skipped when the head has moved or cannot be read. A review of a
superseded head therefore never reaches GitHub, even when the head moves
between collection and publication.

The binding is process-wide on purpose: posting can run outside the context
that collected the review, and a CLI invocation reviews one pull request.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Final

__all__ = [
    "bound",
    "expected",
    "is_valid",
]

_SHA_RE: Final = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_state: dict[str, str] = {}


def is_valid(sha: str) -> bool:
    """Return whether *sha* is a full lowercase commit id.

    Args:
        sha: Candidate value.

    Returns:
        True for a 40- or 64-character lowercase hex id.
    """
    return bool(_SHA_RE.fullmatch(sha))


def expected() -> str | None:
    """Return the bound head, or None when no head is bound.

    Returns:
        The expected head SHA.
    """
    return _state.get("sha")


@contextmanager
def bound(sha: str | None) -> Iterator[None]:
    """Bind *sha* for the duration of one review.

    Args:
        sha: Expected head, or None to leave the review unbound.

    Yields:
        None: While the binding is active.
    """
    previous = _state.get("sha")
    if sha is not None:
        _state["sha"] = sha
    try:
        yield
    finally:
        if previous is None:
            _state.pop("sha", None)
        else:
            _state["sha"] = previous
