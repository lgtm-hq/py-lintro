"""Derivation and presentation of the merge-readiness verdict.

The readiness verdict is **derived in code**, never asked of the model: a
model-scored verdict drifts from the findings it is supposed to summarize, and
a reader who sees "Ready" above a P1 finding stops trusting the whole comment.
The rubric below is the single source of truth — surfaces render it as
fine-print directly under the readiness verdict rather than restating it, and
the review prompt tells the model the verdict is computed so it writes only the
reasoning.
"""

from __future__ import annotations

from collections.abc import Iterable

from lintro.ai.review.enums.review_verdict import ReviewVerdict
from lintro.ai.review.models.review_finding import ReviewFinding, Severity

__all__ = [
    "VERDICT_LABELS",
    "VERDICT_RUBRIC_FINE_PRINT",
    "apply_coverage_gate",
    "derive_readiness_verdict",
    "resolve_bullet_finding",
    "verdict_label",
]

#: Human-readable labels for each verdict, used by every surface.
VERDICT_LABELS: dict[ReviewVerdict, str] = {
    ReviewVerdict.BLOCKED: "Blocked",
    ReviewVerdict.CHANGES_REQUESTED: "Changes requested",
    ReviewVerdict.NITS_ONLY: "Nits only",
    ReviewVerdict.READY: "Ready",
    ReviewVerdict.INCOMPLETE: "Incomplete",
}

# Import-time exhaustiveness guard: a new ReviewVerdict member added without a
# matching VERDICT_LABELS entry would otherwise only surface as a KeyError
# inside verdict_label() at render time, or be caught by a test that a rushed
# IDE-driven refactor might skip running.
_missing_verdict_labels = set(ReviewVerdict) - set(VERDICT_LABELS)
if _missing_verdict_labels:  # pragma: no cover - guards a future verdict
    raise RuntimeError(
        f"VERDICT_LABELS missing entries for: {_missing_verdict_labels}",
    )

#: Fine-print rendered directly under the readiness verdict. Built from
#: :data:`VERDICT_LABELS` rather than restating them, so a relabelled verdict
#: cannot leave the rendered rubric describing the old one. The severity dots
#: match the ones the surfaces use for findings, so the rubric reads as the
#: same vocabulary as the tables above and below it.
VERDICT_RUBRIC_FINE_PRINT: str = (
    "Verdict is derived: open 🔴 P1 → "
    f"{VERDICT_LABELS[ReviewVerdict.BLOCKED]} · else open 🟠 P2 → "
    f"{VERDICT_LABELS[ReviewVerdict.CHANGES_REQUESTED]} · else 🟡 P3 → "
    f"{VERDICT_LABELS[ReviewVerdict.NITS_ONLY]} · else ✅ "
    f"{VERDICT_LABELS[ReviewVerdict.READY]}."
)


def derive_readiness_verdict(
    *,
    findings: Iterable[ReviewFinding],
    carried_severities: Iterable[Severity] = (),
) -> ReviewVerdict:
    """Derive the merge-readiness verdict from open finding severities.

    Args:
        findings: The run's open findings. Findings already resolved in an
            earlier round must be filtered out by the caller.
        carried_severities: Severities of the open defect records tracked
            across rounds, including the ones this round did not re-report
            (carried on silence, held as not re-verified). They count exactly
            like a finding of this round (#3836).

    Returns:
        ``BLOCKED`` when any P1 is open, ``CHANGES_REQUESTED`` when any P2 is
        open, ``NITS_ONLY`` when only P3s are open, and ``READY`` when nothing
        is open. Questions (#1925) are excluded entirely: a question is
        suspicion without proof, and letting it move the verdict would
        reintroduce exactly the severity inflation it exists to absorb. So
        is a P2 or P3 the posting policy routed to the notes block (#2572):
        a low-confidence claim the reviewer never opened a thread for cannot
        be the reason a PR reads as needing changes. A P1 defect claim is
        the exception (#3836): it blocks wherever it was routed, because a
        verdict of ``READY`` above an unrefuted P1 is false assurance.
    """
    severities = {
        finding.severity
        for finding in findings
        if not finding.is_question
        and (finding.posted_inline or finding.severity is Severity.P1)
    }
    severities.update(carried_severities)
    if Severity.P1 in severities:
        return ReviewVerdict.BLOCKED
    if Severity.P2 in severities:
        return ReviewVerdict.CHANGES_REQUESTED
    if Severity.P3 in severities:
        return ReviewVerdict.NITS_ONLY
    return ReviewVerdict.READY


def apply_coverage_gate(
    *,
    findings_verdict: ReviewVerdict,
    coverage_complete: bool,
) -> ReviewVerdict:
    """Force INCOMPLETE when coverage-at-HEAD is not 100%.

    READY requires full coverage and no blocking findings. A partial
    round is INCOMPLETE even with zero findings.

    Args:
        findings_verdict: Verdict derived from open finding severities.
        coverage_complete: True when every eligible file is covered at HEAD.

    Returns:
        ``INCOMPLETE`` when coverage is short; otherwise *findings_verdict*.
    """
    if not coverage_complete:
        return ReviewVerdict.INCOMPLETE
    return findings_verdict


def verdict_label(*, verdict: ReviewVerdict) -> str:
    """Return the display label for a readiness verdict.

    Args:
        verdict: Verdict to label.

    Returns:
        The human-readable label, e.g. ``"Changes requested"``.
    """
    return VERDICT_LABELS[verdict]


def resolve_bullet_finding(
    *,
    finding_ref: str,
    findings: Iterable[ReviewFinding],
) -> ReviewFinding | None:
    """Resolve a summary bullet's finding reference to a finding.

    References are ``file:line`` strings written by the model. A reference
    whose line does not match falls back to the first finding in the same
    file, so a bullet about a real finding still gets severity-marked when the
    model is a line or two off. Cross-run fingerprints (#1906) will replace the
    reference format later; callers only depend on this function.

    Args:
        finding_ref: The bullet's raw reference, possibly empty.
        findings: Candidate findings to resolve against.

    Returns:
        The matching finding, or ``None`` when the reference is empty or does
        not name any reviewed file. Questions are never resolved to: a
        severity-marked summary bullet must point at a severity'd finding.
    """
    reference = finding_ref.strip()
    if not reference:
        return None

    path, _, line_text = reference.rpartition(":")
    if not path:
        path, line = reference, None
    else:
        try:
            line = int(line_text)
        except ValueError:
            # path is already correctly split off by rpartition; only the
            # line suffix was malformed, so keep path and drop the line
            # instead of rebinding path to the whole unsplit reference (which
            # would break the same-file fallback below).
            line = None

    same_file = [finding for finding in findings if finding.file == path]
    if line is not None:
        exact = [finding for finding in same_file if finding.line == line]
        if exact:
            return next(
                (finding for finding in exact if not finding.is_question),
                None,
            )
    candidates = [finding for finding in same_file if not finding.is_question]
    if not candidates:
        return None
    return candidates[0]
