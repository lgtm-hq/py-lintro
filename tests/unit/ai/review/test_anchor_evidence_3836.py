"""Silence resolves an in-place finding only on a changed anchor (#3836).

Unit cover for :mod:`lintro.ai.review.anchor_evidence` and for the matcher
rule it feeds: an unreported prior finding in place resolves only when the
round's anchor evidence lists it. The replay tests in
``test_no_false_addressed_3836.py`` drive the same rule end to end.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.ai.review.anchor_evidence import anchor_changed, changed_anchors
from lintro.ai.review.enums.finding_match_outcome import FindingMatchOutcome
from lintro.ai.review.enums.finding_status import FindingStatus
from lintro.ai.review.enums.review_checkout import ReviewCheckout
from lintro.ai.review.finding_matcher import match_findings
from lintro.ai.review.git_line_map import Hunks
from lintro.ai.review.models.finding_record import FindingRecord
from lintro.ai.review.models.pr_metadata import PRMetadata
from lintro.ai.review.models.review_context import ReviewContext
from lintro.ai.review.models.review_finding import Severity
from lintro.ai.review.models.review_state import ReviewState
from lintro.ai.review.moved_candidates import placements
from tests.unit.ai.review.scratch_repo_fixtures import commit, git, lines

_HEAD = "a" * 40
_NEXT = "b" * 40


def _record(*, line: int = 81, line_sha: str = _HEAD) -> FindingRecord:
    """An open X recorded at ``a.py:line``.

    Args:
        line: The stored line.
        line_sha: The head the line is in the coordinates of.

    Returns:
        The record.
    """
    return FindingRecord(
        fingerprint="f" * 16,
        ordinal=1,
        severity=Severity.P2,
        category="logic-bug",
        file="a.py",
        line=line,
        title="X",
        status=FindingStatus.OPEN,
        line_sha=line_sha,
    )


@pytest.mark.parametrize(
    ("line", "hunks", "expected"),
    [
        pytest.param(81, None, False, id="git-could-not-compare"),
        pytest.param(81, (), False, id="file-unchanged"),
        pytest.param(81, ((81, 1, 1),), True, id="line-edited"),
        pytest.param(81, ((80, 3, 0),), True, id="line-deleted"),
        pytest.param(81, ((10, 0, 4),), False, id="lines-inserted-above"),
        pytest.param(81, ((200, 1, 1),), False, id="edit-further-down"),
        pytest.param(0, ((200, 1, 1),), True, id="file-level-file-changed"),
        pytest.param(0, (), False, id="file-level-file-unchanged"),
    ],
)
def test_only_an_edited_or_removed_line_is_a_changed_anchor(
    line: int,
    hunks: Hunks,
    expected: bool,
) -> None:
    """A moved line, an unrelated hunk or an unknown range proves nothing.

    Args:
        line: The record's line.
        hunks: The diff from the record's head to this one.
        expected: Whether the anchor changed.
    """
    assert_that(anchor_changed(line=line, hunks=hunks)).is_equal_to(
        expected,
    )


def _context(*, repo: Path, checkout: ReviewCheckout, pr: bool = True) -> ReviewContext:
    """A context at the repository's head.

    Args:
        repo: The repository.
        checkout: What the tree on disk holds.
        pr: Whether the run reviews a pull request.

    Returns:
        The context.
    """
    return ReviewContext(
        base_ref="",
        head_ref=git(repo, "rev-parse", "HEAD"),
        changed_files=[],
        unified_diff="",
        repo_root=str(repo),
        checkout=checkout,
        pr_metadata=(
            PRMetadata(title="t", body="", number=1, repo="o/r") if pr else None
        ),
    )


def test_changed_anchors_lists_only_records_whose_line_changed(
    tmp_path: Path,
) -> None:
    """Of three records on one file, only the edited line is evidenced.

    Args:
        tmp_path: Pytest temp dir.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "a.py").write_text(lines(300, label="case"))
    first = commit(repo, "first")
    rows = (repo / "a.py").read_text().splitlines(keepends=True)
    rows[80] = "fixed_81 = 81\n"
    rows.insert(10, "inserted = 0\n")
    (repo / "a.py").write_text("".join(rows))
    head = commit(repo, "edit line 81, insert above line 11")
    edited = _record(line=81, line_sha=first)
    moved = replace(edited, ordinal=2, line=150)
    current = replace(edited, ordinal=3, line_sha=head)

    evidence = changed_anchors(
        prior=ReviewState(findings=(edited, moved, current), head_sha=first),
        context=_context(repo=repo, checkout=ReviewCheckout.HEAD),
        repo_root=str(repo),
    )

    assert_that(evidence).is_equal_to((edited.key,))


