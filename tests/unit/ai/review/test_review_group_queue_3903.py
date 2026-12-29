"""Exercise the grouped review scheduler and its accounting (#3903)."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.ai.budget import CostBudget
from lintro.ai.config import AIConfig
from lintro.ai.enums import AITransport
from lintro.ai.exceptions import AICostBudgetExceededError, AIProviderError
from lintro.ai.provider_enum import AIProvider
from lintro.ai.providers.response import AIResponse
from lintro.ai.review.chunk_runner import review_all_chunks
from lintro.ai.review.enums.coverage_degradation_reason import CoverageDegradationReason
from lintro.ai.review.exceptions import ReviewExecutionError, completed_chunks_of
from lintro.ai.review.merge import ChunkReviewPartial, count_completed, count_reviewed
from lintro.ai.review.models.review_state import ReviewState
from lintro.ai.review.models.run_coverage import RunCoverage
from lintro.ai.review.models.run_identity import RunIdentity
from lintro.ai.review.models.run_record import RunRecord
from lintro.ai.review.orchestrator import run_review
from lintro.ai.review.session import ReviewSessionOptions
from lintro.ai.review.synthesis_prompt import chunk_summaries
from tests.unit.ai.conftest import MockAIProvider
from tests.unit.ai.review.test_review_packing_3903 import (
    _TARGET,
    _context,
    _plans,
    _requests,
)
from tests.unit.ai.review.test_turn_limit_one_file_2731 import _exhausted, _limit


def _answer() -> AIResponse:
    """Return a successful provider reply without findings."""
    return AIResponse(
        content='{"findings": [], "flagged_files": []}',
        model="m",
        provider=AIProvider.ANTHROPIC,
        input_tokens=10,
        output_tokens=1,
        cost_estimate=0.0,
    )


@pytest.mark.parametrize("workers", [1, 3, 12])
@pytest.mark.parametrize("turns", [True, False], ids=["turns", "output"])
async def test_shared_limit_retries_whole_groups(workers: int, turns: bool) -> None:
    """Recover every group with its tools, preserving the original billed attempt."""
    context = _context(1)
    plan, inputs = _plans(context, transport=AITransport.CLI)
    calls: list[int] = []

    async def answer(
        *,
        user_prompt: str,
        no_tools: bool,
        **_kwargs: object,
    ) -> AIResponse:
        """Only requests containing multiple files exceed this simulated limit."""
        assert_that(no_tools).is_false()
        files = user_prompt.count("diff --git ")
        calls.append(files)
        if files > 1:
            raise _limit() if turns else _exhausted()
        return _answer()

    with patch("lintro.ai.review.provider_call.call_ai", side_effect=answer):
        partials = await review_all_chunks(
            chunks=plan.chunks,
            plan=replace(inputs, max_parallel_calls=workers),
            pack_groups=True,
        )
    assert_that(calls).is_equal_to([11] + [1] * 12)
    assert_that([p for item in partials for p in item.files]).is_equal_to(
        list(plan.resume.queue),
    )
    assert_that([d for item in partials for d in item.coverage_degradations]).is_empty()
    assert_that(sum(p.input_tokens for p in partials)).is_equal_to(
        130 if turns else 120,
    )
    assert_that(sum(p.cost_estimate for p in partials)).is_equal_to(0.1 if turns else 0)


async def test_only_a_group_that_also_exhausts_its_own_turns_is_owed() -> None:
    """A failed shared attempt does not force successful groups to be reread."""
    context = _context(1)
    plan, inputs = _plans(context, transport=AITransport.CLI)
    script = [_limit(), _answer(), _limit(), _limit(), *[_answer()] * 10]
    with patch("lintro.ai.review.provider_call.call_ai", side_effect=script):
        partials = await review_all_chunks(
            chunks=plan.chunks,
            plan=inputs,
            pack_groups=True,
        )
    assert_that(count_reviewed(plan.chunks, partials)).is_equal_to(11)
    assert_that(partials[1].files).is_empty()
    (failure,) = [d for item in partials for d in item.coverage_degradations]
    assert_that(failure.reason).is_equal_to(
        CoverageDegradationReason.TURN_LIMIT_REACHED,
    )
    assert_that(failure.chunk_index).is_equal_to(1)
    assert_that(failure.paths).is_equal_to(tuple(plan.chunks[1].files))


@pytest.mark.parametrize(
    ("force", "checkpoint", "full", "requests"),
    [
        (False, False, False, 2),
        (True, False, False, 12),
        (False, True, False, 12),
        (False, True, True, 2),
        (True, True, True, 12),
    ],
    ids=["fresh", "semantic", "checkpoint", "restart", "semantic-restart"],
)
def test_fresh_reviews_and_full_restarts_can_share_requests(
    force: bool,
    checkpoint: bool,
    full: bool,
    requests: int,
) -> None:
    """Count original groups even when several share a provider response."""
    context = _context(1)
    prior = ReviewState(
        runs=(
            RunRecord(
                identity=RunIdentity(round=1),
                coverage=RunCoverage(checkpoint=True),
            ),
        ),
    )
    options = ReviewSessionOptions(
        provider=MockAIProvider(),
        ai_config=AIConfig(
            review_chunk_diff_tokens=_TARGET,
            review_context_tokens=0,
            max_parallel_calls=3,
        ),
        checklist_items=[],
        checklist_text="",
        classifications=[],
        prior_state=prior if checkpoint else None,
        force_semantic_chunking=force,
        force_full=full,
        enforce_cost_cap=False,
    )
    with patch("lintro.ai.review.provider_call.call_ai", return_value=_answer()):
        result = run_review(context, options=options)
    assert_that(result.metadata.chunks_total).is_equal_to(12)
    assert_that(result.metadata.chunks_reviewed).is_equal_to(12)
    assert_that(result.metadata.files_reviewed).is_equal_to(12)
    assert_that(result.metadata.token_usage["prompt"]).is_equal_to(requests * 10)


@pytest.mark.parametrize("retry", [False, True], ids=["shared", "recovering"])
async def test_cap_preserves_only_the_completed_groups_in_order(retry: bool) -> None:
    """Spending the cap on one request must checkpoint its groups once."""
    context = _context(1)
    plan, inputs = _plans(context)
    first, remaining = _requests(context)
    completed: list[ChunkReviewPartial] = []
    cap = 3 if retry else 1
    budget = CostBudget(max_cost_usd=cap)

    def spend(**_kwargs: object) -> AIResponse:
        """Charge once per attempt, even on a shared limit."""
        budget.record(1)
        if retry and budget.spent == 1:
            raise _limit()
        return _answer()

    with (
        patch("lintro.ai.review.provider_call.call_ai", side_effect=spend),
        pytest.raises(AICostBudgetExceededError),
    ):
        await review_all_chunks(
            chunks=plan.chunks,
            plan=replace(inputs, budget=budget),
            pack_groups=True,
            completed_sink=completed,
        )
    assert_that(budget.spent).is_equal_to(cap)
    expected = first.files[:2] if retry else first.files
    assert_that([p for part in completed for p in part.files]).is_equal_to(expected)
    assert_that(count_reviewed(plan.chunks, completed)).is_equal_to(len(expected))
    assert_that(first.files + remaining.files).is_equal_to(list(plan.resume.queue))


def test_error_after_shared_request_counts_each_completed_group() -> None:
    """A later error must report every completed group to the CI wrapper."""
    options = ReviewSessionOptions(
        provider=MockAIProvider(),
        ai_config=AIConfig(
            review_chunk_diff_tokens=_TARGET,
            review_context_tokens=0,
            max_parallel_calls=1,
        ),
        checklist_items=[],
        checklist_text="",
        classifications=[],
        enforce_cost_cap=False,
    )
    with (
        patch(
            "lintro.ai.review.provider_call.call_ai",
            side_effect=[_answer(), AIProviderError("unavailable")],
        ),
        pytest.raises(ReviewExecutionError) as caught,
    ):
        run_review(_context(1), options=options)
    assert_that(completed_chunks_of(caught.value)).is_equal_to(11)


def test_partial_group_keeps_its_positional_synthesis_label() -> None:
    """Only whole groups supply their own id to the synthesis digest."""
    plan, _ = _plans(_context(1))
    first = replace(plan.chunks[0], id=7, files=["a.py", "b.py"])
    second = replace(plan.chunks[1], id=8, files=["c.py"])
    partial = ChunkReviewPartial(
        findings=(),
        files=("a.py",),
        input_tokens=1,
        output_tokens=1,
        cost_estimate=0.0,
    )
    for files, expected in [(("a.py",), 1), (("a.py", "b.py", "c.py"), 7)]:
        (summary,) = chunk_summaries(
            chunks=[first, second],
            partials=[replace(partial, files=files)],
        )
        assert_that(summary.chunk_id).is_equal_to(expected)


async def test_error_counts_shared_success_and_empty_limit_results() -> None:
    """Finished groups still count for CI even when they earned no coverage."""
    plan, inputs = _plans(_context(1), transport=AITransport.CLI)
    with patch(
        "lintro.ai.review.provider_call.call_ai",
        side_effect=[_answer(), _limit(), _limit()],
    ):
        rows = await review_all_chunks(
            chunks=plan.chunks,
            plan=inputs,
            pack_groups=True,
        )
    assert_that(count_reviewed(plan.chunks, rows)).is_equal_to(11)
    assert_that(count_completed(plan.chunks, rows)).is_equal_to(12)
