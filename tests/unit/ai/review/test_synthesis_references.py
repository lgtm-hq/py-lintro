"""Duplicate references must name visible findings and unique live survivors."""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from unittest.mock import MagicMock, patch

import pytest
from assertpy import assert_that

from lintro.ai.budget import CostBudget
from lintro.ai.config import AIConfig
from lintro.ai.providers.response import AIResponse
from lintro.ai.review.enums.finding_kind import FindingKind
from lintro.ai.review.enums.review_strictness import ReviewStrictness
from lintro.ai.review.models.chunk_summary import ChunkSummary
from lintro.ai.review.models.review_context import ReviewContext
from lintro.ai.review.models.review_finding import ReviewFinding, Severity
from lintro.ai.review.sensitivity import resolve_sensitivity_policy
from lintro.ai.review.synthesis import SynthesisPassRequest, run_synthesis_pass
from lintro.ai.review.synthesis_narrative import DuplicateGroup, apply_duplicate_groups
from lintro.config.review_config import ReviewSynthesisConfig


def _finding(title: str, line: int) -> ReviewFinding:
    """Build a distinct finding at a potentially shared site."""
    return ReviewFinding(
        severity=Severity.P2,
        category="logic-bug",
        file="api.py",
        line=line,
        title=title,
        description="Missing guard",
        cause="Unchecked input",
        fix="Check input",
        confidence="high",
    )


async def _synthesize(
    findings: tuple[ReviewFinding, ...],
    summaries: tuple[ChunkSummary, ...],
    groups: tuple[DuplicateGroup, ...],
    *,
    budget: int = 10_000,
) -> tuple[tuple[ReviewFinding, ...], str]:
    """Run real planning and resolution around a fixed synthesis reply."""
    request = SynthesisPassRequest(
        context=ReviewContext(
            base_ref="main",
            head_ref="feature",
            changed_files=[],
            unified_diff="",
        ),
        summaries=summaries,
        existing_findings=findings,
        provider=MagicMock(),
        ai_config=AIConfig(enabled=True, review=True),
        config=ReviewSynthesisConfig(),
        policy=resolve_sensitivity_policy(strictness=ReviewStrictness.BALANCED),
        budget=CostBudget(max_cost_usd=1.0),
        diff_budget=budget,
    )
    response = AIResponse(
        model="test",
        content=json.dumps(
            {"findings": [], "duplicates": [asdict(group) for group in groups]},
        ),
    )
    with patch("lintro.ai.review.synthesis.call_ai", return_value=response) as call:
        result = await run_synthesis_pass(request=request)
    assert_that(result.outcome.failed).is_false()
    assert_that(result.merged_findings).is_not_none()
    return result.merged_findings or (), call.call_args.kwargs["user_prompt"]


async def test_question_ids_are_skipped_without_renumbering_visible_findings() -> None:
    """Two questions would pass the same-kind guard if their ids resolved."""
    first = _finding("First", 1)
    question = replace(_finding("Why?", 2), kind=FindingKind.QUESTION)
    other = replace(question, line=3, title="When?")
    findings = (first, question, other, _finding("Last", 4))

    kept, prompt = await _synthesize(
        findings,
        (ChunkSummary(chunk_id=1, findings=findings),),
        (DuplicateGroup("F2", ("F3",)), DuplicateGroup("F1", ("F4",))),
    )

    assert_that(prompt).contains("reported: F1 ", "reported: F4 ")
    (
        assert_that(prompt)
        .does_not_contain("reported: F2 ")
        .does_not_contain("reported: F3 ")
    )
    assert_that(kept[1:]).is_equal_to((question, other))
    assert_that([item.title for item in kept[0].merged_duplicates]).is_equal_to(
        ["Last"],
    )


@pytest.mark.parametrize("hidden_ref", ["F2", "api.py:2"])
async def test_trimmed_reference_invalidates_the_whole_group(hidden_ref: str) -> None:
    """A shed chunk cannot participate in a merge, even by location."""
    findings = (
        _finding("First", 1),
        _finding("Long title " * 100, 2),
        _finding("Last", 3),
    )
    kept, prompt = await _synthesize(
        findings,
        (
            ChunkSummary(chunk_id=1, findings=(findings[1],)),
            ChunkSummary(chunk_id=2, findings=(findings[0],)),
            ChunkSummary(chunk_id=3, findings=(findings[2],)),
        ),
        (DuplicateGroup("F1", ("F3", hidden_ref)),),
        budget=120,
    )

    assert_that(prompt).contains("reported: F1 ", "reported: F3 ")
    assert_that(prompt).does_not_contain("reported: F2 ")
    assert_that(kept).is_equal_to(findings)


