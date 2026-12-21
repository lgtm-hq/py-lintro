"""Post the notice of a skipped round that has no board to stamp (#3785).

A skipped round normally writes its banner over the last good board. A first
round has none: saying nothing would leave a pull request of only generated
files with no sign that anything went unread. The notice is written only
where no board can be lost by it, which is the one decision made here.
"""

from __future__ import annotations

from lintro.ai.integrations.github_pr import GitHubPRReporter
from lintro.ai.review.enums.comment_kind import CommentKind
from lintro.ai.review.github_constants import STICKY_MARKER
from lintro.ai.review.lifecycle.comments import upsert_comment
from lintro.ai.review.lifecycle.decision import ExistingComment
from lintro.ai.review.lifecycle.notices import stamp_delivery
from lintro.ai.review.no_changes import is_no_changes_notice

__all__ = ["post_skip_notice"]


def _no_board_to_lose(
    *,
    reporter: GitHubPRReporter,
    existing: ExistingComment,
) -> bool:
    """Tell whether a skip notice can be written without replacing a board.

    Args:
        reporter: GitHub client.
        existing: The sticky comment the first lookup found, if any.

    Returns:
        True when the pull request has no sticky at all, confirmed by a
        listing that did not fail, or only an earlier round's skip notice.
        A board whose state cannot be recovered is never given up.
    """
    if existing.comment_id is not None:
        return is_no_changes_notice(existing.body)
    # The first lookup reads a failed listing as "no comment": creating a
    # second sticky beside an unseen board needs a listing that answered.
    comments = reporter.lookup_issue_comments(markers=(STICKY_MARKER,))
    return comments is not None and STICKY_MARKER not in comments


def post_skip_notice(
    *,
    reporter: GitHubPRReporter,
    existing: ExistingComment,
    notice: str,
) -> bool | None:
    """Write a skipped round's notice where no board would be lost by it.

    Args:
        reporter: GitHub client.
        existing: The sticky comment already on the pull request, if any.
        notice: The whole comment to post; empty posts nothing.

    Returns:
        Whether GitHub accepted the notice, or ``None`` when it was not
        attempted: there is nothing to say, or a board is in its place.
    """
    if not notice or not _no_board_to_lose(reporter=reporter, existing=existing):
        return None
    return upsert_comment(
        reporter=reporter,
        kind=CommentKind.STICKY,
        existing=existing,
        body=stamp_delivery(notice),
    ).ok
