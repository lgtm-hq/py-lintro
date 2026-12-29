"""Incomplete verification must not quietly clear an open review thread (#3904)."""

from __future__ import annotations

import json
from dataclasses import replace
from io import StringIO
from pathlib import Path

import pytest
from assertpy import assert_that
from rich.console import Console

from lintro.ai.providers.response import AIResponse
from lintro.ai.review.display import render_review_terminal
from lintro.ai.review.enums.finding_kind import FindingKind
from lintro.ai.review.enums.finding_status import FindingStatus
from lintro.ai.review.enums.review_verdict import ReviewVerdict
from lintro.ai.review.github_review_body import build_review_body
from lintro.ai.review.models.coverage_counts import CoverageCounts
from lintro.ai.review.models.review_finding import Severity
from lintro.ai.review.models.review_state import ReviewState
from lintro.ai.review.models.sticky_request import StickyRequest
from lintro.ai.review.output import review_result_to_json
from lintro.ai.review.sticky.assembly import build_sticky_comment
from tests.unit.ai.review import test_full_round_rename_3413 as harness
from tests.unit.ai.review.scratch_repo_fixtures import commit

pytestmark = pytest.mark.verification


def _heading(body: str) -> str:
    """Return only the first heading, excluding the verdict rubric.

    Args:
        body: Rendered sticky comment.

    Returns:
        The title containing the actual verdict.
    """
    return next(line for line in body.splitlines() if line.startswith("## "))


def _edit_anchor(repo: Path) -> None:
    """Change the tracked line so the unchanged-line rule cannot hold it open.

    Args:
        repo: Scratch repository.
    """
    path = repo / "a.py"
    lines = path.read_text().splitlines(keepends=True)
    lines[80] = "case_81 = 100\n"
    path.write_text("".join(lines))
    commit(repo, "edit the reported line")


def _refute(index: int, citation: str) -> AIResponse:
    """Answer only the indicated position in the verifier's ranked list.

    Args:
        index: Position of the finding.
        citation: Evidence for the refutation.

    Returns:
        Scripted verifier response.
    """
    answer = {"index": index, "outcome": "refuted", "evidence": citation}
    return replace(
        harness._canned([]),
        content=json.dumps({"verifications": [answer]}),
    )


