"""CI takes prior review state from artifacts, never from a comment (#2930).

The sticky comment is matched by its marker, not by its author, so anyone who
can comment on a pull request can plant one carrying a valid state blob. Inside
GitHub Actions that blob must not reach the board, the artifact, or a skip
decision. Outside Actions the same blob is still the last-resort fallback.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.ai.review.attempt import ReviewAttempt, current_attempt
from lintro.ai.review.enums.finding_status import FindingStatus
from lintro.ai.review.github import (
    _refresh_sticky,
    post_review_converged_to_github,
    post_review_error_to_github,
    post_review_to_github,
)
from lintro.ai.review.github_constants import FAILURE_NOTICE_MARKER, STICKY_MARKER
from lintro.ai.review.lifecycle.state import (
    load_prior_review_state,
    persist_review_state,
)
from lintro.ai.review.models.convergence_decision import ConvergenceDecision
from lintro.ai.review.models.finding_record import FindingRecord
from lintro.ai.review.models.inline_post_failure import InlinePostFailure
from lintro.ai.review.models.review_context import ReviewContext
from lintro.ai.review.models.review_finding import Severity
from lintro.ai.review.models.review_result import ReviewResult
from lintro.ai.review.models.review_state import ReviewState
from lintro.ai.review.models.run_identity import RunIdentity
from lintro.ai.review.models.run_record import RunRecord
from lintro.ai.review.review_state_codec import leftover_state_block
from lintro.ai.review.state_store import load_ci_state, write_state_part
from tests.unit.ai.review.comment_reporter import CommentReporter

_REPO = "owner/name"
_PR = 7
_PLANTED_TITLE = "Planted finding nobody reported"


def _planted_state() -> ReviewState:
    """Build the history a planted comment claims.

    Returns:
        ReviewState: Two finished rounds and one open P1 record.
    """
    return ReviewState(
        runs=tuple(
            RunRecord(identity=RunIdentity(round=number, sha=f"planted{number}"))
            for number in (1, 2)
        ),
        findings=(
            FindingRecord(
                fingerprint="planted",
                severity=Severity.P1,
                category="security",
                title=_PLANTED_TITLE,
                file="src/planted.py",
                line=3,
                status=FindingStatus.OPEN,
            ),
        ),
    )


def _planted_body() -> str:
    """Render a comment carrying the sticky marker and a valid state blob.

    Returns:
        str: The comment body.
    """
    blob = leftover_state_block(state=_planted_state())
    return f"{STICKY_MARKER}\nNot a real board{blob}"


def _context() -> ReviewContext:
    """Build the context of the round being persisted.

    Returns:
        ReviewContext: An empty diff between two refs.
    """
    return ReviewContext(
        base_ref="main",
        head_ref="feature",
        changed_files=[],
        unified_diff="",
    )


@pytest.fixture
def planted(monkeypatch: pytest.MonkeyPatch) -> CommentReporter:
    """Serve a pull request whose only comment is the planted one.

    Args:
        monkeypatch: Fixture used to replace the reporter the loader builds.

    Returns:
        CommentReporter: The in-memory pull request.
    """
    reporter = CommentReporter((_planted_body(),))
    monkeypatch.setattr(
        "lintro.ai.integrations.github_pr.GitHubPRReporter",
        lambda **_kwargs: reporter,
    )
    return reporter


@pytest.fixture
def artifacts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Enter GitHub Actions with an empty artifact directory.

    Args:
        monkeypatch: Fixture used to set the environment.
        tmp_path: Scratch directory holding the artifact parts.

    Returns:
        Path: The artifact directory.
    """
    directory = tmp_path / "parts"
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("LINTRO_REVIEW_STATE_DIR", str(directory))
    return directory


@pytest.mark.usefixtures("planted")
def test_ci_starts_empty_and_persists_nothing_planted(
    artifacts: Path,
    sample_review_result: ReviewResult,
) -> None:
    """The planted history reaches neither the round nor the artifact.

    Args:
        artifacts: Empty artifact directory of a CI run.
        sample_review_result: The round being persisted.
    """
    loaded = load_prior_review_state(
        pr_number=_PR,
        head_ref="feature",
        repo=_REPO,
        post=True,
    )
    persist_review_state(
        result=sample_review_result,
        context=_context(),
        prior=loaded,
        pr_number=_PR,
        repo=_REPO,
    )
    persisted = load_ci_state(directory=artifacts, repo=_REPO, pr_number=_PR)

    assert_that(loaded).is_equal_to(ReviewState())
    assert_that([run.identity.round for run in persisted.runs]).is_equal_to([1])
    assert_that({record.title for record in persisted.findings}).is_equal_to(
        {finding.title for finding in sample_review_result.findings},
    )


@pytest.mark.usefixtures("planted")
def test_ci_continues_from_its_artifact(artifacts: Path) -> None:
    """Dropping the comment fallback leaves the trusted store in charge.

    Args:
        artifacts: Artifact directory of a CI run.
    """
    write_state_part(
        state=ReviewState(
            runs=(RunRecord(identity=RunIdentity(round=4, sha="abc1234")),),
            repo=_REPO,
            pr_number=_PR,
        ),
        directory=artifacts,
        sequence=1,
        final=True,
    )

    loaded = load_prior_review_state(
        pr_number=_PR,
        head_ref="feature",
        repo=_REPO,
        post=True,
    )

    assert_that([run.identity.sha for run in loaded.runs]).is_equal_to(["abc1234"])


