"""Assign complete groups to the existing review workers on demand (#3903)."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import replace
from threading import Event
from typing import TYPE_CHECKING

from lintro.ai.review.chunk_pass import review_chunk_with_progress
from lintro.ai.review.chunker.packing import pack_review_groups
from lintro.ai.review.interrupt import sigterm_timeout_error
from lintro.ai.review.merge import ChunkReviewPartial
from lintro.ai.review.models.review_chunk import PackedReviewChunk, ReviewChunk
from lintro.ai.review.progress import StepTrackingProgress
from lintro.ai.review.repo_context import RepoContextSource
from lintro.ai.review.shared_request import RetryGroupsError

if TYPE_CHECKING:
    from lintro.ai.review.progress import ReviewProgressCallback
    from lintro.ai.review.session import ChunkRunPlan


class _PlanningReader(RepoContextSource):
    """Stop between head reads, sharing the request cache including misses."""

    def __init__(self, source: RepoContextSource, closed: Event) -> None:
        """Share the run's source and its cancellation signal."""
        super().__init__(reader=source.reader, cache=source.cache)
        self.closed = closed

    def read(self, path: str) -> str | None:
        """Allow the current read to finish without starting another."""
        if self.closed.is_set():
            raise sigterm_timeout_error()
        return super().read(path)


class GroupQueue:
    """Claim the next request while holding one provider slot.

    Preparation runs off the event loop so a signal can stop further reads.
    One worker advances the iterator at a time. Surplus workers return no
    result, so the existing collector still has a fixed number of tasks.
    """

    def __init__(self, groups: list[ReviewChunk], plan: ChunkRunPlan) -> None:
        """Leave the original groups and their coverage identity intact."""
        self.closed = Event()
        self._lock = asyncio.Lock()
        self._plan = plan
        self._retry: deque[tuple[int, ReviewChunk]] = deque()
        self._started: set[int] = set()
        # Keep attempt usage separate until the first retry finishes. A stop
        # may charge a request, but cannot credit a single file for it.
        self.pending: dict[int, ChunkReviewPartial] = {}
        self.retried: dict[int, ReviewChunk] = {}
        self._active = 0
        self._changed = asyncio.Event()
        self._cursor = 0
        self._total = len(groups)
        source = plan.repo_context
        if source is not None:
            plan = replace(plan, repo_context=_PlanningReader(source, self.closed))
        self._requests = pack_review_groups(groups=groups, plan=plan)

    async def review(self, start: int, chunk: ReviewChunk) -> ChunkReviewPartial:
        """On a shared limit, retry the first group here and release its siblings."""
        try:
            partial = await self._run(start, chunk)
        except RetryGroupsError as exc:
            if not isinstance(chunk, PackedReviewChunk):
                raise
            self.retried[start] = chunk.groups[0]
            self.pending[start] = exc.spent
            self._finish(chunk, start, retry=True)
            if self._plan.stop is not None and self._plan.stop.is_set():
                raise sigterm_timeout_error() from exc
            first = await self._run(start, chunk.groups[0])
            return _add_attempt_usage(first=first, spent=self.pending.pop(start))
        if isinstance(chunk, PackedReviewChunk):
            self._finish(chunk, start, retry=False)
        return partial

    async def _run(self, start: int, chunk: ReviewChunk) -> ChunkReviewPartial:
        """Apply the original progress and recovery rules to each group."""
        progress = GroupProgress(self._plan.progress, chunk, self._started)
        return await review_chunk_with_progress(
            chunk_index=start,
            chunk=chunk,
            total_chunks=self._total,
            plan=replace(self._plan, progress=progress),
        )

    def _finish(self, chunk: PackedReviewChunk, start: int, *, retry: bool) -> None:
        """Release standby workers or give them the remaining original groups."""
        if retry:
            self._retry.extend(enumerate(chunk.groups[1:], start + 1))
        self._active -= 1
        self._changed.set()

    async def claim(self) -> tuple[int, ReviewChunk] | None:
        """Return the index of the first member and its request, if any."""
        async with self._lock:
            # Each shared request reserves one worker per original group.
            # Keep surplus workers available until no request can fall back.
            while self._cursor == self._total and self._active and not self._retry:
                self._changed.clear()
                await self._changed.wait()
            if self.closed.is_set() or (
                self._cursor == self._total and not self._retry
            ):
                return None
            self._plan.budget.check()
            stop = self._plan.stop
            if stop is not None and stop.is_set():
                raise sigterm_timeout_error()
            if self._retry:
                return self._retry.popleft()
            pending = asyncio.create_task(asyncio.to_thread(next, self._requests, None))
            try:
                chunk = await asyncio.shield(pending)
            except asyncio.CancelledError:
                self.closed.set()
                await asyncio.gather(pending, return_exceptions=True)
                raise
            if chunk is None or self.closed.is_set():
                return None
            if stop is not None and stop.is_set():
                raise sigterm_timeout_error()
            start = self._cursor
            if isinstance(chunk, PackedReviewChunk):
                self._active += 1
                self._cursor += len(chunk.groups)
            else:
                self._cursor += 1
            return start, chunk


class GroupProgress(StepTrackingProgress):
    """Report one start, step and completion per original group."""

    def __init__(
        self,
        inner: ReviewProgressCallback,
        chunk: ReviewChunk,
        started: set[int],
    ) -> None:
        """Keep the request's original group boundaries for callbacks."""
        super().__init__(inner)
        self._started = started
        self._groups = (
            chunk.groups if isinstance(chunk, PackedReviewChunk) else (chunk,)
        )

    def on_chunk_start(self, *, chunk_index: int, files: list[str]) -> None:
        """Name the files of each group separately."""
        for index, group in enumerate(self._groups, chunk_index):
            if index not in self._started:
                self._started.add(index)
                super().on_chunk_start(chunk_index=index, files=list(group.files))

    def on_step(self, *, chunk_index: int, step: str) -> None:
        """Apply the shared review step to every group."""
        for index in range(chunk_index, chunk_index + len(self._groups)):
            super().on_step(chunk_index=index, step=step)

    def on_chunk_done(self, *, chunk_index: int) -> None:
        """Advance the original progress counter once per group."""
        for index in range(chunk_index, chunk_index + len(self._groups)):
            super().on_chunk_done(chunk_index=index)


def _add_attempt_usage(
    *,
    first: ChunkReviewPartial,
    spent: ChunkReviewPartial,
) -> ChunkReviewPartial:
    """Include the shared attempt exactly once when its first group finishes."""
    turns = [n for n in (first.turns, spent.turns) if n is not None]
    return replace(
        first,
        input_tokens=first.input_tokens + spent.input_tokens,
        output_tokens=first.output_tokens + spent.output_tokens,
        cost_estimate=first.cost_estimate + spent.cost_estimate,
        provider_seconds=first.provider_seconds + spent.provider_seconds,
        context_tokens=first.context_tokens + spent.context_tokens,
        turns=sum(turns) if turns else None,
    )