@pytest.mark.parametrize("severity", [Severity.P1, Severity.P2])
@pytest.mark.parametrize("case", ["timeout", "budget", "invalid", "partial"])
def test_incomplete_verification_keeps_the_thread_open(
    tmp_path: Path,
    case: str,
    severity: Severity,
) -> None:
    """An unanswered claim survives even when its source line changed.

    Args:
        tmp_path: Scratch repository parent.
        case: How verification stopped short.
        severity: Original severity to preserve.
    """
    tracked = {
        **harness._x(file="a.py"),
        "title": "Retry limit ignored",
        "severity": severity.value,
        "failure_scenario": "The caller never gets a second attempt.",
        "evidence_style": "diff_local",
    }
    repo, base, prior = harness._first_round(tmp_path, finding=tracked)
    (original,) = prior.findings
    assert_that(original.severity).is_equal_to(severity)
    _edit_anchor(repo)
    reported = [tracked]
    reply: AIResponse | Exception | None
    if case == "partial":
        # P1 is ranked first. Only the new finding on line 82 gets an answer.
        reported.append(
            {
                **harness._x(file="a.py", line=82),
                "severity": "P2" if severity == Severity.P1 else "P1",
                "failure_scenario": "The counter would be wrong.",
                "evidence_style": "diff_local",
            },
        )
        reply = _refute(2 if severity == Severity.P1 else 1, "a.py:82 sets the counter")
    elif case == "budget":
        reply = None
    elif case == "invalid":
        reply = replace(harness._canned([]), content="invalid")
    else:
        reply = TimeoutError()

    second = harness._round(
        repo=repo,
        base=base,
        prior=prior,
        reported=reported,
        force_full=True,
        verification=reply,
        exhaust_budget=case == "budget",
    )
    assert_that(second.verification_calls).is_equal_to(0 if case == "budget" else 1)
    assert_that(second.resolved_threads).is_empty()
    assert_that(second.counts).is_equal_to((1, 0, 0))
    result = second.result
    (finding,) = result.findings
    assert_that(finding.severity).is_equal_to(severity)
    assert_that(finding.kind).is_equal_to(FindingKind.FINDING)
    assert_that(finding.posted_inline).is_true()
    assert_that(finding.verified).is_false()
    blocked = severity == Severity.P1
    verdict = ReviewVerdict.BLOCKED if blocked else ReviewVerdict.CHANGES_REQUESTED
    assert_that(result.has_p1_findings).is_equal_to(blocked)
    saved = json.loads(review_result_to_json(result=result))
    partial = case == "partial"
    failure = {
        "timeout": "timeout",
        "invalid": "invalid_response",
        "budget": "budget_exhausted",
    }.get(case)
    assert_that(saved["verification"].get("failure_reason")).is_equal_to(failure)
    assert_that(saved["verification"]).contains_entry(
        {"selected": 2 if partial else 1},
        {"refuted": int(partial)},
        {"unanswered": int(partial)},
        {"failed": not partial},
    )
    assert_that(saved["verification"]["input_tokens"] > 0).is_equal_to(
        case in ("invalid", "partial"),
    )
    assert_that(saved["findings_coverage_complete"]).is_true()
    failures = [
        item["detail"]
        for item in saved["coverage_degradations"]
        if item["reason"] == "verification_failed"
    ]
    assert_that(failures).is_equal_to([failure] if failure else [])
    assert_that(saved["readiness_verdict"]).is_equal_to(verdict.value)
    (serialized,) = saved["findings"]
    assert_that(serialized).contains_entry(
        {"verified": False},
        {"severity": severity.value},
        {"posted_inline": True},
        {"finding_id": original.key},
    )
    output = StringIO()
    render_review_terminal(result=result, console=Console(file=output, width=160))
    assert_that(output.getvalue()).contains(original.title, severity.value)
    assert_that(_heading(second.sticky)).contains(
        "Blocked" if blocked else "Changes requested",
    )
    body = build_review_body(result=result, prior_state=prior, match=second.match)
    for surface in (output.getvalue(), body, second.sticky):
        assert_that(surface).contains(
            (
                f"Verification did not complete ({failure.replace('_', ' ')})"
                if failure
                else "1 unanswered"
            ),
        )
    _assert_persisted(second=second, prior=prior, verdict=verdict, failure=failure)


def _assert_persisted(
    *,
    second: harness._Round,
    prior: ReviewState,
    verdict: ReviewVerdict,
    failure: str | None,
) -> None:
    """Check what the next round restores from the saved review.

    Args:
        second: Completed review round.
        prior: Original open thread.
        verdict: Expected readiness after verification.
        failure: Reason for the failed pass, absent on a mixed reply.
    """
    (original,) = prior.findings
    restored = ReviewState.from_artifact_dict(
        json.loads(json.dumps(second.state.to_artifact_dict())),
    )
    (record,) = restored.findings
    assert_that(record.key).is_equal_to(original.key)
    assert_that(record.inline_comment_id).is_equal_to(original.inline_comment_id)
    assert_that(record.status).is_equal_to(FindingStatus.OPEN)
    assert_that(record.severity).is_equal_to(original.severity)
    run = restored.runs[-1]
    assert_that(run.outcome.verdict).is_equal_to(verdict)
    partial = failure is None
    assert_that(run.outcome.verification_selected).is_equal_to(2 if partial else 1)
    assert_that(run.outcome.verification_unanswered).is_equal_to(int(partial))
    assert_that(run.outcome.refuted).is_equal_to(int(partial))
    assert_that(run.outcome.verified).is_zero()
    errors = [
        row.degradation.detail
        for row in run.coverage.degradations
        if row.reason.value == "verification_failed"
    ]
    assert_that(errors).is_equal_to([failure] if failure else [])


