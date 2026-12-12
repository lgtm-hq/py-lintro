"""The two surfaces that stamp a round which produced no findings (#1954).

A round can end without a board of its own: the provider failed, or the stop
rule short-circuited it before it ran. Neither may blank the mission-control
board a reviewer is working from, so both re-render the last good board from
persisted state and write a one-line banner under the header. Both reach
GitHub through the same lifecycle owner as the success path, so a leftover
comment from another actor is handled identically whichever one runs.
"""

from __future__ import annotations

import os
from collections.abc import Callable

from loguru import logger

from lintro.ai.integrations.github_pr import GitHubPRReporter
from lintro.ai.review.attempt import current_attempt
from lintro.ai.review.enums.comment_kind import CommentKind
from lintro.ai.review.finding_matcher import count_blocking_findings
from lintro.ai.review.github_constants import FAILURE_NOTICE_MARKER, STICKY_MARKER
from lintro.ai.review.github_errors import (
    format_error_comment,
    format_failure_notice,
    is_error_only_comment,
)
from lintro.ai.review.github_notes import format_convergence_banner
from lintro.ai.review.lifecycle.comments import (
    clear_failure_notice,
    load_sticky_comment,
    upsert_comment,
)
from lintro.ai.review.lifecycle.decision import ExistingComment
from lintro.ai.review.lifecycle.state import resolve_prior_state
from lintro.ai.review.models.convergence_decision import ConvergenceDecision
from lintro.ai.review.models.review_metadata import ReviewMetadata
from lintro.ai.review.models.review_state import ReviewState
from lintro.ai.review.no_changes import NO_CHANGES_DETAIL
from lintro.ai.review.sticky import parse_sticky_state, render_state_sticky

__all__ = [
    "post_attempt_notice",
    "post_review_converged_to_github",
    "post_review_error_to_github",
    "post_review_no_changes_to_github",
]


def post_review_error_to_github(
    *,
    error: Exception,
    provider: str | None = None,
    metadata: ReviewMetadata | None = None,
    pr_number: int | None = None,
    repo: str | None = None,
    reporter: GitHubPRReporter | None = None,
    prior_state: ReviewState | None = None,
) -> bool:
    """Post (or update) the sticky comment with a formatted API-error message.

    When the sticky already carries a successful round, the failure is
    rendered as a banner over a re-render of that round's board rather than
    replacing it (#1954). The persisted state is passed through untouched
    either way, so a failed round never advances the round counter or edits
    tracked findings. With a result file the notice is always separate so a
    fallback can locate it by the same marker, author and attempt identity.

    Args:
        error: The exception raised during review.
        provider: Provider identifier used for provider-aware classification.
        metadata: Optional metadata for a mechanics footer.
        pr_number: Optional pull request number override.
        repo: Optional repository override (owner/name).
        reporter: Optional preconfigured GitHub reporter.
        prior_state: Artifact or local ledger state already loaded for this
            invocation. When empty, the state left on the sticky is used.

    Returns:
        True when posting succeeded; False otherwise.
    """
    gh_reporter = reporter or GitHubPRReporter(pr_number=pr_number, repo=repo)
    if not gh_reporter.is_available():
        logger.warning("GitHub PR context not available — skipping error posting")
        return False
    if attempt := current_attempt.get():
        return post_attempt_notice(
            reporter=gh_reporter,
            attempt_id=attempt.attempt_id,
            body=format_failure_notice(
                error=error,
                provider=provider,
                metadata=metadata,
            ),
        )
    notices: list[tuple[int, str]] = []
    comments = gh_reporter.lookup_issue_comments(
        markers=(STICKY_MARKER, FAILURE_NOTICE_MARKER),
        anchored=(FAILURE_NOTICE_MARKER,),
        all_matches=notices,
    )
    if comments is None:
        logger.warning(
            "Could not list review comments — leaving the pull request untouched",
        )
        return False
    existing = _comment_from_lookup(comments=comments, marker=STICKY_MARKER)
    notice = _comment_from_lookup(comments=comments, marker=FAILURE_NOTICE_MARKER)
    state = resolve_prior_state(
        prior_state=prior_state,
        sticky_state=parse_sticky_state(body=existing.body),
    )
    recoverable = any(not run.coverage.checkpoint for run in state.runs)
    if (
        not recoverable
        and existing.comment_id is not None
        and not is_error_only_comment(existing.body)
    ):
        # A previous recoverable failure may have left an older banner in the
        # board. We cannot safely remove it without state: the separate notice
        # names the latest attempt and head while the board remains untouched.
        clear_failure_notice(reporter=gh_reporter, notices=notices[1:])
        return upsert_comment(
            reporter=gh_reporter,
            kind=CommentKind.FAILURE_NOTICE,
            existing=notice,
            body=format_failure_notice(
                error=error,
                provider=provider,
                metadata=metadata,
            ),
        ).ok
    body = format_error_comment(
        error=error,
        provider=provider,
        metadata=metadata,
        prior_state=state,
        repo=repo or gh_reporter.repo or "",
        pr_number=pr_number if pr_number is not None else gh_reporter.pr_number,
    )
    outcome = upsert_comment(
        reporter=gh_reporter,
        kind=CommentKind.ERROR,
        existing=existing,
        body=body,
    )
    if outcome.ok:
        clear_failure_notice(reporter=gh_reporter, notices=notices)
    return outcome.ok


