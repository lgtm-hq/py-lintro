"""Who owns a failure notice, and which attempt is newer (#3663).

A failure notice opens with the marker and an ``attempt_id`` line. Ownership
is the pair of the two: only notices written by the posting account are ever
edited or deleted, and among those, attempts are ordered by
``(GITHUB_RUN_ID, GITHUB_RUN_ATTEMPT)``, never by comment ID. Comment IDs
order writes, so a delayed older attempt would otherwise delete the newer
attempt's notice, and an older successful round would clear it.

- The current attempt comes from the result file's record when there is
  one, and otherwise from ``GITHUB_RUN_ID`` and ``GITHUB_RUN_ATTEMPT``, so
  ordering never depends on ``--result-file``.
- When the current attempt cannot be ordered (a local run), notices that
  can be ordered are kept; only orderless ones are retired.
- Deletion needs a verified login: the GraphQL viewer, or the REST author
  of a write this invocation just made. ``LINTRO_NOTICE_AUTHOR`` alone is a
  hint for finding an edit candidate, never authority to delete.
- A delivered board or skip banner carries a hidden delivery stamp naming
  its attempt, so a late finalizer can tell that a newer attempt delivered
  even when no failure notice is left to compare with.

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
from lintro.ai.review.attempt import current_attempt
from lintro.ai.review.github_constants import FAILURE_NOTICE_MARKER, STICKY_MARKER

__all__ = [
    "DELIVERY_STAMP_PREFIX",
    "attempt_key",
    "clear_owned_notices",
    "current_attempt_id",
    "delivered_key",
    "is_newer",
    "notice_attempt",
    "newer_delivery",
    "notice_author",
    "owned_notices",
    "retire_notices",
    "stamp_delivery",
    "verified_author",
]

#: Hidden line a delivered sticky ends with, naming the delivering attempt.
DELIVERY_STAMP_PREFIX: Final[str] = "<!-- lintro-ai-review-delivered: "
_ATTEMPT_RE: Final = re.compile(r"([0-9]{1,20}):([0-9]{1,6})")
_ATTEMPT_LINE_RE: Final = re.compile(r"<!-- attempt_id: ([^ ]{1,64}) -->")
_STAMP_RE: Final = re.compile(
    r"<!-- lintro-ai-review-delivered: ([0-9]{1,20}:[0-9]{1,6}) -->\s*\Z",
)


def attempt_key(attempt_id: str | None) -> tuple[int, int] | None:
    """Return the ordering key of an Actions attempt ID.

    Args:
        attempt_id: ``RUN_ID:RUN_ATTEMPT``, a UUID, or None.

    Returns:
        ``(run_id, run_attempt)``, or None when the ID cannot be ordered.
    """
    match = _ATTEMPT_RE.fullmatch(attempt_id or "")
    return (int(match.group(1)), int(match.group(2))) if match else None


def current_attempt_id() -> str | None:
    """Return this invocation's attempt ID, with or without a result file.

    Returns:
        The result record's ID, else ``GITHUB_RUN_ID:GITHUB_RUN_ATTEMPT``,
        else None outside Actions.
    """
    attempt = current_attempt.get()
    if attempt is not None:
        return attempt.attempt_id
    run = os.getenv("GITHUB_RUN_ID", "")
    number = os.getenv("GITHUB_RUN_ATTEMPT", "")
    return f"{run}:{number}" if run.isdecimal() and number.isdecimal() else None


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


def stamp_delivery(body: str) -> str:
    """End a delivered sticky with this attempt's hidden delivery stamp.

    Only a result-file run is stamped: that is the record the review action
    reads, and it keeps the stamp out of every other rendering.

    Args:
        body: Board or skip-banner body.

    Returns:
        The body, stamped when this invocation records an Actions attempt.
    """
    attempt = current_attempt.get()
    key = attempt_key(attempt.attempt_id) if attempt is not None else None
    if key is None:
        return body
    return f"{body}\n\n{DELIVERY_STAMP_PREFIX}{key[0]}:{key[1]} -->"


def delivered_key(body: str) -> tuple[int, int] | None:
    """Return the attempt a sticky's trailing delivery stamp names.

    Args:
        body: Sticky body.

    Returns:
        The key, or None when the sticky carries no stamp.
    """
    match = _STAMP_RE.search(body)
    return attempt_key(match.group(1)) if match else None


def newer_delivery(
    *,
    reporter: GitHubPRReporter,
    author: str | None,
    current: tuple[int, int] | None,
) -> bool:
    """Return whether this account's sticky was delivered by a newer attempt.

    Args:
        reporter: GitHub client.
        author: Login of the posting account; without one nothing is known.
        current: This attempt's key.

    Returns:
        True when the newest stamp on any of the account's boards names a
        later attempt than *current*.
    """
    if not author or current is None:
        return False
    boards: list[tuple[int, str]] = []
    reporter.lookup_issue_comments(
        markers=(STICKY_MARKER,),
        anchored=(STICKY_MARKER,),
        author=author,
        strict=False,
        all_matches=boards,
    )
    stamps = [key for _, body in boards if (key := delivered_key(body)) is not None]
    return bool(stamps) and max(stamps) > current


def notice_author(*, reporter: GitHubPRReporter) -> tuple[str | None, str]:
    """Resolve the REST login of the posting token for lookups.

    Args:
        reporter: GitHub client for the posting token.

    Returns:
        Login and lookup method (``viewer``, ``environment`` or ``marker``).
        Only ``viewer`` is verified.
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


def verified_author(*, reporter: GitHubPRReporter, written: object) -> str | None:
    """Return a login that may authorize deleting notices.

    Args:
        reporter: GitHub client for the posting token.
        written: REST author of a write this invocation just made, if any.

    Returns:
        The GraphQL viewer, else the author of our own write, else None. A
        configured ``LINTRO_NOTICE_AUTHOR`` never qualifies on its own.
    """
    login, method = notice_author(reporter=reporter)
    if method == "viewer":
        return login
    return written if isinstance(written, str) and written else None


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


def _retires(
    body: str,
    comment_id: int,
    current: tuple[int, int] | None,
    keep: int | None,
) -> bool:
    key = notice_attempt(body)
    if comment_id == keep:
        return False
    if current is None:
        # Without our own position, only orderless notices are ours to drop.
        return key is None
    if key is None or key < current:
        return True
    # Same attempt: only duplicates written before the live one.
    return key == current and (keep is None or comment_id < keep)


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
    When *current* is unknown, every notice that can be ordered stays.

    Args:
        reporter: GitHub client.
        notices: The posting account's notices.
        current: This attempt's key, or None when it cannot be ordered.
        keep: This attempt's live notice, which stays.

    Returns:
        Whether every deletion succeeded.
    """
    settled = True
    for comment_id, body in notices:
        if not _retires(body, comment_id, current, keep):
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
        author: Verified REST login of the posting token (see
            :func:`verified_author`); without one nothing is deleted.
        attempt_id: The delivered attempt; newer attempts' notices stay.

    Returns:
        Whether the pull request carries no notice this attempt owns.
    """
    if not isinstance(author, str) or not author:
        logger.warning("Posting account unverified; leaving failure notices in place")
        return False
    notices = owned_notices(reporter=reporter, author=author, strict=False)
    if notices is None:
        return False
    return retire_notices(
        reporter=reporter,
        notices=notices,
        current=attempt_key(attempt_id),
    )