@pytest.mark.parametrize(
    ("citation", "supported"),
    [
        ("a.py:81 sets a limit", True),
        ("other.py:1 guards it", False),
        ("a.py:9999 sets a limit", False),
    ],
)
def test_only_a_supported_refutation_closes_the_edited_thread(
    tmp_path: Path,
    citation: str,
    supported: bool,
) -> None:
    """A refutation must cite the file the finding belongs to.

    Args:
        tmp_path: Scratch repository parent.
        citation: The evidence returned for the tracked issue.
        supported: Whether it cites code shown for that finding.
    """
    repo, base, prior = harness._first_round(tmp_path)
    (repo / "other.py").write_text("guard = True\n")
    _edit_anchor(repo)
    review = harness._round(
        repo=repo,
        base=base,
        prior=prior,
        force_full=True,
        reported=[harness._x(file="a.py")],
        verification=_refute(1, citation),
    )
    assert_that(review.verification_calls).is_equal_to(1)
    assert_that(review.resolved_threads).is_equal_to(
        (f"T{prior.findings[0].inline_comment_id}",) if supported else (),
    )
    assert_that(review.result.findings).is_length(0 if supported else 1)
    assert_that(review.verdict).is_equal_to(
        ReviewVerdict.READY if supported else ReviewVerdict.CHANGES_REQUESTED,
    )


def test_minor_finding_alone_needs_no_verification(tmp_path: Path) -> None:
    """A new P3 stays outside verification when the tracked P2 was fixed."""
    repo, base, prior = harness._first_round(tmp_path)
    _edit_anchor(repo)
    review = harness._round(
        repo=repo,
        base=base,
        prior=prior,
        force_full=True,
        reported=[
            {**harness._x(file="a.py", line=83), "severity": "P3", "title": "Nit"},
        ],
        verification=AssertionError("P3 should not be verified"),
    )
    assert_that(review.verification_calls).is_zero()
    assert_that(review.counts).is_equal_to((0, 1, 1))
    assert_that(review.verdict).is_equal_to(ReviewVerdict.NITS_ONLY)
    saved = json.loads(review_result_to_json(result=review.result))
    assert_that(saved["verification"]).contains_entry(
        {"enabled": True},
        {"selected": 0},
        {"unselected": 1},
        {"failed": False},
        {"unanswered": 0},
    )
    assert_that(review.sticky).does_not_contain("outside the verification policy")
    restored = ReviewState.from_artifact_dict(review.state.to_artifact_dict())
    outcome = restored.runs[-1].outcome
    assert_that(outcome.verification_selected).is_zero()
    assert_that(outcome.verification_unselected).is_equal_to(1)


def test_failed_verifier_does_not_bypass_other_gates(tmp_path: Path) -> None:
    """A fixed line resolves, weak P1 evidence is gated, and unread files count."""
    repo, base, prior = harness._first_round(tmp_path)
    _edit_anchor(repo)
    review = harness._round(
        repo=repo,
        base=base,
        prior=prior,
        force_full=True,
        reported=[
            {
                **harness._x(file="a.py", line=84),
                "severity": "P1",
                "title": "Different bug",
                "failure_scenario": "",
                "evidence_style": "diff_local",
            },
        ],
        verification=TimeoutError(),
    )
    assert_that(review.verification_calls).is_equal_to(1)
    assert_that(review.resolved_threads).is_equal_to(
        (f"T{prior.findings[0].inline_comment_id}",),
    )
    (finding,) = review.result.findings
    assert_that(finding.severity).is_equal_to(Severity.P2)
    assert_that(review.verdict).is_equal_to(ReviewVerdict.CHANGES_REQUESTED)
    clean = replace(review.result, findings=(), open_record_severities=())
    assert_that(clean.readiness_verdict).is_equal_to(ReviewVerdict.READY)
    incomplete = replace(
        clean,
        coverage=CoverageCounts(reviewed=1, awaiting=1, eligible=2),
    )
    assert_that(incomplete.readiness_verdict).is_equal_to(ReviewVerdict.INCOMPLETE)
    sticky = build_sticky_comment(
        request=StickyRequest(
            result=incomplete,
            prior_state=prior,
            head_sha=review.state.head_sha,
        ),
    )
    assert_that(_heading(sticky)).contains("Incomplete")
