"""Who owns a failure notice, and which attempt is newer (#3663).

A failure notice opens with the marker and an ``attempt_id`` line. Ownership
is the pair of the two: only notices written by the posting account are ever
edited or deleted, and among those, attempts are ordered by
``(GITHUB_RUN_ID, GITHUB_RUN_ATTEMPT)``, never by comment ID. Comment IDs
order writes, so a delayed older attempt would otherwise delete the newer
attempt's notice, and an older successful round would clear it.

The same rules are implemented, standard library only, in
``actions/review/notice.py`` for the review action's fallback step and
finalizer.
"""

from __future__ import annotations

import os
import re
from typing import Final

from loguru import logger

from lintro.ai.integrations.github_pr import GitHubPRReporter
from lintro.ai.review.github_constants import FAILURE_NOTICE_MARKER

__all__ = [
    "attempt_key",
    "clear_owned_notices",
    "is_newer",
    "notice_attempt",
    "notice_author",
    "owned_notices",
    "retire_notices",
]

_ATTEMPT_RE: Final = re.compile(r"([0-9]{1,20}):([0-9]{1,6})")
_ATTEMPT_LINE_RE: Final = re.compile(r"<!-- attempt_id: ([^ ]{1,64}) -->")


def attempt_key(attempt_id: str | None) -> tuple[int, int] | None:
    """Return the ordering key of an Actions attempt ID.

    Args:
        attempt_id: ``RUN_ID:RUN_ATTEMPT``, a UUID, or None.

    Returns:
        ``(run_id, run_attempt)``, or None when the ID cannot be ordered.
    """
    match = _ATTEMPT_RE.fullmatch(attempt_id or "")
    return (int(match.group(1)), int(match.group(2))) if match else None


def notice_attempt(body: str) -> tuple[int, int] | None:
    """Return the ordering key of a notice body's attempt line.

    Args:
        body: Comment body starting with the marker.

    Returns:
        The key, or None for a legacy or non-Actions notice.
    """
    lines = body.splitlines()
    match = _ATTEMPT_LINE_RE.fullmatch(lines[1]) if len(lines) > 1 else None
    return attempt_key(match.group(1)) if match else None


def is_newer(body: str, current: tuple[int, int] | None) -> bool:
    """Return whether a notice belongs to an attempt newer than *current*.

    Args:
        body: Notice body.
        current: This attempt's key, or None when it cannot be ordered.

    Returns:
        True only when both keys are known and the notice's is greater.
    """
    key = notice_attempt(body)
    return current is not None and key is not None and key > current


def notice_author(*, reporter: GitHubPRReporter) -> tuple[str | None, str]:
    """Resolve the REST login of the posting token.

    Args:
        reporter: GitHub client for the posting token.

    Returns:
        Login and lookup method (``viewer``, ``environment`` or ``marker``).
    """
    query = getattr(reporter, "graphql_request", None)
    data = (
        query(query="query { viewer { __typename login } }", variables={})
        if callable(query)
        else None
    )
    viewer = data.get("viewer") if isinstance(data, dict) else None
    if isinstance(viewer, dict):
        login = viewer.get("login")
        if isinstance(login, str) and login:
            if viewer.get("__typename") == "Bot" and not login.endswith("[bot]"):
                login += "[bot]"
            return login, "viewer"
    if configured := os.getenv("LINTRO_NOTICE_AUTHOR"):
        return configured, "environment"
    return None, "marker"


def owned_notices(
    *,
    reporter: GitHubPRReporter,
    author: str,
    strict: bool = True,
) -> list[tuple[int, str]] | None:
    """List one account's anchored notices, oldest comment first.

    Args:
        reporter: GitHub client.
        author: REST login whose notices are wanted.
        strict: Treat a malformed entry as a failed listing. Cleanup passes
            False: it only deletes what it sees, while publishing must not
            miss a newer attempt's notice.

    Returns:
        ``(comment_id, body)`` pairs, or None when the listing failed.
    """
    notices: list[tuple[int, str]] = []
    comments = reporter.lookup_issue_comments(
        markers=(FAILURE_NOTICE_MARKER,),
        anchored=(FAILURE_NOTICE_MARKER,),
        author=author,
        strict=strict,
        all_matches=notices,
    )
    return sorted(notices) if comments is not None else None


def retire_notices(
    *,
    reporter: GitHubPRReporter,
    notices: list[tuple[int, str]],
    current: tuple[int, int] | None,
    keep: int | None = None,
) -> bool:
    """Delete owned notices that this attempt supersedes.

    A notice goes when its attempt is older than *current* or cannot be
    ordered, or when it is this attempt's own notice written before *keep*.
    A newer attempt's notice, and a same-attempt notice written after
    *keep* (a concurrent writer's, which retires this one), always stay.

    Args:
        reporter: GitHub client.
        notices: The posting account's notices.
        current: This attempt's key; None retires every orderless notice.
        keep: This attempt's live notice, which stays.

    Returns:
        Whether every deletion succeeded.
    """
    settled = True
    for comment_id, body in notices:
        if comment_id == keep or is_newer(body, current):
            continue
        same = current is not None and notice_attempt(body) == current
        if same and keep is not None and comment_id > keep:
            continue
        try:
            deleted = reporter.delete_issue_comment(comment_id=comment_id)
        except Exception as exc:
            logger.warning("Could not delete failure notice {}: {}", comment_id, exc)
            deleted = False
        if not deleted:
            logger.warning("Could not delete failure notice {}", comment_id)
            settled = False
    return settled


def clear_owned_notices(
    *,
    reporter: GitHubPRReporter,
    author: str | None,
    attempt_id: str | None,
) -> bool:
    """Clear this account's notices up to this attempt after a delivered round.

    Args:
        reporter: GitHub client.
        author: REST login of the posting token; without one nothing is
            deleted, since another account's marked comment is not ours.
        attempt_id: The delivered attempt; newer attempts' notices stay.

    Returns:
        Whether the pull request carries no notice this attempt owns.
    """
    if not isinstance(author, str) or not author:
        logger.warning("Posting account unknown; leaving failure notices in place")
        return False
    notices = owned_notices(reporter=reporter, author=author, strict=False)
    if notices is None:
        return False
    return retire_notices(
        reporter=reporter,
        notices=notices,
        current=attempt_key(attempt_id),
    )
