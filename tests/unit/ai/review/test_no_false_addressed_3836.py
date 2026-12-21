"""Replays: silence never stamps ``✔ Addressed`` without a changed anchor (#3836).

An audit of review runs found open threads stamped ``Addressed`` and resolved
when a stochastic re-read simply did not report the finding again: at the
same head, on a line nobody touched, and on rounds with no tree to compare.
Each scenario below runs round two through ``run_review`` on a real git
repository (delta and full mode), then the matcher and the thread lifecycle
exactly as the GitHub path does. Round one reported X at ``a.py:81`` and
opened a thread; round two's canned provider reports nothing.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.ai.review.enums.finding_status import FindingStatus
from lintro.ai.review.enums.review_checkout import ReviewCheckout
from lintro.ai.review.models.review_context import ReviewContext
from lintro.ai.review.models.review_state import ReviewState
from tests.unit.ai.review import test_full_round_rename_3413 as harness
from tests.unit.ai.review.scratch_repo_fixtures import commit, git, lines

_MODES = [
    pytest.param(False, id="delta"),
    pytest.param(True, id="full"),
]

_THREAD = f"T{harness._THREAD_ID}"


def _edit(repo: Path, *, index: int, row: str | None, insert: bool = False) -> None:
    """Replace, delete or insert one row of ``a.py`` and commit.

    Args:
        repo: The repository.
        index: Zero-based row index.
        row: The new row, or ``None`` to delete the row.
        insert: Insert ``row`` before ``index`` instead of replacing.
    """
    rows = (repo / "a.py").read_text().splitlines(keepends=True)
    if insert and row is not None:
        rows.insert(index, row)
    elif row is None:
        del rows[index]
    else:
        rows[index] = row
    (repo / "a.py").write_text("".join(rows))
    commit(repo, "edit a.py")


def _assert_not_addressed(round_: harness._Round, *, line: int = 81) -> None:
    """X stays open and unverified, its thread neither stamped nor resolved.

    Args:
        round_: Round two.
        line: Where X is persisted.
    """
    assert_that(round_.counts).is_equal_to((1, 0, 0))
    assert_that(round_.match.resolved).is_empty()
    assert_that(round_.resolved_threads).is_empty()
    (carried,) = round_.match.carried
    assert_that(carried.unverified).is_true()
    (kept,) = round_.state.findings
    assert_that(kept.status).is_equal_to(FindingStatus.OPEN)
    assert_that(kept.line).is_equal_to(line)
    assert_that(round_.sticky).does_not_contain("Addressed in")


@pytest.mark.parametrize("force_full", _MODES)
def test_a_re_read_at_the_same_head_does_not_address_x(
    tmp_path: Path,
    force_full: bool,
) -> None:
    """Nothing was committed: the omission is the model's, not a fix.

    Args:
        tmp_path: Pytest temp dir.
        force_full: ``--full``.
    """
    repo, base, prior = harness._first_round(tmp_path)

    round_ = harness._round(
        repo=repo,
        base=base,
        prior=prior,
        reported=[],
        force_full=force_full,
    )

    _assert_not_addressed(round_)


@pytest.mark.parametrize("line_edited", [False, True])
@pytest.mark.parametrize("force_full", _MODES)
def test_a_no_tree_re_read_does_not_address_x(
    tmp_path: Path,
    force_full: bool,
    line_edited: bool,
) -> None:
    """Without a tree nothing can be compared, so nothing resolves on absence.

    Args:
        tmp_path: Pytest temp dir.
        force_full: ``--full``.
        line_edited: Whether X's line was edited before the round.
    """
    repo, base, prior = harness._first_round(tmp_path)
    if line_edited:
        _edit(repo, index=80, row="fixed_81 = 81\n")
    with_tree = harness._git_context

    def no_tree(*, repo: Path, base: str) -> ReviewContext:
        return replace(
            with_tree(repo=repo, base=base),
            checkout=ReviewCheckout.NONE,
        )

    with patch.object(harness, "_git_context", no_tree):
        round_ = harness._round(
            repo=repo,
            base=base,
            prior=prior,
            reported=[],
            force_full=force_full,
        )

    assert_that(round_.result.metadata.changed_anchors).is_equal_to(())
    _assert_not_addressed(round_)


@pytest.mark.parametrize("force_full", _MODES)
def test_a_commit_to_another_file_does_not_address_x(
    tmp_path: Path,
    force_full: bool,
) -> None:
    """``a.py`` is untouched; an unrelated file changed.

    Args:
        tmp_path: Pytest temp dir.
        force_full: ``--full``.
    """
    repo, base, prior = harness._first_round(tmp_path)
    (repo / "b.py").write_text(lines(20, label="other"))
    commit(repo, "unrelated change")

    round_ = harness._round(
        repo=repo,
        base=base,
        prior=prior,
        reported=[],
        force_full=force_full,
    )

    _assert_not_addressed(round_)


@pytest.mark.parametrize("force_full", _MODES)
def test_lines_moved_by_an_insertion_above_do_not_address_x(
    tmp_path: Path,
    force_full: bool,
) -> None:
    """X's own line only shifted down: it is carried, not addressed.

    Args:
        tmp_path: Pytest temp dir.
        force_full: ``--full``.
    """
    repo, base, prior = harness._first_round(tmp_path)
    _edit(repo, index=10, row="inserted = 0\n", insert=True)

    round_ = harness._round(
        repo=repo,
        base=base,
        prior=prior,
        reported=[],
        force_full=force_full,
    )

    # A full round persists X at this head; a delta round at its base.
    _assert_not_addressed(round_, line=82 if force_full else 81)


@pytest.mark.parametrize("row", ["fixed_81 = 81\n", None], ids=["edited", "deleted"])
@pytest.mark.parametrize("force_full", _MODES)
def test_a_genuinely_fixed_line_addresses_x(
    tmp_path: Path,
    force_full: bool,
    row: str | None,
) -> None:
    """X's own line changed and the re-read is silent: X is addressed.

    Args:
        tmp_path: Pytest temp dir.
        force_full: ``--full``.
        row: What line 81 becomes; ``None`` deletes it.
    """
    repo, base, prior = harness._first_round(tmp_path)
    (x,) = prior.findings
    _edit(repo, index=80, row=row)

    round_ = harness._round(
        repo=repo,
        base=base,
        prior=prior,
        reported=[],
        force_full=force_full,
    )

    assert_that(round_.result.metadata.changed_anchors).is_equal_to((x.key,))
    assert_that(round_.counts).is_equal_to((0, 0, 1))
    assert_that(round_.resolved_threads).is_equal_to((_THREAD,))
    (kept,) = round_.state.findings
    assert_that(kept.status).is_equal_to(FindingStatus.RESOLVED)


def _no_tree_round(
    *,
    repo: Path,
    base: str,
    prior: ReviewState,
    force_full: bool,
) -> harness._Round:
    """Run a silent round with no tree to compare against.

    Args:
        repo: The repository.
        base: The base commit.
        prior: State carried into the round.
        force_full: ``--full``.

    Returns:
        The round.
    """
    with_tree = harness._git_context

    def no_tree(*, repo: Path, base: str) -> ReviewContext:
        return replace(
            with_tree(repo=repo, base=base),
            checkout=ReviewCheckout.NONE,
        )

    with patch.object(harness, "_git_context", no_tree):
        return harness._round(
            repo=repo,
            base=base,
            prior=prior,
            reported=[],
            force_full=force_full,
        )


@pytest.mark.parametrize("third_head", ["same", "other_file"])
@pytest.mark.parametrize("force_full", _MODES)
def test_an_edit_a_no_tree_round_already_saw_is_no_evidence_later(
    tmp_path: Path,
    force_full: bool,
    third_head: str,
) -> None:
    """X's line was edited before a no-tree round; a later silent round is no fix.

    The no-tree round carries X at its old head, so the edit still lies
    between X's ``line_sha`` and every later head. It is no fresh evidence:
    a rerun at the same head, or a head that only touched another file,
    must not address X.

    Args:
        tmp_path: Pytest temp dir.
        force_full: ``--full``.
        third_head: ``same`` reruns at the no-tree head; ``other_file``
            commits an unrelated file first.
    """
    repo, base, prior = harness._first_round(tmp_path)
    _edit(repo, index=80, row="still_buggy_81 = 81\n")
    second = _no_tree_round(repo=repo, base=base, prior=prior, force_full=force_full)
    _assert_not_addressed(second)
    if third_head == "other_file":
        (repo / "b.py").write_text(lines(20, label="other"))
        commit(repo, "unrelated change")

    third = harness._round(
        repo=repo,
        base=base,
        prior=second.state,
        reported=[],
        force_full=force_full,
    )

    assert_that(third.result.metadata.changed_anchors).is_equal_to(())
    _assert_not_addressed(third)


@pytest.mark.parametrize("force_full", _MODES)
def test_a_fresh_edit_after_a_no_tree_round_addresses_x(
    tmp_path: Path,
    force_full: bool,
) -> None:
    """X's line is edited after a no-tree round that left it untouched.

    Args:
        tmp_path: Pytest temp dir.
        force_full: ``--full``.
    """
    repo, base, prior = harness._first_round(tmp_path)
    (x,) = prior.findings
    _edit(repo, index=10, row="unrelated_11 = 11\n")
    second = _no_tree_round(repo=repo, base=base, prior=prior, force_full=force_full)
    _assert_not_addressed(second)
    _edit(repo, index=80, row="fixed_81 = 81\n")

    third = harness._round(
        repo=repo,
        base=base,
        prior=second.state,
        reported=[],
        force_full=force_full,
    )

    assert_that(third.result.metadata.changed_anchors).is_equal_to((x.key,))
    assert_that(third.counts).is_equal_to((0, 0, 1))
    assert_that(third.resolved_threads).is_equal_to((_THREAD,))


@pytest.mark.parametrize("context_lines", [1, 2])
@pytest.mark.parametrize("force_full", _MODES)
def test_edits_flanking_x_do_not_address_x_under_inter_hunk_context(
    tmp_path: Path,
    force_full: bool,
    context_lines: int,
) -> None:
    """``diff.interHunkContext`` must not merge the hunks around X's line.

    Lines 80 and 82 change, 81 does not. With the user's inter-hunk context
    git would join both edits into one hunk that swallows line 81.

    Args:
        tmp_path: Pytest temp dir.
        force_full: ``--full``.
        context_lines: The configured ``diff.interHunkContext``.
    """
    repo, base, prior = harness._first_round(tmp_path)
    git(repo, "config", "diff.interHunkContext", str(context_lines))
    rows = (repo / "a.py").read_text().splitlines(keepends=True)
    rows[79] = "edited_80 = 80\n"
    rows[81] = "edited_82 = 82\n"
    (repo / "a.py").write_text("".join(rows))
    commit(repo, "edit around a.py:81")

    round_ = harness._round(
        repo=repo,
        base=base,
        prior=prior,
        reported=[],
        force_full=force_full,
    )

    assert_that(round_.result.metadata.changed_anchors).is_equal_to(())
    _assert_not_addressed(round_)
