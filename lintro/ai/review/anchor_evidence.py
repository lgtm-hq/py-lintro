"""Positive evidence that a prior finding's anchored code changed (#3836).

A reviewer that does not re-report a finding has not shown the finding is
fixed: a re-read is stochastic, and the same model on the same code can omit
a real defect it reported a round earlier. Treating that silence as a fix
stamped live threads ``✔ Addressed`` on lines nobody touched, on a re-run at
the same head, and on rounds with no tree to compare against.

So silence resolves an in-place finding only when git shows its anchor
changed since the last round: the line it was reported on was edited or
removed between the head the previous round reviewed
(``ReviewState.head_sha``) and this round's head. A finding still in the
coordinates of an older head (``FindingRecord.line_sha``, left there by a
round that did not place it) is first mapped to that previous head. An edit
an earlier round already saw is no fresh evidence, and a line such an edit
took cannot be placed, so the finding is carried. A rerun at the previous
head has no evidence at all. A file-level finding (line ``0``) counts its
whole file as the anchor. Every other open finding no report matched is
carried, open and unverified ("not re-observed"), until such evidence
exists. A line that merely moved (an insertion above it, an unrelated commit
elsewhere) maps to a new line and is no evidence; neither is a range git
cannot compute.

Moved, renamed and deleted files are not judged here: their findings already
wait for the provider's verdict (:mod:`lintro.ai.review.moved_candidates`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from lintro.ai.review.delta_lines import MAX_MAPPED_FINDINGS
from lintro.ai.review.enums.finding_status import FindingStatus
from lintro.ai.review.enums.review_checkout import ReviewCheckout
from lintro.ai.review.git_line_map import Hunks, file_hunks, map_line

if TYPE_CHECKING:
    from lintro.ai.review.models.finding_record import FindingRecord
    from lintro.ai.review.models.review_context import ReviewContext
    from lintro.ai.review.models.review_state import ReviewState

__all__ = ["anchor_changed", "changed_anchors"]


def anchor_changed(*, line: int, hunks: Hunks) -> bool:
    """Tell whether a diff edited or removed an anchor.

    Args:
        line: The anchor's line on the diff's old side; ``0`` or below for a
            file-level anchor.
        hunks: The anchor file's hunks, or ``None`` when git could not
            compute them.

    Returns:
        True only when the hunks are known and cover the line, or, for a
        file-level anchor, when they change the file at all.
    """
    if hunks is None:
        return False
    if line <= 0:
        return bool(hunks)
    return map_line(line=line, hunks=hunks) is None


def _prior_head(*, prior: ReviewState) -> str:
    """Return the head the previous round reviewed.

    Args:
        prior: State of the previous rounds.

    Returns:
        The state's head, else the last finished run's, else ``""``.
    """
    if prior.head_sha:
        return prior.head_sha
    finished = [run for run in prior.runs if not run.coverage.checkpoint]
    return finished[-1].identity.sha if finished else ""


class _HunkCache:
    """One round's file hunks per commit pair, capped at the mapping budget."""

    __slots__ = ("_hunks", "_repo_root")

    def __init__(self, *, repo_root: str) -> None:
        """Start an empty cache.

        Args:
            repo_root: The repository holding the commits.
        """
        self._repo_root = repo_root
        self._hunks: dict[tuple[str, str, str], Hunks] = {}

    def get(self, *, from_sha: str, to_sha: str, path: str) -> Hunks:
        """Return a file's hunks between two commits.

        Args:
            from_sha: The older commit.
            to_sha: The newer commit.
            path: The file, at the same path in both.

        Returns:
            The hunks, or ``None`` when git could not compute them or the
            cache is full: beyond the cap nothing is compared, so nothing is
            proven.
        """
        key = (from_sha, to_sha, path)
        if key not in self._hunks:
            if len(self._hunks) >= MAX_MAPPED_FINDINGS:
                return None
            self._hunks[key] = file_hunks(
                repo_root=self._repo_root,
                from_sha=from_sha,
                to_sha=to_sha,
                old_path=path,
                new_path=path,
            )
        return self._hunks[key]


def _anchor_at(
    *,
    record: FindingRecord,
    prior_head: str,
    cache: _HunkCache,
) -> int | None:
    """Return a record's anchor line in the previous head's coordinates.

    Args:
        record: The prior open record, in its ``line_sha`` coordinates.
        prior_head: The head the previous round reviewed.
        cache: The round's hunk cache.

    Returns:
        The line (``0`` or below stays file-level), or ``None`` when the
        anchor cannot be placed at ``prior_head``: git could not compute the
        range, or an edit since ``line_sha`` already took the line.
    """
    if record.line <= 0 or record.line_sha == prior_head:
        return record.line
    return map_line(
        line=record.line,
        hunks=cache.get(
            from_sha=record.line_sha,
            to_sha=prior_head,
            path=record.file,
        ),
    )


def changed_anchors(
    *,
    prior: ReviewState | None,
    context: ReviewContext,
    repo_root: str,
) -> tuple[str, ...] | None:
    """Return the keys of prior open findings whose anchor changed.

    Args:
        prior: State of the previous rounds, or ``None``.
        context: The collected context (head, checkout, PR metadata).
        repo_root: The repository holding the commits.

    Returns:
        The keys, in record order. Empty when there is no tree, head or
        prior state to compare, or this head is the one the previous round
        reviewed, so no absence resolves (#3836). ``None`` on a run that is
        not a pull request, which has no threads to stamp and keeps
        resolving on absence.
    """
    if context.pr_metadata is None:
        return None
    head_sha = context.head_ref
    if prior is None or not head_sha or context.checkout is ReviewCheckout.NONE:
        return ()
    prior_head = _prior_head(prior=prior)
    if not prior_head or prior_head == head_sha:
        return ()
    cache = _HunkCache(repo_root=repo_root)
    changed: list[str] = []
    for record in prior.findings:
        if (
            record.status is not FindingStatus.OPEN
            or not record.file
            or not record.line_sha
            or record.line_sha == head_sha
        ):
            continue
        line = _anchor_at(record=record, prior_head=prior_head, cache=cache)
        if line is not None and anchor_changed(
            line=line,
            hunks=cache.get(from_sha=prior_head, to_sha=head_sha, path=record.file),
        ):
            changed.append(record.key)
    return tuple(changed)
