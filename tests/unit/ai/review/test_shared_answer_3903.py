"""Whole-group coverage when several review groups could share a request."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.ai.budget import CostBudget
from lintro.ai.config import AIConfig
from lintro.ai.enums import AITransport
from lintro.ai.exceptions import AIProviderError
from lintro.ai.providers.cursor.provider import CursorProvider
from lintro.ai.providers.cursor.sdk_transport import CursorSdkUsage
from lintro.ai.providers.response import AIResponse
from lintro.ai.review.chunk_runner import review_all_chunks
from lintro.ai.review.enums.coverage_degradation_reason import CoverageDegradationReason
from lintro.ai.review.orchestrator import run_review
from lintro.ai.review.session import ReviewSessionOptions
from tests.unit.ai.conftest import MockAIProvider
from tests.unit.ai.providers.cli_replay import _parse
from tests.unit.ai.review.test_review_group_queue_3903 import _answer
from tests.unit.ai.review.test_review_packing_3903 import _TARGET, _context, _plans
from tests.unit.ai.review.test_turn_limit_one_file_2731 import _limit

_CALL = "lintro.ai.review.provider_call.call_ai"


@pytest.mark.parametrize("transport", [AITransport.API, AITransport.CLI])
@pytest.mark.parametrize(
    "bad",
    [
        '{"findings": [{"file": "cut',
        "Plain prose",
        '{"findings":[{}]}',
        'Example {"findings": []} then {"findings": [',
    ],
    ids=["cut", "prose", "missing-location", "embedded"],
)
async def test_bad_shared_answer_cannot_cover_unseen_findings(
    transport: AITransport,
    bad: str,
) -> None:
    """A clipped response should leave all 24 individual findings recoverable."""
    context = _context(1)
    plan, inputs = _plans(context, transport=transport)

    def answer(*, user_prompt: str, **_kwargs: object) -> AIResponse:
        """Only individual files get a complete response."""
        paths = re.findall(r"diff --git a/\S+ b/(\S+)", user_prompt)
        if len(paths) != 1:
            return replace(_answer(), content=bad, input_tokens=17)
        findings = [
            {
                "file": paths[0],
                "line": 1,
                "severity": "P2",
                "title": f"Defect {i}",
                "description": "Unexpected value",
            }
            for i in range(2)
        ]
        return replace(_answer(), content=json.dumps({"findings": findings}))

    with patch(_CALL, side_effect=answer):
        rows = await review_all_chunks(
            chunks=plan.chunks,
            plan=inputs,
            pack_groups=True,
        )
    assert_that([f.file for row in rows for f in row.findings]).is_equal_to(
        [p for p in plan.resume.queue for _ in range(2)],
    )
    assert_that(sum(row.input_tokens for row in rows)).is_equal_to(137)
    assert_that([d for row in rows for d in row.coverage_degradations]).is_empty()


async def test_failed_sweep_only_invalidates_one_group() -> None:
    """Depth three must be able to retry just the group whose sweep failed."""
    plan, inputs = _plans(_context(1), transport=AITransport.CLI)
    with patch(_CALL, side_effect=[_answer(), _limit(), *[_answer()] * 22]):
        rows = await review_all_chunks(
            chunks=plan.chunks,
            plan=replace(inputs, depth=3, max_parallel_calls=1),
            pack_groups=True,
        )
    (failure,) = [d for row in rows for d in row.coverage_degradations]
    assert_that(failure.reason).is_equal_to(
        CoverageDegradationReason.ADVERSARIAL_SWEEP_FAILED,
    )
    assert_that(failure.paths).is_equal_to(tuple(plan.chunks[0].files))
    assert_that([p for row in rows for p in row.files]).is_equal_to(
        list(plan.resume.queue),
    )


@pytest.mark.generated_questions
@pytest.mark.parametrize("questions", [False, True], ids=["rubric", "questions"])
@pytest.mark.parametrize("timeout", [False, True], ids=["cap", "timeout"])
def test_stopped_attempt_records_usage_without_crediting_files(
    timeout: bool,
    questions: bool,
) -> None:
    """Bill only completed calls whether or not a question pass precedes review."""
    context = _context(1)
    options = ReviewSessionOptions(
        provider=MockAIProvider(),
        ai_config=AIConfig(
            transport=AITransport.CLI,
            review_generated_questions=questions,
            review_chunk_diff_tokens=_TARGET,
            review_context_tokens=0,
            max_parallel_calls=1,
            max_cost_usd=0.6,
            cli_max_diff_bytes=10000,
        ),
        checklist_items=[],
        checklist_text="",
        classifications=[],
        enforce_cost_cap=True,
    )

    def answer(
        *,
        user_prompt: str,
        budget: CostBudget,
        **_kwargs: object,
    ) -> AIResponse:
        """Spend the rest of the cap on the shared request or stop at timeout."""
        if "generated_questions" in user_prompt:
            budget.record(0.1)
            return replace(
                _answer(),
                content='{"generated_questions": [{"question": "Is the value valid?"}]}',
                cost_estimate=0.1,
            )
        assert_that(user_prompt.count("diff --git ")).is_greater_than(1)
        if timeout:
            raise AIProviderError("request timed out after 60s")
        cost = 0.5 if questions else 0.6
        budget.record(cost)
        return replace(
            _answer(),
            content='{"findings": [',
            input_tokens=1000,
            output_tokens=5,
            cost_estimate=cost,
        )

    with patch(_CALL, side_effect=answer):
        result = run_review(context, options=options)
    meta = result.metadata
    assert_that(meta.partial).is_true()
    assert_that(meta.files_reviewed).is_zero()
    assert_that(meta.chunks_reviewed).is_zero()
    prompt, completion, spend = (10, 1, 0.1) if questions else (0, 0, 0.0)
    assert_that(meta.token_usage["prompt"]).is_equal_to(
        prompt if timeout else prompt + 1000,
    )
    assert_that(meta.token_usage["completion"]).is_equal_to(
        completion if timeout else completion + 5,
    )
    assert_that(meta.cost_estimate_usd).is_equal_to(spend if timeout else 0.6)


@pytest.mark.parametrize("cli", ["claude", "codex", "cursor"])
@pytest.mark.parametrize(
    ("text", "requests"),
    [
        ('{"findings": []}', 2),
        ('{"findings": [], "flagged_files": null}', 2),
        ('```json\n{"findings": []}\n```', 2),
        ('Example {"findings": []}\nFinal: {"findings": [', 13),
        ('```json\n{"findings": []}\n```\nFinal: {"findings": [', 13),
        ('The first file divides by zero. {"findings": []}', 13),
    ],
    ids=["whole", "null-flags", "fenced", "cut", "fenced-cut", "prose"],
)
async def test_cli_shared_answer_requires_whole_json(
    cli: str,
    text: str,
    requests: int,
) -> None:
    """Only whole answers cover multiple groups, even with high CLI usage."""
    plan, inputs = _plans(_context(1), transport=AITransport.CLI)
    response, _ = _parse(
        cli=cli,
        stdout=json.dumps({"type": "result", "result": text}),
        model="m",
    )
    # CLI usage spans tool turns and can exceed the API completion limit.
    tokens = 9000 if requests == 2 else 1
    shared = replace(response, output_tokens=tokens)
    with patch(_CALL, side_effect=[shared, *[_answer()] * 12]):
        rows = await review_all_chunks(
            chunks=plan.chunks,
            plan=inputs,
            pack_groups=True,
        )
    assert_that([p for row in rows for p in row.files]).is_equal_to(
        list(plan.resume.queue),
    )
    assert_that(sum(row.output_tokens for row in rows)).is_equal_to(
        tokens + requests - 1,
    )


@pytest.mark.parametrize("tokens", [4095, 4096, 9000])
async def test_cursor_api_usage_is_not_a_truncation_signal(
    tokens: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cursor states the maximum in its prompt and can return a longer answer."""
    plan, inputs = _plans(_context(1), transport=AITransport.API)
    monkeypatch.setattr("lintro.ai.providers.cursor.provider._has_cursor_sdk", True)
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    provider = CursorProvider(transport=AITransport.API, cursor_trust_workspace=True)

    async def reply(*, message: str, **_kwargs: object) -> CursorSdkUsage:
        """Return a complete result for every file sent to the SDK."""
        paths = re.findall(r"diff --git a/\S+ b/(\S+)", message)
        findings = [
            {
                "file": path,
                "line": 1,
                "severity": "P2",
                "title": f"Defect in {path}",
                "description": "Unexpected value",
            }
            for path in paths
        ]
        return CursorSdkUsage(
            content=json.dumps({"findings": findings}),
            input_tokens=10,
            output_tokens=tokens if len(paths) > 1 else 5,
            served_model=None,
        )

    with patch("lintro.ai.providers.cursor.provider.run_prompt", side_effect=reply):
        rows = await review_all_chunks(
            chunks=plan.chunks,
            plan=replace(inputs, provider=provider),
            pack_groups=True,
        )
    assert_that([len(row.files) for row in rows]).is_equal_to([11, 1])
    assert_that([f.file for row in rows for f in row.findings]).is_equal_to(
        list(plan.resume.queue),
    )
    assert_that(sum(row.output_tokens for row in rows)).is_equal_to(tokens + 5)
