"""The two surfaces that stamp a round which produced no findings (#1954).

A round can end without a board of its own: the provider failed, or the stop
rule short-circuited it before it ran. Neither may blank the mission-control
board a reviewer is working from, so both re-render the last good board from
persisted state and write a one-line banner under the header. Both reach
GitHub through the same lifecycle owner as the success path, so a leftover
comment from another actor is handled identically whichever one runs.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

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
    load_sticky_comment,
    upsert_comment,
)
from lintro.ai.review.lifecycle.decision import ExistingComment
from lintro.ai.review.lifecycle.notices import (
    attempt_key,
    clear_owned_notices,
    current_attempt_id,
    is_newer,
    newer_delivery,
    notice_attempt,
    notice_author,
    owned_notices,
    retire_notices,
    stamp_delivery,
    verified_author,
)
from lintro.ai.review.lifecycle.skip_notice import post_skip_notice
from lintro.ai.review.lifecycle.state import resolve_prior_state
from lintro.ai.review.models.convergence_decision import ConvergenceDecision
from lintro.ai.review.models.review_metadata import ReviewMetadata
from lintro.ai.review.models.review_state import ReviewState
from lintro.ai.review.models.skipped_file import SkippedFile
from lintro.ai.review.no_changes import no_changes_banner, no_changes_notice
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
            invocation. When empty, the state left on the sticky is used,
            except inside GitHub Actions, where it is not trusted (#2930).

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
    comments = gh_reporter.lookup_issue_comments(markers=(STICKY_MARKER,))
    if comments is None:
        logger.warning(
            "Could not list review comments — leaving the pull request untouched",
        )
        return False
    existing = _comment_from_lookup(comments=comments, marker=STICKY_MARKER)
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
        return _upsert_owned_notice(
            reporter=gh_reporter,
            body=format_failure_notice(
                error=error,
                provider=provider,
                metadata=metadata,
            ),
        )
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
        clear_owned_notices(
            reporter=gh_reporter,
            author=verified_author(
                reporter=gh_reporter,
                written=getattr(gh_reporter, "last_comment_author", None),
            ),
            attempt_id=current_attempt_id(),
        )
    return outcome.ok


def _upsert_owned_notice(*, reporter: GitHubPRReporter, body: str) -> bool:
    """Write the one notice of a run without a result-file record.

    Inside Actions the attempt still comes from ``GITHUB_RUN_ID`` and
    ``GITHUB_RUN_ATTEMPT``, so the notice is ordered exactly as an attempt
    record's would be (#3663). Only a run outside Actions writes an
    orderless notice, and its cleanup leaves every ordered notice alone.
    Only the posting account's notices are edited or retired, and deletion
    needs a verified login.

    Args:
        reporter: GitHub client.
        body: Failure notice starting with the marker.

    Returns:
        Whether GitHub accepted the write.
    """
    attempt_id = current_attempt_id()
    if attempt_id is not None:
        return post_attempt_notice(
            reporter=reporter,
            attempt_id=attempt_id,
            body=body,
        )
    author = notice_author(reporter=reporter)[0]
    owned = owned_notices(reporter=reporter, author=author) if author else []
    if owned is None:
        return False
    candidates = [item for item in owned if notice_attempt(item[1]) is None]
    outcome = upsert_comment(
        reporter=reporter,
        kind=CommentKind.FAILURE_NOTICE,
        existing=ExistingComment(comment_id=candidates[0][0] if candidates else None),
        body=body,
    )
    login = verified_author(
        reporter=reporter,
        written=getattr(reporter, "last_comment_author", None),
    )
    if outcome.ok and login:
        latest = owned_notices(reporter=reporter, author=login) or []
        keep = outcome.comment_id or (candidates[0][0] if candidates else None)
        if keep is None and latest:
            keep = latest[-1][0]
        retire_notices(reporter=reporter, notices=latest, current=None, keep=keep)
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
    author, method = notice_author(reporter=reporter)
    attempt = current_attempt.get()
    if attempt:
        attempt.notice_lookup = method
        attempt.notice_author = author
    prefix = f"{FAILURE_NOTICE_MARKER}\n<!-- attempt_id: {attempt_id} -->"
    current = attempt_key(attempt_id)
    # Attempt IDs are public. Without a trusted login, always create first.
    notices = owned_notices(reporter=reporter, author=author) if author else []
    if notices is None:
        return False
    if any(is_newer(text, current) for _, text in notices) or newer_delivery(
        reporter=reporter,
        author=author,
        current=current,
    ):
        # A newer attempt owns the pull request's notice or board (#3663).
        logger.warning("A newer review attempt already reported; not posting")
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
        latest = owned_notices(reporter=reporter, author=login) or []
        overtaken = any(is_newer(text, current) for _, text in latest)
        if overtaken or newer_delivery(
            reporter=reporter,
            author=login,
            current=current,
        ):
            # A newer attempt reported or delivered while this one was
            # writing, possibly unseen before the write: it wins.
            reporter.delete_issue_comment(comment_id=outcome.comment_id)
            return False
        retire_notices(
            reporter=reporter,
            notices=latest,
            current=current,
            keep=outcome.comment_id,
        )
    return True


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
            sticky's own decoded state is used instead, except inside GitHub
            Actions, where it is not trusted (#2930).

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
    skipped_files: Sequence[SkippedFile] = (),
) -> bool:
    """Disclose an empty selection over the stored board without editing state.

    The banner names every file that was left out and why (a selection of
    only generated files reviews nothing, #3785), and how many open P1
    records the stored board still carries. No record is resolved: the board
    is re-rendered from the stored state as the last real round left it.

    A first round has no board to stamp. The files it left out are then
    named in a short notice of their own, so a pull request of only
    ``uv.lock`` still says on GitHub what was skipped and why. A board whose
    state cannot be recovered is never replaced by that notice.

    Args:
        pr_number: Pull request number.
        repo: Repository slug.
        reporter: Optional GitHub reporter.
        prior_state: Stored state recovered before context collection completed.
        skipped_files: Files left out before the selection came up empty.

    Returns:
        Whether the disclosure was posted: over a recoverable board, or as
        the notice of a round with no board.
    """
    return _post_skipped_review(
        banner=lambda state: no_changes_banner(
            skipped_files=skipped_files,
            open_p1=count_blocking_findings(findings=state.findings),
        ),
        pr_number=pr_number,
        repo=repo,
        reporter=reporter,
        prior_state=prior_state,
        notice=no_changes_notice(skipped_files=skipped_files) if skipped_files else "",
    )


def _post_skipped_review(
    *,
    banner: Callable[[ReviewState], str],
    pr_number: int | None,
    repo: str | None,
    reporter: GitHubPRReporter | None,
    prior_state: ReviewState | None,
    notice: str = "",
) -> bool:
    """Re-render a recoverable board with a skip banner, preserving its state.

    Args:
        banner: Render the disclosure for the recovered state.
        pr_number: Pull request number.
        repo: Repository slug.
        reporter: Optional GitHub reporter.
        prior_state: Stored state recovered by the caller.
        notice: The whole comment to post when no board can be re-rendered
            and none would be lost; empty posts nothing then.

    Returns:
        Whether a board was recovered and posted, or the notice was.
    """
    gh_reporter = reporter or GitHubPRReporter(pr_number=pr_number, repo=repo)
    if not gh_reporter.is_available():
        logger.warning("GitHub PR context not available — skipping review skip stamp")
        return False
    existing, sticky_state = load_sticky_comment(reporter=gh_reporter)
    state = resolve_prior_state(
        prior_state=prior_state,
        sticky_state=sticky_state,
    )
    if not any(not run.coverage.checkpoint for run in state.runs):
        # Nothing recoverable to re-render: overwriting the live board with
        # the empty-state page would erase the findings a reviewer is still
        # working from. A first round has no board to lose and gets the
        # notice; otherwise leave the sticky untouched and say so.
        noticed = post_skip_notice(
            reporter=gh_reporter,
            existing=existing,
            notice=notice,
        )
        _clear_after_skip(reporter=gh_reporter)
        if noticed is not None:
            return noticed
        logger.warning(
            "No prior review state is recoverable — leaving the sticky "
            "untouched instead of stamping a skipped round over it",
        )
        return False
    body = stamp_delivery(
        render_state_sticky(
            state=state,
            banner=banner(state),
            repo=repo or gh_reporter.repo or "",
            pr_number=pr_number if pr_number is not None else gh_reporter.pr_number,
        ),
    )
    outcome = upsert_comment(
        reporter=gh_reporter,
        kind=CommentKind.STICKY,
        existing=existing,
        body=body,
    )
    if outcome.ok:
        _clear_after_skip(reporter=gh_reporter)
    return outcome.ok


def _clear_after_skip(*, reporter: GitHubPRReporter) -> bool:
    """Clear this account's notices up to the current attempt.

    Args:
        reporter: GitHub client.

    Returns:
        Whether the cleanup finished; a failure is logged, never hidden.
    """
    cleared = clear_owned_notices(
        reporter=reporter,
        author=verified_author(
            reporter=reporter,
            written=getattr(reporter, "last_comment_author", None),
        ),
        attempt_id=current_attempt_id(),
    )
    if not cleared:
        logger.warning("Failure notices could not be cleared after the skip banner")
    return cleared
