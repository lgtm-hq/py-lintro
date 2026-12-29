"""What one review round concluded about the pull request."""

from __future__ import annotations

from dataclasses import dataclass, field

from lintro.ai.review.enums.review_verdict import ReviewVerdict

__all__ = ["CONVERGENCE_SCORE_PRECISION", "NARRATIVE_LIMIT", "RunOutcome"]

#: Decimal places a persisted convergence score is rounded to. It lives with
#: the field it rounds rather than in :mod:`lintro.ai.review.convergence`,
#: which imports this module; the scoring module re-exports it as
#: ``SCORE_PRECISION`` so every surface rounds a score exactly once, the same
#: way.
CONVERGENCE_SCORE_PRECISION = 2

#: Maximum characters of a per-round narrative: the factory truncates to it
#: before the record is built (the narrative is persisted in the state blob,
#: which competes for the same size cap), and every history renderer truncates
#: to it again on display. The codec itself does not re-truncate, so a longer
#: narrative written by some other producer still round-trips unchanged. It is
#: a property of the stored field rather than of any one renderer, so no two
#: surfaces can drift to different caps.
NARRATIVE_LIMIT = 200


@dataclass(frozen=True, slots=True)
class RunOutcome:
    """Findings, verdict and recap produced by one AI review round.

    Some fields are deliberately optional rather than zero-defaulted:
    a record persisted before they existed must render as "unknown", because a
    fabricated zero would claim the round fixed nothing, left nothing open, or
    converged completely.

    Attributes:
        verdict: Readiness verdict derived from open findings after this round.
        confidence: Aggregate confidence label reported for the round.
        dropped_outside_diff: Findings the diff-bounded gate dropped because
            their location lay outside the chunk's hunks (#2711). Serialized
            only when non-zero.
        p1: Count of P1 findings reported in this round.
        p2: Count of P2 findings reported in this round.
        p3: Count of P3 findings reported in this round.
        questions: Count of entries reported as questions rather than
            findings in this round (#1925). Excluded from ``p1``/``p2``/``p3``
            and from the derived verdict.
        downgraded: Count of P1 findings the evidence gate downgraded to P2 in
            this round (#1925). Recorded per run so severity inflation, and
            how much of it the gate absorbed, stays visible over time rather
            than being an invisible parse-time edit.
        downgraded_p2: Count of P2 findings the P2 evidence gate downgraded
            to P3 in this round (#2723); serialized only when non-zero.
        refuted: Findings the verification pass refuted and dropped in this
            round (#2728); serialized only when non-zero.
        verified: Findings the verification pass tried to refute and could
            not (#2728), the confirmed ones and the P1s it moved to P2;
            serialized only when non-zero.
        verification_cut: Findings the verification pass's per-call cap
            left unverified (#3698), each as ``"<severity> <file>:<line>"``,
            so a cut is not read as a pass; serialized only when non-empty.
        resolved: Number of findings this round resolved. ``None`` on a record
            persisted before the field existed — history renders that as ``—``
            rather than as a fabricated zero, which would read as "this round
            fixed nothing".
        open_after: Number of findings still open *after* this round, which is
            what a reader of the history actually wants to know. ``None`` on a
            legacy record, where only the raised count was ever stored.
        narrative: One-line recap of the round in the model's own words, taken
            from the structured summary headline (or the review summary's first
            sentence). Empty when the model produced neither.
        convergence_score: Aggregate convergence score over the findings still
            open after this round (#2099), or ``None`` on a record persisted
            before scoring existed. Serialized only when present, so a legacy
            record re-encodes with no new keys and a missing score reads as
            "not measured" rather than as a fabricated ``0.0`` — which would
            claim the round was quiet.
        verification_selected: Number selected when verification was enabled.
            Absent on older rounds and when the pass was disabled.
        verification_unanswered: Selected findings missing from a mixed reply.
        verification_unselected: Findings outside the enabled selection policy.
    """

    verdict: ReviewVerdict = ReviewVerdict.READY
    confidence: str = ""
    dropped_outside_diff: int = 0
    p1: int = 0
    p2: int = 0
    p3: int = 0
    questions: int = 0
    downgraded: int = 0
    downgraded_p2: int = 0
    refuted: int = 0
    verified: int = 0
    verification_cut: tuple[str, ...] = field(default_factory=tuple)
    resolved: int | None = None
    open_after: int | None = None
    narrative: str = ""
    convergence_score: float | None = None
    verification_selected: int | None = None
    verification_unanswered: int = 0
    verification_unselected: int = 0