@pytest.mark.usefixtures("planted")
def test_a_local_run_still_reads_the_comment() -> None:
    """Outside Actions the same blob is still the last resort."""
    loaded = load_prior_review_state(
        pr_number=_PR,
        head_ref="feature",
        repo=_REPO,
        post=True,
    )

    assert_that([run.identity.round for run in loaded.runs]).is_equal_to([1, 2])
    assert_that([record.title for record in loaded.findings]).is_equal_to(
        [_PLANTED_TITLE],
    )


@pytest.mark.parametrize("in_actions", [True, False], ids=["attr=ci", "attr=local"])
def test_the_board_shows_planted_findings_only_outside_ci(
    monkeypatch: pytest.MonkeyPatch,
    planted: CommentReporter,
    sample_review_result: ReviewResult,
    in_actions: bool,
) -> None:
    """The posting path has its own fallback, and CI must refuse it too.

    Args:
        monkeypatch: Fixture used to set the environment.
        planted: Pull request carrying the planted comment.
        sample_review_result: The round being posted.
        in_actions: Whether the run is inside GitHub Actions.
    """
    if in_actions:
        monkeypatch.setenv("GITHUB_ACTIONS", "true")

    post_review_to_github(result=sample_review_result, reporter=planted)

    board = planted.comments[1]
    assert_that(board).contains("Fail-open default")
    assert_that(_PLANTED_TITLE in board).is_equal_to(not in_actions)


@pytest.mark.usefixtures("artifacts")
def test_a_ci_skip_does_not_render_a_planted_board(planted: CommentReporter) -> None:
    """A converged stamp has nothing to re-render without trusted state.

    Args:
        planted: Pull request carrying the planted comment.
    """
    posted = post_review_converged_to_github(
        decision=ConvergenceDecision(converged=True, round_number=3),
        reporter=planted,
        prior_state=ReviewState(),
    )

    assert_that(posted).is_false()
    assert_that(planted.comments).is_equal_to({1: _planted_body()})


@pytest.mark.usefixtures("artifacts")
def test_a_ci_failure_does_not_render_a_planted_board(
    planted: CommentReporter,
) -> None:
    """A failed round reports itself separately from the untrusted comment.

    Args:
        planted: Pull request carrying the planted comment.
    """
    posted = post_review_error_to_github(
        error=RuntimeError("provider failed"),
        reporter=planted,
        prior_state=ReviewState(),
    )

    assert_that(posted).is_true()
    assert_that(planted.comments[1]).is_equal_to(_planted_body())
    assert_that(planted.comments[2]).starts_with(FAILURE_NOTICE_MARKER)
    assert_that(planted.comments[2]).does_not_contain(_PLANTED_TITLE)


def _render_refreshed(
    *,
    inline_failure: InlinePostFailure | None,
    comment_ids: dict[str, int] | None = None,
    inline_pending: bool = False,
) -> str:
    """Render a board naming the ids it was given.

    Args:
        inline_failure: Unused inline failure.
        comment_ids: Finding key to inline comment id.
        inline_pending: Unused pending flag.

    Returns:
        str: The board body.
    """
    del inline_failure, inline_pending
    return f"{STICKY_MARKER}\nrefreshed {comment_ids}"


@pytest.mark.parametrize(
    "comment_id",
    [1, None],
    ids=["attr=known_id", "attr=relocated"],
)
def test_a_refresh_edits_the_board_in_place(comment_id: int | None) -> None:
    """The refresh reaches the comment through the lifecycle's writer.

    Args:
        comment_id: Board id from the upsert, or ``None`` after a create.
    """
    reporter = CommentReporter((f"{STICKY_MARKER}\nfirst write",))

    _refresh_sticky(
        reporter=reporter,
        render=_render_refreshed,
        failure=None,
        comment_ids={"key#1": 99},
        comment_id=comment_id,
    )

    assert_that(reporter.comments).is_equal_to(
        {1: f"{STICKY_MARKER}\nrefreshed {{'key#1': 99}}"},
    )


def test_a_refused_refresh_keeps_the_published_board(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused edit neither replaces the board nor unpublishes the attempt.

    Args:
        monkeypatch: Fixture used to refuse the edit.
    """
    board = f"{STICKY_MARKER}\nfirst write"
    reporter = CommentReporter((board,))
    monkeypatch.setattr(reporter, "update_issue_comment_status", lambda **_: 403)
    attempt = ReviewAttempt(repository=_REPO, pull_request=_PR, posting="confirmed")
    token = current_attempt.set(attempt)
    try:
        _refresh_sticky(
            reporter=reporter,
            render=_render_refreshed,
            failure=None,
            comment_ids={"key#1": 99},
            comment_id=1,
        )
    finally:
        current_attempt.reset(token)

    assert_that(reporter.comments).is_equal_to({1: board})
    assert_that(attempt.posting).is_equal_to("confirmed")