def post_attempt_notice(
    *,
    reporter: GitHubPRReporter,
    attempt_id: str,
    body: str,
) -> bool:
    """Update only this account's notice for the same attempt.

    Args:
        reporter: Authenticated GitHub client.
        attempt_id: Identity read from the started record.
        body: Failure notice starting with the existing marker.

    Returns:
        Whether GitHub accepted this write.
    """
    author, method = _notice_author(reporter=reporter)
    attempt = current_attempt.get()
    if attempt:
        attempt.notice_lookup = method
        attempt.notice_author = author
    prefix = f"{FAILURE_NOTICE_MARKER}\n<!-- attempt_id: {attempt_id} -->"
    # Attempt IDs are public. Without a trusted login, always create first.
    notices = _list_notices(reporter=reporter, author=author) if author else []
    if notices is None:
        return False
    candidate = max(
        (key for key, text in notices if text.splitlines()[:2] == prefix.splitlines()),
        default=None,
    )
    content = prefix + body.removeprefix(FAILURE_NOTICE_MARKER)
    outcome = upsert_comment(
        reporter=reporter,
        kind=CommentKind.FAILURE_NOTICE,
        existing=ExistingComment(comment_id=candidate),
        body=content,
        require_id=True,
    )
    if candidate is not None and outcome.status in {403, 404}:
        outcome = upsert_comment(
            reporter=reporter,
            kind=CommentKind.FAILURE_NOTICE,
            existing=ExistingComment(),
            body=content,
            require_id=True,
        )
    if not outcome.ok or outcome.comment_id is None:
        return False
    created = outcome.comment_id != candidate
    login = reporter.last_comment_author if created else author
    if attempt:
        attempt.notice_author = login
    if login and reporter.last_comment_author == login:
        if created:
            notices = _list_notices(reporter=reporter, author=login) or []
        live_id = outcome.comment_id
        clear_failure_notice(
            reporter=reporter,
            notices=[
                item for item in notices if item[0] < live_id and item[0] != candidate
            ],
        )
    return True


def _notice_author(*, reporter: GitHubPRReporter) -> tuple[str | None, str]:
    """Resolve the REST login for notice lookups.

    Args:
        reporter: GitHub client for the posting token.

    Returns:
        Login and lookup method, including the installation-token fallback.
    """
    data = reporter.graphql_request(
        query="query { viewer { __typename login } }",
        variables={},
    )
    viewer = data.get("viewer") if data else None
    if isinstance(viewer, dict):
        login = viewer.get("login")
        if isinstance(login, str) and login:
            if viewer.get("__typename") == "Bot" and not login.endswith("[bot]"):
                login += "[bot]"
            return login, "viewer"
    if configured := os.getenv("LINTRO_NOTICE_AUTHOR"):
        return configured, "environment"
    return None, "marker"


def _list_notices(
    *,
    reporter: GitHubPRReporter,
    author: str,
) -> list[tuple[int, str]] | None:
    """Collect anchored notices for one REST login.

    Args:
        reporter: GitHub client.
        author: Required REST login.

    Returns:
        Matched notices, or None if the listing failed.
    """
    notices: list[tuple[int, str]] = []
    comments = reporter.lookup_issue_comments(
        markers=(FAILURE_NOTICE_MARKER,),
        anchored=(FAILURE_NOTICE_MARKER,),
        author=author,
        all_matches=notices,
    )
    return notices if comments is not None else None


