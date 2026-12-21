"""The CI outcome of a round that deferred files over the diff ceiling (#3785).

A cost stop resumes on the next round; a deferral does not, because the next
round fits the same diff to the same ceiling. So the classifier gives the
deferral the sticky comment's guidance instead of a promise to resume, a
round that both stopped and deferred gets the stop reason and the guidance,
and a skip of only generated files names the open P1 an earlier round left.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest
from assertpy import assert_that

from lintro.ai.review.enums.coverage_degradation_reason import (
    CoverageDegradationReason,
)
from lintro.ai.review.enums.file_skip_reason import FileSkipReason
from lintro.ai.review.exceptions import ReviewContextError
from lintro.ai.review.file_selection import DIFF_BUDGET_GUIDANCE
from lintro.ai.review.models.skipped_file import SkippedFile
from lintro.ai.review.no_changes import no_changes_payload

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "scripts"
    / "ci"
    / "classify_review_outcome.py"
)


@pytest.fixture
def classifier() -> ModuleType:
    """Load the classifier script as a module.

    Returns:
        The classifier module.

    Raises:
        RuntimeError: When the module spec cannot be created.
    """
    spec = importlib.util.spec_from_file_location("classify_review_outcome", SCRIPT)
    if spec is None or spec.loader is None:
        msg = f"Unable to load module from {SCRIPT}"
        raise RuntimeError(msg)
    module = importlib.util.module_from_spec(spec)
    sys.modules["classify_review_outcome"] = module
    spec.loader.exec_module(module)
    return module


def _envelope(*, reasons: list[str], stopped_reason: str = "") -> str:
    """Return the JSON envelope of a round that covered 1 of 2 files.

    Args:
        reasons: The coverage degradation reasons the round recorded.
        stopped_reason: Why the round stopped early, if it did.

    Returns:
        The captured-output text.
    """
    return json.dumps(
        {
            "readiness_verdict": "incomplete",
            "findings": [],
            "findings_coverage_complete": False,
            "coverage_degradations": [{"reason": reason} for reason in reasons],
            "coverage": {
                "reviewed": 1,
                "carried": 0,
                "awaiting": 1,
                "invalidated": 0,
                "eligible": 2,
                "covered_at_head": 1,
                "complete": False,
            },
            "stopped_reason": stopped_reason,
            "partial": bool(stopped_reason),
        },
    )


def test_the_mirrored_constants_match_the_ones_lintro_writes(
    classifier: ModuleType,
) -> None:
    """The script cannot import lintro, so the shared wording is pinned here."""
    assert_that(classifier.DIFF_BUDGET_GUIDANCE).is_equal_to(DIFF_BUDGET_GUIDANCE)
    assert_that(classifier.DIFF_BUDGET_DEFERRED_REASON).is_equal_to(
        CoverageDegradationReason.DIFF_BUDGET_DEFERRED.value,
    )


@pytest.mark.parametrize("status", [0, 1])
def test_a_deferral_is_red_with_the_ceiling_guidance(
    classifier: ModuleType,
    status: int,
) -> None:
    """Exit 1 whatever the command exited with, and no promise to resume."""
    report = classifier.classify(
        status=status,
        output=_envelope(reasons=["diff_budget_deferred"]),
    )

    assert_that(report.outcome).is_equal_to(classifier.ReviewOutcome.INCOMPLETE)
    assert_that(report.exit_code).is_equal_to(1)
    assert_that(report.headline).contains(
        "review incomplete — 1/2 files covered at HEAD",
        "the diff is over ai.cli_max_diff_bytes",
        DIFF_BUDGET_GUIDANCE,
    )
    assert_that(report.headline).does_not_contain("resume")
    summary = classifier.render_summary(report=report)
    assert_that(summary).contains("A rerun defers the same files", DIFF_BUDGET_GUIDANCE)
    assert_that(summary).does_not_contain("next round resumes")


@pytest.mark.parametrize(
    ("reasons", "stopped_reason"),
    [
        ([], "cost cap ($5.00) reached"),
        (["output_exhaustion_retried"], ""),
    ],
    ids=["cost-stop", "other-degradation"],
)
def test_a_stopped_round_without_a_deferral_still_resumes(
    classifier: ModuleType,
    reasons: list[str],
    stopped_reason: str,
) -> None:
    """With every file within the ceiling, the next round covers the rest."""
    report = classifier.classify(
        status=0,
        output=_envelope(reasons=reasons, stopped_reason=stopped_reason),
    )

    assert_that(report.outcome).is_equal_to(classifier.ReviewOutcome.INCOMPLETE)
    assert_that(report.exit_code).is_equal_to(1)
    assert_that(report.headline).contains("next round resumes")
    assert_that(report.headline).does_not_contain("ai.cli_max_diff_bytes")
    assert_that(classifier.render_summary(report=report)).contains(
        "The next round resumes with unreviewed files first.",
    )


@pytest.mark.parametrize("status", [0, 1])
def test_a_cost_stop_with_a_deferral_keeps_its_reason_and_the_ceiling_guidance(
    classifier: ModuleType,
    status: int,
) -> None:
    """The stop resumes only what fits; the deferred files need the ceiling."""
    stopped_reason = "cost cap ($5.00) reached"

    report = classifier.classify(
        status=status,
        output=_envelope(
            reasons=["diff_budget_deferred"],
            stopped_reason=stopped_reason,
        ),
    )

    assert_that(report.outcome).is_equal_to(classifier.ReviewOutcome.INCOMPLETE)
    assert_that(report.exit_code).is_equal_to(1)
    assert_that(report.detail).is_equal_to(stopped_reason)
    assert_that(report.headline).is_equal_to(
        "[cli] review incomplete — 1/2 files covered at HEAD; next round "
        "resumes only the files within ai.cli_max_diff_bytes, "
        f"{DIFF_BUDGET_GUIDANCE} to review the deferred files",
    )
    summary = classifier.render_summary(report=report)
    assert_that(summary).contains(
        "The next round resumes with the unreviewed files that fit the ceiling.",
        "The files deferred over it stay deferred on every rerun: "
        f"{DIFF_BUDGET_GUIDANCE} to review them.",
        f"> {stopped_reason}",
    )
    assert_that(summary).does_not_contain(
        "The next round resumes with unreviewed files first.",
    )


def test_a_budget_stop_with_a_deferral_names_both_remedies(
    classifier: ModuleType,
) -> None:
    """Raising the budget reaches the files that fit, never the deferred ones."""
    stopped_reason = f"{classifier.PR_BUDGET_REASON_PREFIX} ($2.00) reached"

    report = classifier.classify(
        status=0,
        output=_envelope(
            reasons=["diff_budget_deferred"],
            stopped_reason=stopped_reason,
        ),
    )

    assert_that(report.outcome).is_equal_to(classifier.ReviewOutcome.PR_BUDGET)
    assert_that(report.exit_code).is_equal_to(1)
    assert_that(report.detail).is_equal_to(stopped_reason)
    assert_that(report.headline).contains(
        "PR review budget reached — 1/2 files covered at HEAD",
        "raise LINTRO_AI_REVIEW_PR_BUDGET_USD to review the rest within "
        f"ai.cli_max_diff_bytes, and {DIFF_BUDGET_GUIDANCE} to review the "
        "deferred files",
    )
    assert_that(classifier.render_summary(report=report)).contains(
        "`LINTRO_AI_REVIEW_PR_BUDGET_USD`",
        f"deferred whatever the budget: {DIFF_BUDGET_GUIDANCE} to review them.",
    )


def _skip_output(*, open_p1: int) -> str:
    """Return the envelope of a round that left only generated files out.

    Args:
        open_p1: Open P1 records an earlier round left behind.

    Returns:
        The captured-output text.
    """
    error = ReviewContextError(
        "Empty",
        code="no-changes",
        skipped_files=(SkippedFile(path="uv.lock", reason=FileSkipReason.GENERATED),),
    )
    return json.dumps(no_changes_payload(error, open_p1=open_p1))


@pytest.mark.parametrize(
    ("open_p1", "status", "tail"),
    [
        (0, 0, "no review ran"),
        (1, 1, "no review ran; 1 open P1 finding remain"),
        (3, 1, "no review ran; 3 open P1 findings remain"),
    ],
)
def test_a_generated_only_skip_names_the_open_p1_it_left(
    classifier: ModuleType,
    open_p1: int,
    status: int,
    tail: str,
) -> None:
    """Green like a converged skip, with the count in the headline."""
    report = classifier.classify(status=status, output=_skip_output(open_p1=open_p1))

    assert_that(report.outcome).is_equal_to(classifier.ReviewOutcome.NO_CHANGES)
    assert_that(report.exit_code).is_equal_to(0)
    assert_that(report.headline).ends_with(tail)
