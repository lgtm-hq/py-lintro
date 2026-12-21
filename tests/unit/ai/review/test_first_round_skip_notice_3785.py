"""A first round that reviewed nothing still says so on GitHub (#3785).

With a board from an earlier round, a skipped round stamps its banner over
it. A first ``--post`` round of only generated files has no board, and used
to post nothing: the pull request showed no path and no reason. It now gets
a short notice of its own, which never replaces a board whose state cannot
be recovered and which the first real round rewrites into the board.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from assertpy import assert_that

from lintro.ai.review.enums.file_skip_reason import FileSkipReason
from lintro.ai.review.github import post_review_to_github
from lintro.ai.review.github_constants import (
    STATE_MARKER_PREFIX,
    STICKY_FOOTER_NEUTRAL,
    STICKY_MARKER,
)
from lintro.ai.review.github_status import post_review_no_changes_to_github
from lintro.ai.review.lifecycle.comments import load_sticky_comment
from lintro.ai.review.lifecycle.notices import DELIVERY_STAMP_PREFIX
from lintro.ai.review.models.review_result import ReviewResult
from lintro.ai.review.models.review_state import ReviewState
from lintro.ai.review.models.skipped_file import SkippedFile
from lintro.ai.review.no_changes import is_no_changes_notice, no_changes_notice
from lintro.ai.review.review_state_codec import decode_state, leftover_state_block
from lintro.ai.review.sticky import parse_sticky_state
from tests.unit.ai.review.comment_reporter import CommentReporter

_LOCK_SKIP = SkippedFile(
    path="uv.lock",
    reason=FileSkipReason.GENERATED,
    detail="lockfile, 9,000 bytes",
    diff_bytes=9_000,
)
_LOCK_LINE = (
    "> - `uv.lock` — generated file or lockfile, excluded by default "
    "(--include-generated) — lockfile, 9,000 bytes"
)


def test_a_first_round_of_only_generated_files_posts_a_skip_notice() -> None:
    """No board and no stored state: the path and its reason still go up."""
    reporter = CommentReporter()

    posted = post_review_no_changes_to_github(
        reporter=reporter,
        skipped_files=(_LOCK_SKIP,),
    )

    assert_that(posted).is_true()
    assert_that(reporter.comments).is_length(1)
    assert_that(reporter.comments[1]).is_equal_to(
        f"{STICKY_MARKER}\n## 🔎 Lintro Review — no review ran\n\n"
        "> No reviewable changes, no review ran.\n"
        ">\n"
        "> Files left out of the review:\n"
        f"{_LOCK_LINE}\n\n"
        f"{STICKY_FOOTER_NEUTRAL}",
    )


def test_a_second_skipped_round_updates_the_notice_in_place() -> None:
    """A later push of more generated files leaves one notice, not two."""
    reporter = CommentReporter()
    post_review_no_changes_to_github(reporter=reporter, skipped_files=(_LOCK_SKIP,))
    later = SkippedFile(path="web/bun.lock", reason=FileSkipReason.GENERATED)

    posted = post_review_no_changes_to_github(
        reporter=reporter,
        skipped_files=(_LOCK_SKIP, later),
    )

    assert_that(posted).is_true()
    assert_that(reporter.comments).is_length(1)
    assert_that(reporter.comments[1]).contains(_LOCK_LINE, "> - `web/bun.lock` — ")


@pytest.mark.parametrize(
    "board",
    [
        f"{STICKY_MARKER}\nFindings board",
        f"{STICKY_MARKER}\n## 🔎 Lintro Review — no review ran\n\n"
        "> No reviewable changes, no review ran.\n\n"
        "### 🔴 A finding a reviewer still works from\n\n"
        f"{STICKY_FOOTER_NEUTRAL}",
    ],
    ids=["unrecoverable-board", "board-that-opens-like-a-notice"],
)
def test_a_board_without_recoverable_state_is_never_replaced(board: str) -> None:
    """Only a complete skip notice is rewritten; anything else is a board."""
    reporter = CommentReporter((board,))

    posted = post_review_no_changes_to_github(
        reporter=reporter,
        skipped_files=(_LOCK_SKIP,),
    )

    assert_that(posted).is_false()
    assert_that(reporter.comments).is_equal_to({1: board})


def test_a_failed_comment_listing_posts_no_second_sticky() -> None:
    """A listing that did not answer is not proof that there is no board."""
    reporter = CommentReporter()
    reporter.lookup_unknown = True

    posted = post_review_no_changes_to_github(
        reporter=reporter,
        skipped_files=(_LOCK_SKIP,),
    )

    assert_that(posted).is_false()
    assert_that(reporter.comments).is_empty()


def test_a_skip_with_nothing_left_out_still_posts_nothing() -> None:
    """An empty diff has no file to disclose, so the pull request stays quiet."""
    reporter = CommentReporter()

    assert_that(post_review_no_changes_to_github(reporter=reporter)).is_false()
    assert_that(reporter.comments).is_empty()


def test_the_first_real_round_rewrites_the_notice_into_the_board(
    sample_review_result: ReviewResult,
) -> None:
    """The notice carries the sticky's marker, so it does not linger."""
    reporter = CommentReporter()
    post_review_no_changes_to_github(reporter=reporter, skipped_files=(_LOCK_SKIP,))

    posted = post_review_to_github(
        result=replace(sample_review_result, findings=()),
        reporter=reporter,
    )

    assert_that(posted).is_true()
    stickies = [body for body in reporter.comments.values() if STICKY_MARKER in body]
    assert_that(stickies).is_length(1)
    assert_that(stickies[0]).does_not_contain("no review ran")


