"""Positive evidence that a prior finding's anchored code changed (#3836).

A reviewer that does not re-report a finding has not shown the finding is
fixed: a re-read is stochastic, and the same model on the same code can omit
a real defect it reported a round earlier. Treating that silence as a fix
stamped live threads ``✔ Addressed`` on lines nobody touched, on a re-run at
the same head, and on rounds with no tree to compare against.

So silence resolves an in-place finding only when git shows its anchor
changed: the line it was reported on was edited or removed between the head
that last placed it (``FindingRecord.line_sha``) and this round's head. A
file-level finding (line ``0``) counts its whole file as the anchor. Every
other open finding no report matched is carried, open and unverified ("not
re-observed"), until such evidence exists. A line that merely moved (an
insertion above it, an unrelated commit elsewhere) maps to a new line and is
no evidence; neither is a range git cannot compute.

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


def anchor_changed(*, record: FindingRecord, hunks: Hunks) -> bool:
    """Tell whether a diff edited or removed a record's anchor.

    Args:
        record: The prior open record, in its ``line_sha`` coordinates.
        hunks: The record file's hunks from ``line_sha`` to this head, or
            ``None`` when git could not compute them.

    Returns:
        True only when the hunks are known and cover the record's line, or,
        for a file-level record (line ``0`` or below), when they change the
        file at all.
    """
    if hunks is None:
        return False
    if record.line <= 0:
        return bool(hunks)
    return map_line(line=record.line, hunks=hunks) is None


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
        prior state to compare, so no absence resolves (#3836). ``None`` on
        a run that is not a pull request, which has no threads to stamp and
        keeps resolving on absence.
    """
    if context.pr_metadata is None:
        return None
    head_sha = context.head_ref
    if prior is None or not head_sha or context.checkout is ReviewCheckout.NONE:
        return ()
    cache: dict[tuple[str, str], Hunks] = {}
    changed: list[str] = []
    for record in prior.findings:
        if (
            record.status is not FindingStatus.OPEN
            or not record.file
            or not record.line_sha
            or record.line_sha == head_sha
        ):
            continue
        key = (record.line_sha, record.file)
        if key not in cache:
            if len(cache) >= MAX_MAPPED_FINDINGS:
                # Beyond the cap nothing is compared, so nothing is proven.
                continue
            cache[key] = file_hunks(
                repo_root=repo_root,
                from_sha=record.line_sha,
                to_sha=head_sha,
                old_path=record.file,
                new_path=record.file,
            )
        if anchor_changed(record=record, hunks=cache[key]):
            changed.append(record.key)
    return tuple(changed)
