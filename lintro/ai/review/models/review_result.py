"""Complete AI review result."""

from __future__ import annotations

from dataclasses import dataclass, field

from lintro.ai.review.enums.review_verdict import ReviewVerdict
from lintro.ai.review.models.coverage_counts import CoverageCounts
from lintro.ai.review.models.coverage_record import CoverageRecord
from lintro.ai.review.models.flagged_file import FlaggedFile
from lintro.ai.review.models.review_finding import ReviewFinding, Severity
from lintro.ai.review.models.review_metadata import ReviewMetadata
from lintro.ai.review.models.review_summary import ReviewSummary
from lintro.ai.review.models.verdict_reasoning import VerdictReasoning


@dataclass(frozen=True, slots=True)
class ReviewResult:
    """Complete result from an AI diff review run.

    Attributes:
        metadata: Run metadata (model, tokens, cost, etc.).
        summary: High-level review summary text. Equal to
            ``pr_summary.headline`` when the synthesis pass wrote one.
        findings: Actionable findings from the review.
        pr_summary: Structured PR summary (headline plus walkthrough bullets)
            written by the round's synthesis pass. ``None`` when that pass did
            not run or failed.
        verdict_reasoning: Explanation of the readiness verdict written by the
            synthesis pass. ``None`` when that pass did not run or failed.
        coverage: Per-round coverage counters, or ``None`` before resume
            bookkeeping runs.
        coverage_records: File-level coverage map after this round.
        flagged_files: Guarded re-read requests for the next round.
        awaiting_paths: Eligible paths not yet covered at HEAD, with an
            optional flag reason in ``awaiting_reasons``.
        awaiting_reasons: Path to reviewer flag reason for awaiting files.
        pending_invalidations: Unserved group/import paths to persist.
        consumed_flags: ``(path, hash)`` pairs already honored once.
        open_record_severities: Severities of the open defect records the
            match against prior state tracks after this round, questions
            excluded. It covers records this round did not re-report (carried
            on silence, held as not re-verified), which ``findings`` cannot
            show, so the verdict and the exit code cannot read clean above
            them (#3836). Empty when no match ran.
    """

    metadata: ReviewMetadata
    summary: str
    findings: tuple[ReviewFinding, ...] = field(default_factory=tuple)
    pr_summary: ReviewSummary | None = None
    verdict_reasoning: VerdictReasoning | None = None
    coverage: CoverageCounts | None = None
    coverage_records: tuple[CoverageRecord, ...] = field(default_factory=tuple)
    flagged_files: tuple[FlaggedFile, ...] = field(default_factory=tuple)
    awaiting_paths: tuple[str, ...] = field(default_factory=tuple)
    awaiting_reasons: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    pending_invalidations: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    consumed_flags: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    open_record_severities: tuple[Severity, ...] = field(default_factory=tuple)

    @property
    def reviewed_nothing(self) -> bool:
        """Return True when the run ended without reviewing a single file.

        A run whose every chunk hit its per-call turn limit (#2731) has no
        findings and no coverage; it must not exit like a clean pass.

        Returns:
            True when the run was stopped for reviewing nothing.
        """
        from lintro.ai.review.session import NOTHING_REVIEWED_REASON

        return self.metadata.stopped_reason == NOTHING_REVIEWED_REASON

    @property
    def deferred_over_diff_budget(self) -> tuple[str, ...]:
        """Return the files this round left unread over the CLI diff ceiling.

        A rerun selects the same files again, so nothing resumes them: the
        run is incomplete until the ceiling is raised or the diff narrowed,
        and it must not exit like a clean pass (#3785).

        Returns:
            The deferred paths, empty when the whole diff fitted.
        """
        from lintro.ai.review.enums.coverage_degradation_reason import (
            CoverageDegradationReason,
        )

        return tuple(
            path
            for item in self.metadata.coverage_degradations
            if item.reason is CoverageDegradationReason.DIFF_BUDGET_DEFERRED
            for path in item.paths
        )

    @property
    def has_p1_findings(self) -> bool:
        """Return True when any P1 defect finding exists.

        Questions (#1925) are excluded even when the model labelled one P1:
        an open question is not a blocker. This is the process exit gate, and
        it must agree with the readiness verdict
        (:func:`~lintro.ai.review.finding_matcher.derive_verdict`, which has
        always excluded questions) and with the converged-skip gate in the CLI
        — otherwise a round of P1 questions would exit 1 while the skip that
        follows it exits 0 (#2099 review). Neither the routing of a P1 nor
        its absence from this round's findings excludes it (#3836): a P1
        marked as a note, and an open P1 record carried from an earlier
        round, both block, as they do in the verdict.

        Returns:
            True when an open P1 defect claim exists.
        """
        return Severity.P1 in self.open_record_severities or any(
            finding.severity == Severity.P1 and not finding.is_question
            for finding in self.findings
        )

    @property
    def readiness_verdict(self) -> ReviewVerdict:
        """Return the merge-readiness verdict derived from the open findings.

        The verdict is computed from finding severities, never taken from the
        model. See :mod:`lintro.ai.review.verdict` for the rubric. Open
        records carried from earlier rounds count beside this run's findings.

        Returns:
            The derived readiness verdict.
        """
        from lintro.ai.review.verdict import (
            apply_coverage_gate,
            derive_readiness_verdict,
        )

        findings_verdict = derive_readiness_verdict(
            findings=self.findings,
            carried_severities=self.open_record_severities,
        )
        if self.coverage is None:
            return findings_verdict
        return apply_coverage_gate(
            findings_verdict=findings_verdict,
            coverage_complete=self.coverage.complete,
        )
