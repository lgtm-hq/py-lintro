"""Combine complete groups only when their original evidence still fits."""

from __future__ import annotations

from typing import TYPE_CHECKING

from lintro.ai.review.group_labels import REL_PACKED
from lintro.ai.review.models.review_chunk import PackedReviewChunk, ReviewChunk
from lintro.ai.review.repo_context import build_repo_context, context_allowance
from lintro.ai.token_budget import estimate_tokens

if TYPE_CHECKING:
    from collections.abc import Iterator

    from lintro.ai.review.session import ChunkRunPlan

_Evidence = set[tuple[str, str]]


def _combine(groups: list[ReviewChunk]) -> PackedReviewChunk:
    """Keep the original groups available for independent retries."""
    if any(g.truncated or g.read_diff is not None or g.read_since for g in groups):
        raise ValueError("Only complete first-review groups can share a request")
    files = [path for group in groups for path in group.files]
    notes = dict.fromkeys(g.metadata_note for g in groups if g.metadata_note)
    return PackedReviewChunk(
        id=groups[0].id,
        files=files,
        diff="".join(group.diff for group in groups),
        relationship=REL_PACKED,
        metadata_note=" ".join(notes) or None,
        groups=tuple(groups),
    )


def _evidence(chunk: ReviewChunk, plan: ChunkRunPlan) -> tuple[_Evidence, int]:
    """Measure the same redacted, windowed context the provider will see."""
    if plan.repo_context is None or not plan.context_budget:
        return set(), 0
    section = build_repo_context(
        chunk=chunk,
        context=plan.context,
        source=plan.repo_context,
        budget_tokens=context_allowance(
            budget=plan.context_budget,
            default_budget=plan.ai_config.review_context_tokens,
            diff_ceiling=plan.diff_ceiling,
            diff=chunk.diff,
        ),
    )
    return {(file.path, file.text) for file in section.files}, section.tokens


def _flush(
    pending: list[ReviewChunk],
    required: dict[str, _Evidence],
    plan: ChunkRunPlan,
) -> list[ReviewChunk]:
    """Keep trying smaller groups if neighbours fall outside the shared budget."""
    if len(pending) < 2:
        return pending
    batch = _combine(pending)
    actual, _ = _evidence(batch, plan)
    if all(required[group.files[0]] <= actual for group in pending):
        return [batch]
    middle = len(pending) // 2
    return [
        *_flush(pending[:middle], required, plan),
        *_flush(pending[middle:], required, plan),
    ]


def pack_review_groups(
    *,
    groups: list[ReviewChunk],
    plan: ChunkRunPlan,
) -> Iterator[ReviewChunk]:
    """Yield requests in queue order without reading the full queue up front.

    Args:
        groups: Whole semantic groups from the first review.
        plan: Shared reader and existing per-request limits.

    Yields:
        ReviewChunk: A combined request or a single original group.
    """
    pending: list[ReviewChunk] = []
    required: dict[str, _Evidence] = {}
    used = extra = 0
    for group in groups:
        size = estimate_tokens(group.diff)
        alone = (
            group.truncated
            or group.read_diff is not None
            or group.read_since
            or size > plan.diff_budget
            or not group.diff.endswith("\n")
        )
        if pending and (alone or used + size > plan.diff_budget):
            yield from _flush(pending, required, plan)
            pending, required = [], {}
            used = extra = 0
        if alone:
            yield group
            continue
        evidence, cost = _evidence(group, plan)
        if pending and extra + cost > plan.context_budget:
            yield from _flush(pending, required, plan)
            pending, required = [], {}
            used = extra = 0
        pending.append(group)
        required[group.files[0]] = evidence
        used += size
        extra += cost
    yield from _flush(pending, required, plan)
