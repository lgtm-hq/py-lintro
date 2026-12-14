"""Which findings the verification pass checks, and in what order (#3698).

Split out of :mod:`lintro.ai.review.verification`, which re-exports every
name here. Selection reads the posting policy and the severity gates, so a
finding takes a verification slot ahead of another only when it is the one
that will post inline and request changes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from lintro.ai.review.models.review_finding import ReviewFinding, Severity
from lintro.ai.review.posting_policy import PostingPolicy, coerce_confidence
from lintro.ai.review.severity_gate import apply_severity_gates
from lintro.config.review_config import ReviewVerifyMode
from lintro.enums.confidence_level import ConfidenceLevel

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = [
    "MAX_VERIFICATION_FINDINGS",
    "cut_label",
    "rank_for_verification",
    "select_for_verification",
]

#: Upper bound on findings put to the verifier in one call. Past it the
#: lowest-priority selections (low-confidence P3s first) are left unverified
#: rather than making the call unanswerable, and are named as cut.
MAX_VERIFICATION_FINDINGS = 12

#: Modes that rank inline P2s after the P1s. ``P1_AND_LOW_CONFIDENCE`` is the
#: deprecated alias the config loader maps; a caller that builds the options
#: directly still gets the corrected selection.
_INLINE_P2_MODES = frozenset(
    {ReviewVerifyMode.P1_AND_INLINE_P2, ReviewVerifyMode.P1_AND_LOW_CONFIDENCE},
)


def rank_for_verification(
    *,
    findings: Sequence[ReviewFinding],
    mode: ReviewVerifyMode,
    policy: PostingPolicy | None = None,
) -> tuple[int, ...]:
    """Return every finding the mode makes eligible, highest priority first.

    Questions are never verified: they carry no severity and never move the
    verdict. In the default mode the order follows what the posting policy
    will do with each finding (#3698): P1s first (they decide "Blocked"),
    then the P2s it posts inline (they request changes), medium confidence
    before high and then payload order, then low-confidence findings by
    severity, which the default policy keeps in the notes block. A cap
    therefore cuts a finding that never posts inline before one that does.
    Low-confidence findings always rank last, even when the policy's inline
    floor is lowered to ``low`` and they post inline, so they never take a
    slot from a medium- or high-confidence P2.
    Inline eligibility is judged on the severity-gated copy of each
    finding, so an unevidenced P2 the evidence gate will turn into a P3
    note is not ranked as an inline P2; the indices still point at the
    original, ungated findings.

    Args:
        findings: The round's findings, in order.
        mode: Which findings to verify.
        policy: The run's posting policy; ``None`` uses the default policy.

    Returns:
        Indices into ``findings``, uncapped.
    """
    if mode is ReviewVerifyMode.OFF:
        return ()
    policy = policy if policy is not None else PostingPolicy()
    widened = mode in _INLINE_P2_MODES
    # Inline eligibility is read off the severity-gated copy, the transform
    # the finalizer applies after this pass, so a P2 the evidence gate will
    # move to a P3 note does not take a slot from one that will post
    # inline. The verifier itself still receives the original finding.
    gated = apply_severity_gates(findings=findings) if widened else ()
    ranked: list[tuple[int, int, int]] = []
    for index, finding in enumerate(findings):
        if finding.is_question:
            continue
        confidence = coerce_confidence(raw=finding.confidence)
        if finding.severity is Severity.P1:
            ranked.append((0, 0, index))
        elif not widened:
            continue
        elif confidence is ConfidenceLevel.LOW:
            # Tested before inline eligibility so a lowered inline floor
            # cannot rank a low-confidence P2 ahead of a medium or high one.
            band = 0 if finding.severity is Severity.P2 else 1
            ranked.append((2, band, index))
        elif (
            finding.severity is Severity.P2
            and gated[index].severity is Severity.P2
            and policy.posts_inline(finding=gated[index])
        ):
            ranked.append((1, confidence.numeric_order, index))
    ranked.sort()
    return tuple(index for _, _, index in ranked)


def select_for_verification(
    *,
    findings: Sequence[ReviewFinding],
    mode: ReviewVerifyMode,
    policy: PostingPolicy | None = None,
) -> tuple[int, ...]:
    """Return the indices of the findings the pass will verify.

    Args:
        findings: The round's findings, in order.
        mode: Which findings to verify.
        policy: The run's posting policy; ``None`` uses the default policy.

    Returns:
        The first :data:`MAX_VERIFICATION_FINDINGS` indices of
        :func:`rank_for_verification`.
    """
    ranked = rank_for_verification(findings=findings, mode=mode, policy=policy)
    return ranked[:MAX_VERIFICATION_FINDINGS]


def cut_label(*, finding: ReviewFinding) -> str:
    """Name a finding the cap left unverified, compactly enough to persist.

    Args:
        finding: The cut finding.

    Returns:
        ``"<severity> <file>:<line>"``, e.g. ``"P2 pkg/api.py:12"``.
    """
    return f"{finding.severity} {finding.file}:{finding.line}"