def _comment_from_lookup(
    *,
    comments: dict[str, tuple[int, str]],
    marker: str,
) -> ExistingComment:
    """Describe one comment from a successful listing.

    Args:
        comments: Marker matches from the reporter.
        marker: Marker to select.

    Returns:
        The existing comment, or a confirmed empty descriptor.
    """
    found = comments.get(marker)
    return (
        ExistingComment(comment_id=found[0], body=found[1])
        if found
        else ExistingComment()
    )


def post_review_converged_to_github(
    *,
    decision: ConvergenceDecision,
    pr_number: int | None = None,
    repo: str | None = None,
    reporter: GitHubPRReporter | None = None,
    prior_state: ReviewState | None = None,
) -> bool:
    """Stamp the sticky comment for a round the stop rule short-circuited.

    The board itself is re-rendered untouched from persisted state and the
    convergence banner is written under the header, exactly as a failed round
    is rendered (#1954): a skipped round produced no findings, so it must not
    advance the round counter, edit tracked findings, or blank the board a
    reviewer is still working from.

    Args:
        decision: The converged decision that skipped the round.
        pr_number: Optional pull request number override.
        repo: Optional repository override (owner/name).
        reporter: Optional preconfigured GitHub reporter.
        prior_state: State already loaded for this invocation. When empty, the
            sticky's own decoded state is used instead.

    Returns:
        True when posting succeeded; False when there is no pull request
        context or no recoverable prior state to re-render the board from.
    """
    return _post_skipped_review(
        banner=lambda state: format_convergence_banner(
            decision=decision,
            open_p1=count_blocking_findings(findings=state.findings),
        ),
        pr_number=pr_number,
        repo=repo,
        reporter=reporter,
        prior_state=prior_state,
    )


def post_review_no_changes_to_github(
    *,
    pr_number: int | None = None,
    repo: str | None = None,
    reporter: GitHubPRReporter | None = None,
    prior_state: ReviewState | None = None,
) -> bool:
    """Disclose an empty selection over the stored board without editing state.

    Args:
        pr_number: Pull request number.
        repo: Repository slug.
        reporter: Optional GitHub reporter.
        prior_state: Stored state recovered before context collection completed.

    Returns:
        Whether a recoverable board was successfully re-rendered.
    """
    return _post_skipped_review(
        banner=lambda _: f"> {NO_CHANGES_DETAIL}",
        pr_number=pr_number,
        repo=repo,
        reporter=reporter,
        prior_state=prior_state,
    )


def _post_skipped_review(
    *,
    banner: Callable[[ReviewState], str],
    pr_number: int | None,
    repo: str | None,
    reporter: GitHubPRReporter | None,
    prior_state: ReviewState | None,
) -> bool:
    """Re-render a recoverable board with a skip banner, preserving its state.

    Args:
        banner: Render the disclosure for the recovered state.
        pr_number: Pull request number.
        repo: Repository slug.
        reporter: Optional GitHub reporter.
        prior_state: Stored state recovered by the caller.

    Returns:
        Whether a board was recovered and posted.
    """
    gh_reporter = reporter or GitHubPRReporter(pr_number=pr_number, repo=repo)
    if not gh_reporter.is_available():
        logger.warning("GitHub PR context not available — skipping review skip stamp")
        return False
    notices: list[tuple[int, str]] = []
    existing, sticky_state = load_sticky_comment(reporter=gh_reporter, notices=notices)
    state = resolve_prior_state(
        prior_state=prior_state,
        sticky_state=sticky_state,
    )
    if not any(not run.coverage.checkpoint for run in state.runs):
        # Nothing recoverable to re-render: overwriting the live board with
        # the empty-state page would erase the findings a reviewer is still
        # working from, so leave the sticky untouched and say so.
        clear_failure_notice(reporter=gh_reporter, notices=notices)
        logger.warning(
            "No prior review state is recoverable — leaving the sticky "
            "untouched instead of stamping a skipped round over it",
        )
        return False
    body = render_state_sticky(
        state=state,
        banner=banner(state),
        repo=repo or gh_reporter.repo or "",
        pr_number=pr_number if pr_number is not None else gh_reporter.pr_number,
    )
    outcome = upsert_comment(
        reporter=gh_reporter,
        kind=CommentKind.STICKY,
        existing=existing,
        body=body,
    )
    if outcome.ok:
        clear_failure_notice(reporter=gh_reporter, notices=notices)
    return outcome.ok