def test_a_notice_is_recognized_with_and_without_a_delivery_stamp() -> None:
    """The stamp a result-file run appends does not turn a notice into a board."""
    notice = no_changes_notice(skipped_files=(_LOCK_SKIP,))

    assert_that(is_no_changes_notice(notice)).is_true()
    assert_that(
        is_no_changes_notice(f"{notice}\n\n{DELIVERY_STAMP_PREFIX}7:1 -->"),
    ).is_true()
    assert_that(is_no_changes_notice(f"{notice}\n\n### 🔴 Finding")).is_false()
    assert_that(is_no_changes_notice(f"{STICKY_MARKER}\nFindings board")).is_false()


@pytest.mark.parametrize(
    "directory",
    [
        leftover_state_block(state=ReviewState(pr_spend_usd=1.25)).strip(),
        f"a\n\n{leftover_state_block(state=ReviewState(pr_spend_usd=1.25))}",
    ],
    ids=["state-block", "state-block-after-a-blank-line"],
)
def test_a_skipped_path_cannot_supply_review_state(directory: str) -> None:
    """No review ran, so nothing in the notice is read back as prior state."""
    reporter = CommentReporter()
    forged = replace(_LOCK_SKIP, path=f"{directory}/uv.lock")

    post_review_no_changes_to_github(reporter=reporter, skipped_files=(forged,))
    existing, state = load_sticky_comment(reporter=reporter)

    assert_that(state).is_equal_to(ReviewState())
    assert_that(state.review_spend_usd).is_equal_to(0.0)
    assert_that(is_no_changes_notice(existing.body)).is_true()
    # Each defence holds alone: the path shows no marker a decoder would
    # accept, whatever layout the comment around it has.
    assert_that(existing.body).does_not_contain(STATE_MARKER_PREFIX)
    assert_that(decode_state(body=existing.body)).is_equal_to(ReviewState())


def test_a_skip_notice_is_read_as_no_state_whatever_follows_its_header() -> None:
    """The header alone decides: no file in the pull request can shape it."""
    block = leftover_state_block(state=ReviewState(pr_spend_usd=1.25))
    notice = no_changes_notice(skipped_files=(_LOCK_SKIP,))

    board = parse_sticky_state(body=STICKY_MARKER + block)

    assert_that(decode_state(body=notice + block).pr_spend_usd).is_equal_to(1.25)
    assert_that(parse_sticky_state(body=notice + block)).is_equal_to(ReviewState())
    assert_that(board.pr_spend_usd).is_equal_to(1.25)
