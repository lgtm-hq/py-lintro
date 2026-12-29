"""Verification selection follows the posting policy (issue #3698).

The verification pass used to spend its slots on P1s and low-confidence
findings. Low-confidence findings never post inline, so they cannot move the
verdict, while medium- and high-confidence P2s post inline, request changes,
and were never selected. The default mode now verifies every P1, then every
P2 the posting policy will post inline, and only then, while slots remain,
the low-confidence findings. Findings the cap leaves out are named on the
summary and in the run record.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from assertpy import assert_that
from loguru import logger

from lintro.ai.budget import CostBudget
from lintro.ai.config import AIConfig
from lintro.ai.enums import AITransport
from lintro.ai.providers.response import AIResponse
from lintro.ai.review.enums.evidence_style import EvidenceStyle
from lintro.ai.review.enums.finding_kind import FindingKind
from lintro.ai.review.enums.review_verdict import ReviewVerdict
from lintro.ai.review.models.changed_file import ChangedFile
from lintro.ai.review.models.review_context import ReviewContext
from lintro.ai.review.models.review_finding import ReviewFinding, Severity
from lintro.ai.review.models.run_outcome import RunOutcome
from lintro.ai.review.models.run_record import RunRecord
from lintro.ai.review.models.verification_outcome import VerificationSummary
from lintro.ai.review.posting_policy import (
    PostingPolicy,
    apply_posting_policy,
    inline_findings,
)
from lintro.ai.review.repo_context import RepoContextSource
from lintro.ai.review.verdict import derive_readiness_verdict
from lintro.ai.review.verification import (
    MAX_VERIFICATION_FINDINGS,
    VerificationPass,
    VerificationPassRequest,
    rank_for_verification,
    run_verification_pass,
    select_for_verification,
)
from lintro.config.review_config import ReviewConfig, ReviewVerifyMode
from lintro.enums.confidence_level import ConfidenceLevel

pytestmark = pytest.mark.verification

_DIFF = (
    "diff --git a/pkg/api.py b/pkg/api.py\n"
    "--- a/pkg/api.py\n+++ b/pkg/api.py\n"
    "@@ -1,2 +1,2 @@\n-def send(payload):\n+def send(payload, *, retries):\n"
)


def _finding(**overrides: Any) -> ReviewFinding:
    """Build a high-confidence P2 with diff-local evidence.

    Args:
        **overrides: Fields to override on the base finding.

    Returns:
        The constructed finding.
    """
    fields: dict[str, Any] = {
        "severity": Severity.P2,
        "category": "logic-bug",
        "file": "pkg/api.py",
        "line": 2,
        "title": "Retries never applied",
        "description": "The new keyword is ignored.",
        "cause": "It is not read.",
        "fix": "Read it.",
        "confidence": "high",
        "evidence_style": EvidenceStyle.DIFF_LOCAL,
        "evidence_claimed": True,
    }
    fields.update(overrides)
    return ReviewFinding(**fields)


async def _verify(
    *,
    findings: list[ReviewFinding],
    content: str,
    mode: ReviewVerifyMode = ReviewVerifyMode.P1_AND_INLINE_P2,
) -> VerificationPass:
    """Run the pass with the provider call answered by ``content``.

    Args:
        findings: The round's findings.
        content: The verifier's answer.
        mode: Verify mode.

    Returns:
        The pass result.
    """
    response = AIResponse(
        content=content,
        model="m",
        input_tokens=100,
        output_tokens=50,
        cost_estimate=0.01,
        provider="anthropic",
    )
    with patch(
        "lintro.ai.review.provider_call.call_ai",
        AsyncMock(return_value=response),
    ):
        return await run_verification_pass(
            request=VerificationPassRequest(
                context=ReviewContext(
                    base_ref="main",
                    head_ref="feature",
                    changed_files=[
                        ChangedFile(
                            path="pkg/api.py",
                            status="modified",
                            additions=1,
                            deletions=1,
                        ),
                    ],
                    unified_diff=_DIFF,
                    pr_metadata=None,
                ),
                findings=findings,
                repo_source=RepoContextSource(
                    reader=lambda _path: "def send(payload, *, retries):\n    return retries\n",
                ),
                mode=mode,
                provider=MagicMock(),
                ai_config=AIConfig(enabled=True, transport=AITransport.API),
                budget=CostBudget(max_cost_usd=None),
            ),
        )


def _answer(*items: tuple[int, str, str]) -> str:
    """Build a verifier answer.

    Args:
        *items: ``(index, outcome, evidence)`` triples, 1-based.

    Returns:
        JSON text in the schema the pass asks for.
    """
    return json.dumps(
        {
            "verifications": [
                {"index": index, "outcome": outcome, "evidence": evidence}
                for index, outcome, evidence in items
            ],
        },
    )


# --- selection ----------------------------------------------------------------


def test_default_mode_verifies_inline_p2s_before_low_confidence_rows() -> None:
    """The P2s that post inline get slots; low-confidence rows come last."""
    findings = [
        _finding(confidence="low"),
        _finding(confidence="high"),
        _finding(severity=Severity.P3, confidence="low"),
        _finding(confidence="medium"),
    ]

    indices = select_for_verification(
        findings=findings,
        mode=ReviewConfig().verify,
    )

    assert_that(indices[:2]).is_equal_to((3, 1))


def test_selection_order_is_p1_then_inline_p2_then_low_confidence() -> None:
    """P1s lead, then inline P2s medium before high, then low by severity."""
    findings = [
        _finding(severity=Severity.P3, confidence="low"),  # 0
        _finding(confidence="high"),  # 1
        _finding(confidence="low"),  # 2
        _finding(severity=Severity.P1, confidence="low"),  # 3
        _finding(confidence="medium"),  # 4
        _finding(severity=Severity.P3, confidence="high"),  # 5
        _finding(severity=Severity.P1, confidence="high"),  # 6
        _finding(confidence="high"),  # 7
    ]

    indices = select_for_verification(
        findings=findings,
        mode=ReviewVerifyMode.P1_AND_INLINE_P2,
    )

    assert_that(indices).is_equal_to((3, 6, 4, 1, 7, 2, 0))


def test_low_confidence_never_displaces_an_unverified_inline_p2() -> None:
    """With more inline P2s than slots, no low-confidence row is selected."""
    findings = [_finding(confidence="low")] * 3 + [
        _finding(confidence="medium"),
    ] * (MAX_VERIFICATION_FINDINGS + 2)

    ranked = rank_for_verification(
        findings=findings,
        mode=ReviewVerifyMode.P1_AND_INLINE_P2,
    )
    selected = select_for_verification(
        findings=findings,
        mode=ReviewVerifyMode.P1_AND_INLINE_P2,
    )

    assert_that(selected).is_length(MAX_VERIFICATION_FINDINGS)
    assert_that(min(selected)).is_equal_to(3)
    assert_that(ranked[MAX_VERIFICATION_FINDINGS:]).is_equal_to(
        (3 + MAX_VERIFICATION_FINDINGS, 4 + MAX_VERIFICATION_FINDINGS, 0, 1, 2),
    )


def test_p2_the_posting_policy_routes_to_notes_takes_no_inline_slot() -> None:
    """A raised inline floor moves a medium P2 out of the inline band.

    Selection reads the posting policy itself, so a run that posts only
    high-confidence findings inline does not rank its medium P2s ahead of
    anything: they never open a thread.
    """
    findings = [_finding(confidence="medium"), _finding(confidence="high")]

    indices = select_for_verification(
        findings=findings,
        mode=ReviewVerifyMode.P1_AND_INLINE_P2,
        policy=PostingPolicy(inline_min_confidence=ConfidenceLevel.HIGH),
    )

    assert_that(indices).is_equal_to((1,))


def test_lowered_inline_floor_keeps_low_p2s_behind_medium_and_high() -> None:
    """Low P2s that post inline under a ``low`` floor still rank last.

    With ``review_inline_min_confidence: low`` every low P2 passes the
    posting policy. Twelve of them ahead of a medium and a high P2 must not
    fill the cap and cut the two higher-confidence findings.
    """
    findings = [_finding(confidence="low")] * MAX_VERIFICATION_FINDINGS + [
        _finding(confidence="medium"),
        _finding(confidence="high"),
    ]
    medium_index = MAX_VERIFICATION_FINDINGS
    high_index = MAX_VERIFICATION_FINDINGS + 1

    selected = select_for_verification(
        findings=findings,
        mode=ReviewVerifyMode.P1_AND_INLINE_P2,
        policy=PostingPolicy(inline_min_confidence=ConfidenceLevel.LOW),
    )

    assert_that(selected).is_length(MAX_VERIFICATION_FINDINGS)
    assert_that(selected[:2]).is_equal_to((medium_index, high_index))
    assert_that(selected).does_not_contain(MAX_VERIFICATION_FINDINGS - 1)


@pytest.mark.parametrize(
    "inline_floor",
    [ConfidenceLevel.MEDIUM, ConfidenceLevel.LOW],
    ids=["default-floor", "lowered-floor"],
)
def test_p2s_the_evidence_gate_demotes_take_no_inline_slot(
    inline_floor: ConfidenceLevel,
) -> None:
    """An unevidenced code-smell P2 is ranked by its gated outcome.

    The P2 evidence gate runs after verification and turns an unevidenced
    code-smell P2 into a P3 note, so twelve of them must not fill the cap
    ahead of a real high-confidence logic-bug P2. A low-confidence P2 still
    ranks after the logic bug, whatever the inline floor.

    Args:
        inline_floor: The posting policy's inline confidence floor.
    """
    smells = [
        _finding(
            category="code-smell",
            confidence="medium",
            evidence_claimed=False,
        ),
    ] * MAX_VERIFICATION_FINDINGS
    findings = [
        *smells,
        _finding(confidence="low"),
        _finding(category="logic-bug", confidence="high"),
    ]
    low_index = MAX_VERIFICATION_FINDINGS
    logic_bug_index = MAX_VERIFICATION_FINDINGS + 1

    ranked = rank_for_verification(
        findings=findings,
        mode=ReviewVerifyMode.P1_AND_INLINE_P2,
        policy=PostingPolicy(inline_min_confidence=inline_floor),
    )
    selected = select_for_verification(
        findings=findings,
        mode=ReviewVerifyMode.P1_AND_INLINE_P2,
        policy=PostingPolicy(inline_min_confidence=inline_floor),
    )

    assert_that(selected).contains(logic_bug_index)
    assert_that(ranked).is_equal_to((logic_bug_index, low_index))


def test_questions_and_inline_p3s_are_not_selected() -> None:
    """Questions never move the verdict; an inline P3 cannot request changes."""
    findings = [
        _finding(kind=FindingKind.QUESTION, confidence="high"),
        _finding(severity=Severity.P3, confidence="high"),
    ]

    assert_that(
        select_for_verification(
            findings=findings,
            mode=ReviewVerifyMode.P1_AND_INLINE_P2,
        ),
    ).is_empty()


def test_off_and_p1_modes_are_unchanged() -> None:
    """``p1`` still verifies only P1s and ``off`` verifies nothing."""
    findings = [
        _finding(confidence="medium"),
        _finding(confidence="low"),
        _finding(severity=Severity.P1),
    ]

    assert_that(
        select_for_verification(findings=findings, mode=ReviewVerifyMode.P1),
    ).is_equal_to((2,))
    assert_that(
        select_for_verification(findings=findings, mode=ReviewVerifyMode.OFF),
    ).is_empty()


def test_deprecated_mode_selects_like_the_new_default() -> None:
    """Options built directly with the old value still get the fixed order."""
    findings = [_finding(confidence="low"), _finding(confidence="medium")]

    assert_that(
        select_for_verification(
            findings=findings,
            mode=ReviewVerifyMode.P1_AND_LOW_CONFIDENCE,
        ),
    ).is_equal_to((1, 0))


# --- config -------------------------------------------------------------------


def test_verify_defaults_to_p1_and_inline_p2() -> None:
    """The default mode is the one that verifies inline P2s."""
    assert_that(ReviewConfig().verify).is_equal_to(ReviewVerifyMode.P1_AND_INLINE_P2)


def test_deprecated_verify_value_warns_and_aliases_to_the_new_mode() -> None:
    """``p1+low-confidence`` parses, warns, and means ``p1+inline-p2``."""
    messages: list[str] = []
    handler_id = logger.add(
        lambda message: messages.append(str(message)),
        level="WARNING",
    )
    try:
        config = ReviewConfig.model_validate({"verify": "p1+low-confidence"})
    finally:
        logger.remove(handler_id)

    assert_that(config.verify).is_equal_to(ReviewVerifyMode.P1_AND_INLINE_P2)
    assert_that(messages).is_length(1)
    assert_that(messages[0]).contains("p1+low-confidence", "deprecated")


def test_new_verify_value_parses_without_a_warning() -> None:
    """The new spelling is accepted silently."""
    messages: list[str] = []
    handler_id = logger.add(
        lambda message: messages.append(str(message)),
        level="WARNING",
    )
    try:
        config = ReviewConfig.model_validate({"verify": "p1+inline-p2"})
    finally:
        logger.remove(handler_id)

    assert_that(config.verify).is_equal_to(ReviewVerifyMode.P1_AND_INLINE_P2)
    assert_that(messages).is_empty()


# --- outcomes -----------------------------------------------------------------


async def test_refuted_inline_p2_is_not_posted_and_does_not_request_changes() -> None:
    """A refuted medium P2 leaves the inline set and the verdict."""
    findings = [
        _finding(confidence="medium", title="Refuted"),
        _finding(severity=Severity.P3, confidence="high", title="Nit"),
    ]
    policy = PostingPolicy()
    unverified = apply_posting_policy(findings=findings, policy=policy)
    assert_that(derive_readiness_verdict(findings=unverified)).is_equal_to(
        ReviewVerdict.CHANGES_REQUESTED,
    )

    result = await _verify(
        findings=findings,
        content=_answer((1, "refuted", "pkg/api.py:2 retries is read below")),
    )
    posted = apply_posting_policy(findings=result.findings, policy=policy)

    assert_that(result.summary.selected).is_equal_to(1)
    assert_that(result.summary.refuted).is_equal_to(1)
    assert_that([f.title for f in inline_findings(findings=posted)]).is_equal_to(
        ["Nit"],
    )
    assert_that(derive_readiness_verdict(findings=posted)).is_equal_to(
        ReviewVerdict.NITS_ONLY,
    )


async def test_confirmed_inline_p2_is_marked_verified() -> None:
    """A P2 the verifier cannot refute stays and carries the verified mark."""
    result = await _verify(
        findings=[_finding(confidence="high")],
        content=_answer((1, "unrefuted", "")),
    )

    assert_that(result.findings).is_length(1)
    assert_that(result.findings[0].verified).is_true()
    assert_that(result.summary.confirmed).is_equal_to(1)
    assert_that(result.summary.cut).is_empty()


# --- cap ----------------------------------------------------------------------


async def test_cap_names_the_cut_findings_on_the_summary() -> None:
    """Findings past the cap are listed by severity, file and line."""
    findings = [
        _finding(confidence="medium", line=line)
        for line in range(1, MAX_VERIFICATION_FINDINGS + 1)
    ] + [
        _finding(confidence="high", line=90),
        _finding(confidence="low", line=91),
    ]

    result = await _verify(findings=findings, content=_answer())

    assert_that(result.summary.selected).is_equal_to(MAX_VERIFICATION_FINDINGS)
    assert_that(result.summary.cut).is_equal_to(
        ("P2 pkg/api.py:90", "P2 pkg/api.py:91"),
    )
    assert_that(result.summary.to_dict()["cut"]).is_equal_to(
        ["P2 pkg/api.py:90", "P2 pkg/api.py:91"],
    )
    assert_that([f.verified for f in result.findings[-2:]]).is_equal_to(
        [False, False],
    )


async def test_failed_pass_still_names_the_cut_and_verifies_nothing() -> None:
    """An unusable answer keeps every finding unverified; the cut still shows."""
    findings = [
        _finding(confidence="medium", line=line)
        for line in range(1, MAX_VERIFICATION_FINDINGS + 2)
    ]

    result = await _verify(findings=findings, content="not json")

    assert_that(result.summary.failed).is_true()
    assert_that(result.summary.cut).is_equal_to(("P2 pkg/api.py:13",))
    assert_that(result.summary.unselected).is_zero()
    assert_that([f.verified for f in result.findings]).does_not_contain(True)


def test_uncut_summary_serializes_without_a_cut_key() -> None:
    """A round the cap did not touch serializes exactly as before."""
    payload = VerificationSummary(enabled=True, selected=1).to_dict()

    assert_that(payload).does_not_contain_key("cut")


def test_run_record_round_trips_the_cut_findings() -> None:
    """The record persists the cut labels and omits the key when empty."""
    record = RunRecord(
        outcome=RunOutcome(verification_cut=("P2 pkg/api.py:90", "P3 a.py:1")),
    )

    payload = record.to_dict()

    assert_that(payload["verification_cut"]).is_equal_to(
        ["P2 pkg/api.py:90", "P3 a.py:1"],
    )
    assert_that(RunRecord.from_dict(payload).outcome.verification_cut).is_equal_to(
        ("P2 pkg/api.py:90", "P3 a.py:1"),
    )
    assert_that(RunRecord().to_dict()).does_not_contain_key("verification_cut")


@pytest.mark.parametrize("stored", [None, "P2 a.py:1", [1, "", "P2 a.py:1"]])
def test_run_record_parses_a_malformed_cut_list_defensively(stored: object) -> None:
    """A corrupt stored value never raises and keeps only real labels.

    Args:
        stored: The raw ``verification_cut`` value in the state blob.
    """
    parsed = RunRecord.from_dict({"verification_cut": stored}).outcome

    expected = ("P2 a.py:1",) if isinstance(stored, list) else ()
    assert_that(parsed.verification_cut).is_equal_to(expected)