@pytest.mark.parametrize(
    ("checkout", "pr", "expected"),
    [
        pytest.param(ReviewCheckout.NONE, True, (), id="no-tree"),
        pytest.param(ReviewCheckout.HEAD, False, None, id="not-a-pull-request"),
    ],
)
def test_changed_anchors_without_a_comparison(
    tmp_path: Path,
    checkout: ReviewCheckout,
    pr: bool,
    expected: tuple[str, ...] | None,
) -> None:
    """No tree proves nothing; a non-PR run keeps resolve-on-absence.

    Args:
        tmp_path: Pytest temp dir.
        checkout: What the tree on disk holds.
        pr: Whether the run reviews a pull request.
        expected: The evidence returned.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "a.py").write_text(lines(5, label="case"))
    commit(repo, "first")

    evidence = changed_anchors(
        prior=ReviewState(findings=(_record(line_sha=_NEXT),), head_sha=_NEXT),
        context=_context(repo=repo, checkout=checkout, pr=pr),
        repo_root=str(repo),
    )

    assert_that(evidence).is_equal_to(expected)


def _edit_row(repo: Path, *, index: int, row: str) -> str:
    """Replace one row of ``a.py`` and commit.

    Args:
        repo: The repository.
        index: Zero-based row index.
        row: The new row.

    Returns:
        The new commit.
    """
    rows = (repo / "a.py").read_text().splitlines(keepends=True)
    rows[index] = row
    (repo / "a.py").write_text("".join(rows))
    return commit(repo, f"edit row {index}")


@pytest.mark.parametrize(
    ("prior_head", "expected_changed"),
    [
        pytest.param("", False, id="no-prior-head"),
        pytest.param("head", False, id="rerun-at-the-prior-head"),
        pytest.param("seen", False, id="edit-the-prior-round-saw"),
        pytest.param("fresh", True, id="edit-after-the-prior-round"),
    ],
)
def test_only_an_edit_since_the_prior_round_is_evidence(
    tmp_path: Path,
    prior_head: str,
    expected_changed: bool,
) -> None:
    """X sits in an older head's coordinates; only a fresh edit counts.

    ``first`` reports X at line 81. The previous round reviewed ``seen``
    and carried X at ``first`` without placing it. In ``fresh`` ``seen``
    touched only line 11 and the round's head edits line 81; otherwise
    ``seen`` already edited line 81 and the head edits it again.

    Args:
        tmp_path: Pytest temp dir.
        prior_head: Which commit the previous round reviewed.
        expected_changed: Whether X is evidenced at the head.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "a.py").write_text(lines(300, label="case"))
    first = commit(repo, "first")
    if prior_head == "fresh":
        seen = _edit_row(repo, index=10, row="unrelated_11 = 11\n")
    else:
        seen = _edit_row(repo, index=80, row="still_81 = 81\n")
    head = _edit_row(repo, index=80, row="fixed_81 = 81\n")
    record = _record(line_sha=first)
    prior_sha = {"": "", "head": head}.get(prior_head, seen)

    evidence = changed_anchors(
        prior=ReviewState(findings=(record,), head_sha=prior_sha),
        context=_context(repo=repo, checkout=ReviewCheckout.HEAD),
        repo_root=str(repo),
    )

    assert_that(evidence).is_equal_to((record.key,) if expected_changed else ())


@pytest.mark.parametrize(
    ("evidence", "outcome"),
    [
        pytest.param((), FindingMatchOutcome.CARRIED, id="no-evidence"),
        pytest.param(("other",), FindingMatchOutcome.CARRIED, id="other-anchor"),
        pytest.param(None, FindingMatchOutcome.RESOLVED, id="not-compared"),
    ],
)
def test_the_matcher_resolves_silence_only_on_evidence(
    evidence: tuple[str, ...] | None,
    outcome: FindingMatchOutcome,
) -> None:
    """An unreported in-place record without evidence is carried unverified.

    Args:
        evidence: The round's anchor evidence.
        outcome: What becomes of the record.
    """
    record = _record()

    match = match_findings(
        previous=ReviewState(findings=(record,)),
        findings=(),
        round_number=2,
        head_sha=_NEXT,
        reviewed_paths=frozenset({"a.py"}),
        relocations=placements(relocations=None, verdicts=(), changed_anchors=evidence),
    )

    assert_that(match.outcomes[record.key]).is_equal_to(outcome)
    (kept,) = match.records
    expected_status = (
        FindingStatus.OPEN
        if outcome is FindingMatchOutcome.CARRIED
        else FindingStatus.RESOLVED
    )
    assert_that(kept.status).is_equal_to(expected_status)
    assert_that(kept.unverified).is_equal_to(outcome is FindingMatchOutcome.CARRIED)


def test_the_matcher_resolves_a_changed_anchor() -> None:
    """A listed anchor resolves, stamped with this head."""
    record = _record()

    match = match_findings(
        previous=ReviewState(findings=(record,)),
        findings=(),
        round_number=2,
        head_sha=_NEXT,
        reviewed_paths=frozenset({"a.py"}),
        relocations=placements(
            relocations=None,
            verdicts=(),
            changed_anchors=(record.key,),
        ),
    )

    (closed,) = match.resolved
    assert_that(closed.key).is_equal_to(record.key)
    assert_that(closed.resolved_sha).is_equal_to(_NEXT)
    assert_that(match.carried).is_empty()


def test_a_fixed_verdict_still_resolves_without_anchor_evidence() -> None:
    """The provider's "fixed" answer is evidence of its own (#3466)."""
    record = _record()

    match = match_findings(
        previous=ReviewState(findings=(record,)),
        findings=(),
        round_number=2,
        head_sha=_NEXT,
        reviewed_paths=frozenset({"a.py"}),
        departed_paths=frozenset({"a.py"}),
        relocations=placements(
            relocations=None,
            verdicts=((record.key, "fixed", "", 0, ""),),
            changed_anchors=(),
        ),
    )

    assert_that([item.key for item in match.resolved]).is_equal_to([record.key])
