"""State adapters between a review round and the persisted sticky state.

The reviewed-path set a matcher should trust, the inline comment ids stamped
onto the records about to be persisted, and the parser that reads a blob left
behind on an older sticky comment. Building the run record itself lives in
:mod:`lintro.ai.review.run_record_factory`, next to the model it builds.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace

from lintro.ai.review.enums.finding_status import FindingStatus
from lintro.ai.review.finding_matcher import match_findings
from lintro.ai.review.models.finding_record import FindingRecord
from lintro.ai.review.models.review_result import ReviewResult
from lintro.ai.review.models.review_state import ReviewState
from lintro.ai.review.moved_candidates import placements
from lintro.ai.review.no_changes import has_no_changes_header
from lintro.ai.review.review_state_codec import decode_state


def matcher_reviewed_paths(*, result: ReviewResult) -> frozenset[str] | None:
    """Return the reviewed-path set the matcher should use.

    An empty ``metadata.reviewed_paths`` on a resume-aware result
    (``coverage`` is set) is a true empty set — including a zero-call
    carried round — so unread findings stay open. Fixture results and
    reviews that predate the coverage field still treat the empty tuple
    as unspecified (``None``) so disappeared findings can resolve.

    Args:
        result: Current review result.

    Returns:
        Paths the provider read, or ``None`` when the field is unspecified.
    """
    if result.metadata.reviewed_paths:
        return frozenset(result.metadata.reviewed_paths)
    if result.coverage is not None:
        return frozenset()
    return None


def matcher_reviewed_ranges(
    *,
    result: ReviewResult,
) -> dict[str, tuple[tuple[int, int], ...]] | None:
    """Return the per-file line ranges a delta round read (#2627).

    Args:
        result: Current review result.

    Returns:
        ``{path: ((start, end), ...)}`` for the files the round narrowed, or
        ``None`` on a full round so the matcher resolves as before.
    """
    return ranges_by_path(reviewed_ranges=result.metadata.reviewed_ranges)


def matcher_relocations(
    *,
    result: ReviewResult,
) -> Mapping[str, tuple[str, int, str]] | None:
    """Return where the round placed each prior open finding (#3403, #3413).

    Args:
        result: Current review result.

    Returns:
        ``{key: (path, line, line_sha)}`` carrying the round's moved-finding
        verdicts (#3466) and anchor evidence (#3836), or ``None`` when the
        round mapped, verified and compared nothing.
    """
    return placements(
        relocations=relocations_by_key(
            relocations=result.metadata.relocated_findings,
        ),
        verdicts=result.metadata.moved_verdicts,
        changed_anchors=result.metadata.changed_anchors,
    )


def relocations_by_key(
    *,
    relocations: Sequence[tuple[str, str, int, str]],
) -> dict[str, tuple[str, int, str]] | None:
    """Key ``(key, path, line, line_sha)`` relocations for the matcher.

    Args:
        relocations: The quadruples the round recorded.

    Returns:
        ``{key: (path, line, line_sha)}``, or ``None`` when there are none.
    """
    if not relocations:
        return None
    return {key: (path, line, sha) for key, path, line, sha in relocations}


def ranges_by_path(
    *,
    reviewed_ranges: Sequence[tuple[str, int, int]],
) -> dict[str, tuple[tuple[int, int], ...]] | None:
    """Group ``(path, start, end)`` triples into the matcher's mapping.

    Args:
        reviewed_ranges: The triples a delta round recorded.

    Returns:
        ``{path: ((start, end), ...)}``, or ``None`` when there are none (a
        full round), so the matcher resolves as before.
    """
    if not reviewed_ranges:
        return None
    ranges: dict[str, list[tuple[int, int]]] = {}
    for path, start, end in reviewed_ranges:
        ranges.setdefault(path, []).append((start, end))
    return {path: tuple(items) for path, items in ranges.items()}


def stamp_finding_ids(
    *,
    result: ReviewResult,
    prior_state: ReviewState | None,
    head_sha: str,
    departed_paths: frozenset[str] | None = None,
) -> ReviewResult:
    """Set each finding's ``finding_id`` from the match against prior state.

    Matching is pure over ``(prior_state, findings)``, so this yields the very
    keys the state store, the sticky rows and the inline-thread markers use —
    never a recomputation from line order, which would disagree for two
    same-fingerprint findings that swapped lines (#2627).

    Args:
        result: The round's result after the posting policy ran.
        prior_state: Prior rounds, or ``None``.
        head_sha: The head under review.
        departed_paths: Paths that left the diff.

    Returns:
        The result with ``finding_id`` set on every finding and
        ``open_record_severities`` set from the same match, so the JSON
        verdict and the exit code count the open records the sticky counts,
        including the ones this round carried without re-reporting (#3836).
    """
    match = match_findings(
        previous=prior_state,
        findings=result.findings,
        round_number=(prior_state or ReviewState()).next_round,
        head_sha=head_sha,
        reviewed_paths=matcher_reviewed_paths(result=result),
        departed_paths=departed_paths,
        reviewed_ranges=matcher_reviewed_ranges(result=result),
        relocations=matcher_relocations(result=result),
    )
    return replace(
        result,
        findings=tuple(
            replace(finding, finding_id=key)
            for finding, key in zip(result.findings, match.finding_ids, strict=True)
        ),
        open_record_severities=tuple(
            record.severity
            for record in match.records
            if record.status is FindingStatus.OPEN and not record.is_question
        ),
    )


def stamp_comment_ids(
    *,
    records: tuple[FindingRecord, ...],
    comment_ids: Mapping[str, int] | None,
) -> tuple[FindingRecord, ...]:
    """Attach captured inline comment ids to the records about to be persisted.

    Args:
        records: Records produced by this round's matching.
        comment_ids: Finding key to inline comment id, or ``None`` when no ids
            were captured.

    Returns:
        The records, each carrying its comment id when one is known. A record
        keeps the id it already had when the capture found none, so a failed
        listing never erases the anchor a later round edits.
    """
    if not comment_ids:
        return records
    return tuple(
        (
            replace(record, inline_comment_id=comment_ids[record.key])
            if record.key in comment_ids
            else record
        )
        for record in records
    )


def parse_sticky_state(*, body: str) -> ReviewState:
    """Decode the review state left behind in a sticky comment's state block.

    A missing, malformed, v1, or unknown-version blob yields an empty state
    rather than raising (#2305): a pre-v2 comment is treated as absent and the
    round starts a fresh history. The notice of a skipped first round is
    read as no state before any decoding: no review ran, and the skipped
    paths it lists come from the pull request (#3785).

    Args:
        body: Existing sticky comment body.

    Returns:
        The decoded review state.
    """
    if has_no_changes_header(body):
        return ReviewState()
    return decode_state(body=body)
