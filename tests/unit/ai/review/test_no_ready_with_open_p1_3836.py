"""No ``Ready`` verdict above an open, carried or off-inline P1 (#3836).

An audit of review runs found boards reading ``Ready`` while a P1 defect
claim was still standing: one the confidence gate had routed to the notes
block, one whose inline comment never landed, and one carried open from an
earlier round that the current round did not re-report. Each test below pins
one of those against every surface that states the verdict: the sticky
heading, the JSON and MCP ``readiness_verdict``, and the process exit gate.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from assertpy import assert_that

from lintro.ai.review.enums.finding_kind import FindingKind
from lintro.ai.review.enums.finding_status import FindingStatus
from lintro.ai.review.enums.review_verdict import ReviewVerdict
from lintro.ai.review.finding_matcher import count_blocking_findings, derive_verdict
from lintro.ai.review.lifecycle.state import departed_paths
from lintro.ai.review.models.review_finding import ReviewFinding, Severity
from lintro.ai.review.models.review_result import ReviewResult
from lintro.ai.review.models.review_state import ReviewState
from lintro.ai.review.models.sticky_request import StickyRequest
from lintro.ai.review.output import review_result_to_dict
from lintro.ai.review.posting_policy import (
    PostingPolicy,
    apply_posting_policy,
    note_findings,
)
from lintro.ai.review.sticky import (
    advance_review_state,
    build_sticky_comment,
    stamp_finding_ids,
)
from lintro.ai.review.verdict import derive_readiness_verdict
from lintro.enums.confidence_level import ConfidenceLevel
from tests.unit.ai.review import test_full_round_rename_3413 as harness
from tests.unit.ai.review.scratch_repo_fixtures import commit

_CLASSIFIER_PATH = (
    Path(__file__).resolve().parents[4]
    / "scripts"
    / "ci"
    / "classify_review_outcome.py"
)

_READY_HEADING = "## 🔎 Lintro Review — ✅ Ready"
_BLOCKED_HEADING = "## 🔎 Lintro Review — ⛔ Blocked"


def _finding(**overrides: Any) -> ReviewFinding:
    """Build a review finding.

    Args:
        **overrides: Fields to override on the base finding.

    Returns:
        A high-confidence P1 defect claim unless overridden.
    """
    fields: dict[str, Any] = {
        "severity": Severity.P1,
        "category": "logic-bug",
        "file": "src/app.py",
        "line": 12,
        "title": "Writes past the buffer",
        "description": "The index is never bounded.",
        "cause": "Off by one.",
        "fix": "Compare with >=.",
        "confidence": "high",
    }
    fields.update(overrides)
    return ReviewFinding(**fields)


def _marked(
    *findings: ReviewFinding,
    policy: PostingPolicy | None = None,
) -> tuple[ReviewFinding, ...]:
    """Apply the posting policy the way every surface's entry point does.

    Args:
        *findings: Findings as the model reported them.
        policy: Policy to apply; the default policy when omitted.

    Returns:
        The findings with ``posted_inline`` set.
    """
    return apply_posting_policy(findings=findings, policy=policy or PostingPolicy())


def _sticky(*, result: ReviewResult, prior: ReviewState | None = None) -> str:
    """Render the sticky comment for one round.

    Args:
        result: The round's result.
        prior: State carried into the round.

    Returns:
        The sticky body.
    """
    return build_sticky_comment(
        request=StickyRequest(result=result, prior_state=prior, head_sha="abc123"),
    )


# --- (a) a low-confidence P1 ----------------------------------------------------


@pytest.mark.parametrize(
    "floor",
    [ConfidenceLevel.MEDIUM, ConfidenceLevel.HIGH],
    ids=["floor=medium", "floor=high"],
)
def test_a_low_confidence_p1_is_never_routed_to_notes(floor: ConfidenceLevel) -> None:
    """The confidence floor cannot move a P1 defect claim out of the verdict."""
    marked = _marked(
        _finding(confidence="low"),
        policy=PostingPolicy(inline_min_confidence=floor),
    )

    assert_that([finding.posted_inline for finding in marked]).is_equal_to([True])
    assert_that(note_findings(findings=marked)).is_empty()
    assert_that(derive_readiness_verdict(findings=marked)).is_equal_to(
        ReviewVerdict.BLOCKED,
    )


def test_a_low_confidence_p1_blocks_on_every_surface(
    sample_review_result: ReviewResult,
) -> None:
    """Sticky, JSON verdict, exit gate and the persisted record all agree."""
    result = replace(sample_review_result, findings=_marked(_finding(confidence="low")))

    body = _sticky(result=result)
    state = advance_review_state(
        request=StickyRequest(result=result, prior_state=None, head_sha="abc123"),
    )

    assert_that(body).contains(_BLOCKED_HEADING)
    assert_that(body).does_not_contain(_READY_HEADING)
    assert_that(result.readiness_verdict).is_equal_to(ReviewVerdict.BLOCKED)
    assert_that(review_result_to_dict(result=result)["readiness_verdict"]).is_equal_to(
        "blocked",
    )
    assert_that(result.has_p1_findings).is_true()
    # The record is what keeps the next round, and a converged skip, blocked.
    assert_that(count_blocking_findings(findings=state.findings)).is_equal_to(1)


def test_a_p1_marked_as_a_note_still_blocks(
    sample_review_result: ReviewResult,
) -> None:
    """``posted_inline=False`` is not somewhere a P1 can hide from the verdict."""
    note = _finding(confidence="low", posted_inline=False)
    result = replace(sample_review_result, findings=(note,))

    assert_that(derive_readiness_verdict(findings=(note,))).is_equal_to(
        ReviewVerdict.BLOCKED,
    )
    assert_that(result.readiness_verdict).is_equal_to(ReviewVerdict.BLOCKED)
    assert_that(result.has_p1_findings).is_true()


def test_a_p1_question_still_does_not_block(
    sample_review_result: ReviewResult,
) -> None:
    """A question is a request for information, whatever severity it carries."""
    marked = _marked(_finding(kind=FindingKind.QUESTION))
    result = replace(sample_review_result, findings=marked)

    assert_that([finding.posted_inline for finding in marked]).is_equal_to([False])
    assert_that(result.readiness_verdict).is_equal_to(ReviewVerdict.READY)
    assert_that(result.has_p1_findings).is_false()
    assert_that(_sticky(result=result)).contains(_READY_HEADING)


# --- (b) a P1 whose inline comment never landed ---------------------------------


def test_an_unanchorable_p1_blocks_on_every_surface(
    sample_review_result: ReviewResult,
) -> None:
    """No inline comment reached the PR; the claim is still open."""
    (eligible,) = _marked(_finding(line=9000))
    undelivered = replace(eligible, inline_delivered=False)
    result = replace(sample_review_result, findings=(undelivered,))

    body = _sticky(result=result)

    assert_that(body).contains(_BLOCKED_HEADING)
    assert_that(body).does_not_contain(_READY_HEADING)
    assert_that(result.readiness_verdict).is_equal_to(ReviewVerdict.BLOCKED)
    assert_that(result.has_p1_findings).is_true()


# --- (c) a prior P1 carried across a silent round -------------------------------


def _p1_first_round(tmp_path: Path) -> tuple[Path, str, ReviewState]:
    """Run round one, then make its one open finding a P1.

    Args:
        tmp_path: Pytest temp dir.

    Returns:
        The repository, the base commit and the state after round one.
    """
    repo, base, prior = harness._first_round(tmp_path)
    (x,) = prior.findings
    return repo, base, replace(prior, findings=(replace(x, severity=Severity.P1),))


def _stamped(
    *,
    round_: harness._Round,
    repo: Path,
    base: str,
    prior: ReviewState,
) -> ReviewResult:
    """Stamp the round's result the way the command does before it exits.

    Args:
        round_: The round.
        repo: The repository at the round's head.
        base: The base commit.
        prior: State carried into the round.

    Returns:
        The result the JSON payload and the exit code are read from.
    """
    context = harness._git_context(repo=repo, base=base)
    return stamp_finding_ids(
        result=round_.result,
        prior_state=prior,
        head_sha=context.head_ref,
        departed_paths=departed_paths(context=context),
    )


@pytest.mark.parametrize("force_full", [False, True], ids=["delta", "full"])
def test_a_p1_carried_as_not_re_verified_blocks_on_every_surface(
    tmp_path: Path,
    force_full: bool,
) -> None:
    """Round two reports nothing and nothing changed: the P1 is still open.

    Args:
        tmp_path: Pytest temp dir.
        force_full: ``--full``.
    """
    repo, base, prior = _p1_first_round(tmp_path)

    round_ = harness._round(
        repo=repo,
        base=base,
        prior=prior,
        reported=[],
        force_full=force_full,
    )
    result = _stamped(round_=round_, repo=repo, base=base, prior=prior)

    (carried,) = round_.match.carried
    assert_that(carried.unverified).is_true()
    assert_that(round_.result.findings).is_empty()
    assert_that(round_.sticky).contains(_BLOCKED_HEADING)
    assert_that(round_.sticky).contains("⏸ not re-verified")
    assert_that(round_.sticky).does_not_contain(_READY_HEADING)
    assert_that(result.open_record_severities).is_equal_to((Severity.P1,))
    assert_that(result.readiness_verdict).is_equal_to(ReviewVerdict.BLOCKED)
    assert_that(review_result_to_dict(result=result)["readiness_verdict"]).is_equal_to(
        "blocked",
    )
    assert_that(result.has_p1_findings).is_true()


def test_a_carried_p1_on_an_unread_file_blocks_the_json_verdict(
    sample_review_result: ReviewResult,
) -> None:
    """A round that never re-read the file cannot report it clean either."""
    round_one = replace(sample_review_result, findings=_marked(_finding()))
    prior = advance_review_state(
        request=StickyRequest(result=round_one, prior_state=None, head_sha="abc123"),
    )
    silent = replace(
        sample_review_result,
        findings=(),
        metadata=replace(
            sample_review_result.metadata,
            reviewed_paths=("src/other.py",),
        ),
    )

    result = stamp_finding_ids(result=silent, prior_state=prior, head_sha="def456")

    assert_that(silent.readiness_verdict).is_equal_to(ReviewVerdict.READY)
    assert_that(result.readiness_verdict).is_equal_to(ReviewVerdict.BLOCKED)
    assert_that(result.has_p1_findings).is_true()
    assert_that(_sticky(result=silent, prior=prior)).contains(_BLOCKED_HEADING)


# --- (d) a closed P1 does not block forever -------------------------------------


@pytest.mark.parametrize("force_full", [False, True], ids=["delta", "full"])
def test_a_fixed_p1_allows_ready_again(tmp_path: Path, force_full: bool) -> None:
    """The P1's own line changed and the re-read is silent: it is resolved.

    Args:
        tmp_path: Pytest temp dir.
        force_full: ``--full``.
    """
    repo, base, prior = _p1_first_round(tmp_path)
    rows = (repo / "a.py").read_text().splitlines(keepends=True)
    rows[80] = "fixed_81 = 81\n"
    (repo / "a.py").write_text("".join(rows))
    commit(repo, "fix the P1")

    round_ = harness._round(
        repo=repo,
        base=base,
        prior=prior,
        reported=[],
        force_full=force_full,
    )
    result = _stamped(round_=round_, repo=repo, base=base, prior=prior)

    (kept,) = round_.state.findings
    assert_that(kept.status).is_equal_to(FindingStatus.RESOLVED)
    assert_that(round_.sticky).contains(_READY_HEADING)
    assert_that(result.open_record_severities).is_empty()
    assert_that(result.readiness_verdict).is_equal_to(ReviewVerdict.READY)
    assert_that(result.has_p1_findings).is_false()


def test_a_resolved_p1_record_does_not_block(
    sample_review_result: ReviewResult,
) -> None:
    """A record an earlier round closed is history, not an open claim."""
    round_one = replace(sample_review_result, findings=_marked(_finding()))
    opened = advance_review_state(
        request=StickyRequest(result=round_one, prior_state=None, head_sha="abc123"),
    )
    prior = replace(
        opened,
        findings=tuple(
            replace(record, status=FindingStatus.RESOLVED, resolved_round=2)
            for record in opened.findings
        ),
    )
    clean = replace(sample_review_result, findings=())

    result = stamp_finding_ids(result=clean, prior_state=prior, head_sha="def456")

    assert_that(derive_verdict(findings=prior.findings)).is_equal_to(
        ReviewVerdict.READY,
    )
    assert_that(result.readiness_verdict).is_equal_to(ReviewVerdict.READY)
    assert_that(result.has_p1_findings).is_false()
    assert_that(_sticky(result=clean, prior=prior)).contains(_READY_HEADING)


# --- lower severities keep their notes behaviour --------------------------------


@pytest.mark.parametrize(
    ("severity", "category"),
    [
        (Severity.P2, "logic-bug"),
        (Severity.P3, "logic-bug"),
        (Severity.P3, "code-smell"),
    ],
    ids=["low-p2", "low-p3", "code-smell-nit"],
)
def test_a_low_confidence_p2_or_p3_note_still_allows_ready(
    sample_review_result: ReviewResult,
    severity: Severity,
    category: str,
) -> None:
    """Only a P1 is exempt from the notes routing."""
    marked = _marked(_finding(severity=severity, category=category, confidence="low"))
    result = replace(sample_review_result, findings=marked)

    assert_that([finding.posted_inline for finding in marked]).is_equal_to([False])
    assert_that(result.readiness_verdict).is_equal_to(ReviewVerdict.READY)
    assert_that(result.has_p1_findings).is_false()
    assert_that(_sticky(result=result)).contains(_READY_HEADING)


def test_an_inline_nit_beside_a_note_still_reads_nits_only(
    sample_review_result: ReviewResult,
) -> None:
    """A tracked P3 decides the verdict; the low-confidence P2 beside it cannot."""
    marked = _marked(
        _finding(severity=Severity.P3, line=1, title="Nit"),
        _finding(severity=Severity.P2, line=2, title="Maybe", confidence="low"),
    )
    result = replace(sample_review_result, findings=marked)

    assert_that(result.readiness_verdict).is_equal_to(ReviewVerdict.NITS_ONLY)


def test_a_carried_p2_moves_the_json_verdict_like_the_sticky(
    sample_review_result: ReviewResult,
) -> None:
    """The JSON verdict reads the same open records the board does."""
    round_one = replace(
        sample_review_result,
        findings=_marked(_finding(severity=Severity.P2)),
    )
    prior = advance_review_state(
        request=StickyRequest(result=round_one, prior_state=None, head_sha="abc123"),
    )
    silent = replace(
        sample_review_result,
        findings=(),
        metadata=replace(
            sample_review_result.metadata,
            reviewed_paths=("src/other.py",),
        ),
    )

    result = stamp_finding_ids(result=silent, prior_state=prior, head_sha="def456")

    assert_that(result.readiness_verdict).is_equal_to(ReviewVerdict.CHANGES_REQUESTED)
    assert_that(result.has_p1_findings).is_false()


# --- the CI classifier -----------------------------------------------------------


@pytest.fixture
def classifier() -> ModuleType:
    """Load the CI outcome classifier script as a module.

    Returns:
        The classifier module.
    """
    name = "classify_review_outcome_under_test_3836"
    spec = importlib.util.spec_from_file_location(name, _CLASSIFIER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


@pytest.mark.parametrize(
    ("verdict", "expected"),
    [("blocked", True), ("ready", False), ("changes_requested", False)],
)
def test_the_classifier_reads_a_blocked_verdict_with_no_listed_p1(
    classifier: ModuleType,
    verdict: str,
    expected: bool,
) -> None:
    """A carried P1 is not in ``findings``; the verdict still names it."""
    payload = json.loads(json.dumps({"readiness_verdict": verdict, "findings": []}))

    assert_that(classifier._payload_has_p1_findings(payload)).is_equal_to(expected)