@pytest.mark.parametrize("budget", [1, 10_000])
async def test_digest_without_ids_cannot_merge_findings(budget: int) -> None:
    """Neither an exhausted budget nor absent summaries grants access to all ids."""
    findings = (_finding("First", 1), _finding("Second", 2))
    summaries = (ChunkSummary(chunk_id=1, findings=findings),) if budget == 1 else ()

    kept, prompt = await _synthesize(
        findings,
        summaries,
        (DuplicateGroup("F1", ("F2",)),),
        budget=budget,
    )

    (
        assert_that(prompt)
        .does_not_contain("reported: F1 ")
        .does_not_contain("reported: F2 ")
    )
    assert_that(kept).is_equal_to(findings)


async def test_unprinted_twin_id_cannot_be_inferred_from_its_merge_key() -> None:
    """A shared key prints the first id twice and never authorizes the twin."""
    first = _finding("First", 1)
    findings = (first, replace(first, severity=Severity.P3), _finding("Other", 2))
    kept, prompt = await _synthesize(
        findings,
        (ChunkSummary(chunk_id=1, findings=findings),),
        (DuplicateGroup("F2", ("F3",)),),
    )

    assert_that(prompt.count("reported: F1 ")).is_equal_to(2)
    assert_that(kept).is_equal_to(findings)


def test_shared_label_and_repeated_ids_resolve_to_one_live_survivor() -> None:
    """Two holders merge, then their shared label follows them to a new root."""
    findings = (
        _finding("First", 1),
        _finding("Second", 1),
        replace(_finding("Root", 3), severity=Severity.P1),
    )
    kept, count = apply_duplicate_groups(
        findings=findings,
        groups=(
            DuplicateGroup("F1", ("F2",)),
            DuplicateGroup("F3", ("api.py:1", "F2", "api.py:1")),
        ),
    )

    assert_that(count).is_equal_to(2)
    assert_that([item.title for item in kept]).is_equal_to(["Root"])
    assert_that([item.title for item in kept[0].merged_duplicates]).is_equal_to(
        ["First", "Second"],
    )
    assert_that([site.label for site in kept[0].all_occurrences]).is_equal_to(
        ["api.py:3", "api.py:1"],
    )


def test_inherited_location_is_ambiguous_until_its_last_two_holders_merge() -> None:
    """An absorbed site still belongs to another survivor until both coalesce."""
    findings = (
        _finding("First", 1),
        _finding("Second", 2),
        _finding("Third", 2),
        _finding("Unrelated", 4),
        _finding("Last", 5),
    )
    kept, count = apply_duplicate_groups(
        findings=findings,
        groups=(
            DuplicateGroup("F1", ("F2",)),
            DuplicateGroup("api.py:2", ("F4",)),
            DuplicateGroup("F1", ("F3",)),
            DuplicateGroup("api.py:2", ("F5",)),
        ),
    )

    assert_that(count).is_equal_to(3)
    assert_that([item.title for item in kept]).is_equal_to(["First", "Unrelated"])
    assert_that([item.title for item in kept[0].merged_duplicates]).is_equal_to(
        ["Second", "Third", "Last"],
    )


@pytest.mark.parametrize(
    "ref",
    ["F0", "F3", "F" + "9" * 5000],
    ids=["zero", "past", "huge"],
)
async def test_out_of_range_id_rejects_the_entire_group(ref: str) -> None:
    """Even an id too large to parse as an integer must fail safely."""
    findings = (_finding("First", 1), _finding("Second", 2))
    kept, _ = await _synthesize(
        findings,
        (ChunkSummary(chunk_id=1, findings=findings),),
        (DuplicateGroup("F1", ("F2", ref)),),
    )

    assert_that(kept).is_equal_to(findings)
