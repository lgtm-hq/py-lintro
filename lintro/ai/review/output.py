"""JSON serialization for AI review results and skipped rounds."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any

from lintro.ai.review.already_reviewed import AlreadyReviewed
from lintro.ai.review.convergence import format_convergence_stamp
from lintro.ai.review.enums.checklist_display import ChecklistDisplay
from lintro.ai.review.finding_identity import current_records
from lintro.ai.review.models.convergence_decision import ConvergenceDecision
from lintro.ai.review.models.inline_post_failure import InlinePostFailure
from lintro.ai.review.models.review_finding import ReviewFinding
from lintro.ai.review.models.review_result import ReviewResult
from lintro.ai.review.patch_validation import (
    count_dropped_suggestions,
    drop_reason_counts,
)
from lintro.ai.review.severity_gate import count_cross_chunk_contradictions

#: Key the CI classifier looks for in the captured review log to tell a
#: sticky-only round from one whose findings reached inline comments (#2266).
INLINE_POST_FAILURE_KEY = "inline_post_failure"

__all__ = [
    "ALREADY_REVIEWED_ENVELOPE_KEY",
    "ALREADY_REVIEWED_OUTCOME",
    "CONVERGED_ENVELOPE_KEY",
    "CONVERGED_OUTCOME",
    "INLINE_POST_FAILURE_KEY",
    "already_reviewed_outcome_to_dict",
    "convergence_outcome_to_dict",
    "finding_to_dict",
    "render_already_reviewed_outcome_json",
    "render_convergence_outcome_json",
    "render_inline_post_failure_json",
    "render_review_json",
    "render_review_output",
    "review_result_to_dict",
    "review_result_to_json",
]

#: Top-level key that marks a review invocation as short-circuited by the
#: convergence stop rule (#2099). ``scripts/ci/classify_review_outcome.py``
#: keys on it to report the skipped round as its own CI outcome instead of
#: misreading a review that never ran as a clean one; a contract test pins the
#: two spellings together.
CONVERGED_ENVELOPE_KEY = "converged"

#: Value of the envelope's ``outcome`` field for a short-circuited round.
CONVERGED_OUTCOME = "converged"

#: Top-level key that marks a review invocation as skipped because the last
#: finished round already covered this head (#2338). The classifier keys on
#: it the way it keys on :data:`CONVERGED_ENVELOPE_KEY`; a contract test pins
#: the two spellings together.
ALREADY_REVIEWED_ENVELOPE_KEY = "already_reviewed"

#: Value of the envelope's ``outcome`` field for an already-reviewed head.
ALREADY_REVIEWED_OUTCOME = "already_reviewed"


def convergence_outcome_to_dict(
    *,
    decision: ConvergenceDecision,
    open_p1: int = 0,
) -> dict[str, Any]:
    """Build the machine-readable envelope for a short-circuited round.

    The envelope deliberately carries no ``readiness_verdict``, ``coverage``,
    or ``findings``: no review was produced this round, and synthesizing an
    empty finding list would read as "reviewed, found nothing". It is also
    emphatically not the ``partial`` axis — a converged round did not stop
    early with work left undone, it declined to start.

    Args:
        decision: The converged decision that skipped the round.
        open_p1: Open P1 findings the last real round left in force. When
            non-zero the skip exits 1, and the count is reported so consumers
            can see why a converged round still failed.

    Returns:
        JSON-serializable mapping describing why the round was skipped.
    """
    return {
        "outcome": CONVERGED_OUTCOME,
        CONVERGED_ENVELOPE_KEY: {**decision.to_dict(), "open_p1": open_p1},
        "detail": format_convergence_stamp(decision=decision),
    }


def already_reviewed_outcome_to_dict(
    *,
    decision: AlreadyReviewed,
    open_p1: int = 0,
) -> dict[str, Any]:
    """Build the machine-readable envelope for an already-reviewed head.

    Like :func:`convergence_outcome_to_dict`, the envelope carries no
    ``readiness_verdict``, ``coverage`` or ``findings``: no review was
    produced this round, and the last finished round's findings stand as
    posted.

    Args:
        decision: The decision that skipped the round.
        open_p1: Open P1 records the last finished round left in force.

    Returns:
        JSON-serializable mapping describing why the round was skipped.
    """
    return {
        "outcome": ALREADY_REVIEWED_OUTCOME,
        ALREADY_REVIEWED_ENVELOPE_KEY: {**decision.to_dict(), "open_p1": open_p1},
        "detail": decision.describe(),
    }


def render_already_reviewed_outcome_json(
    *,
    decision: AlreadyReviewed,
    open_p1: int = 0,
) -> str:
    """Serialize the already-reviewed envelope to pretty-printed JSON.

    Args:
        decision: The decision that skipped the round.
        open_p1: Open P1 records the last finished round left in force.

    Returns:
        JSON string with two-space indentation.
    """
    return json.dumps(
        already_reviewed_outcome_to_dict(decision=decision, open_p1=open_p1),
        indent=2,
    )


def render_convergence_outcome_json(
    *,
    decision: ConvergenceDecision,
    open_p1: int = 0,
) -> str:
    """Serialize the skipped-round envelope to pretty-printed JSON.

    Args:
        decision: The converged decision that skipped the round.
        open_p1: Open P1 findings the last real round left in force.

    Returns:
        JSON string with two-space indentation.
    """
    return json.dumps(
        convergence_outcome_to_dict(decision=decision, open_p1=open_p1),
        indent=2,
    )


def render_inline_post_failure_json(*, failure: InlinePostFailure) -> str:
    """Serialize an inline-post failure as a one-line machine envelope.

    ``scripts/ci/classify_review_outcome.py`` scans the captured review log
    for this envelope, so a round whose findings only reached the sticky
    comment is never summarized as "P1 findings posted" (#2266).

    Args:
        failure: Findings whose inline comments could not be posted.

    Returns:
        A compact JSON object keyed by :data:`INLINE_POST_FAILURE_KEY`.
    """
    return json.dumps({INLINE_POST_FAILURE_KEY: failure.to_dict()})


def findings_to_dicts(*, findings: Sequence[ReviewFinding]) -> list[dict[str, Any]]:
    """Serialize a round's findings, each carrying its stable ``finding_id``.

    The id is the record key the state store and the inline-thread marker
    already use — ``<fingerprint>#<ordinal>``. When the adapter stamped it
    from the match against prior state it is used as is; a finding never
    matched (no prior state, a fixture) gets the key a first round would
    assign. Either way a consumer (the corpus scorer, a delta round) can
    match a finding on one head to the same finding on the next (#2627).

    Args:
        findings: The round's findings, in reported order.

    Returns:
        One payload per finding, in the same order.
    """
    fallback = current_records(findings=findings, round_number=1)
    payloads: list[dict[str, Any]] = []
    for finding, record in zip(findings, fallback, strict=True):
        payload = finding_to_dict(finding=finding)
        payload["finding_id"] = finding.finding_id or record.key
        payloads.append(payload)
    return payloads


def finding_to_dict(*, finding: ReviewFinding) -> dict[str, Any]:
    """Serialize one finding, omitting provenance the run never set.

    ``origin`` (#2269) is present only on a finding the cross-chunk synthesis
    pass produced. Emitting ``"origin": null`` on every other finding would
    change the JSON of every run that never enabled the pass, so the key is
    dropped when unset and rendered as its plain string label when set.

    ``posted_inline`` (#2572) is always present: the payload keeps every
    finding, gated or not, and the flag is how a consumer tells a finding
    eligible for a thread from one routed to the sticky's notes block. It is
    eligibility, kept under its old name for compatibility: it stays
    ``true`` when the inline POST was refused or never made. Delivery is
    ``inline_delivered`` (#3426), also always present: ``true`` when the
    inline comment reached the pull request, ``false`` when the run posted
    and no inline comment was confirmed, ``null`` when the run never posted.

    Args:
        finding: Finding to serialize.

    Returns:
        JSON-serializable mapping for the finding.
    """
    payload = asdict(finding)
    origin = payload.pop("origin", None)
    if origin is not None:
        payload["origin"] = str(origin)
    if not payload.get("merged_duplicates"):
        payload.pop("merged_duplicates", None)
    return payload


def review_result_to_dict(*, result: ReviewResult) -> dict[str, Any]:
    """Convert a review result to a JSON-serializable dictionary.

    The ``timings`` block carries the per-phase breakdown (#2148): ordered
    phase spans plus per-chunk queued/in-flight detail. It is ``None`` when
    the result predates timing instrumentation.

    The top-level ``synthesis`` block reports the optional cross-chunk pass
    (#2269): ``enabled``, ``findings_added``, ``truncated``, and ``failed``.
    ``failed`` is carried explicitly because ``findings_added: 0`` alone
    cannot tell a pass that found nothing from one that could not answer. The
    block is absent entirely when the pass did not run, which is the default.

    The top-level ``verification`` block reports the per-round verification
    pass (#2728): ``selected``, ``confirmed``, ``refuted``, ``downgraded``,
    ``failed`` and the ``refutations`` it dropped, each with the verifier's
    evidence. Absent when the run never reached the pass (a stopped run).
    Each finding carries ``verified``: true when the pass tried to refute it
    and could not.

    The top-level ``findings_coverage_complete`` / ``coverage_degradations`` /
    ``output_exhaustion_retried`` keys report whether the run's finding depth
    was limited (#2003). An output-exhaustion split or a failed depth pass is
    a per-chunk limit and flips ``findings_coverage_complete``; an incomplete
    cross-chunk synthesis pass (#2269) is a narrative degradation: it lands in
    ``coverage_degradations`` and in the ``synthesis`` block but leaves the
    flag alone (#2702). They are always present, so a
    classifier can tell "the model found N issues" from "the run could not
    look everywhere". There is no per-call findings cap (lintro-ops milestone
    0, decision A).

    Every finding is serialized whether or not the posting policy (#2572)
    made it eligible for an inline thread; each carries ``posted_inline``
    (eligibility) and ``inline_delivered`` (what posting actually delivered,
    #3426) so neither the gate nor a failed post is a silent omission.
    ``readiness_verdict`` is derived from the inline subset, from any P1
    defect claim whatever its routing, and from the open records carried
    from earlier rounds (#3836).

    ``cross_chunk_contradictions`` (#2265) reports how many findings the
    cross-chunk guard tagged for claiming a changed file was never touched
    (P1/P2 among them were moved one band down; a tagged P3 keeps its
    severity), so a consumer can tell a chunk-local claim from a calibrated
    severity. The key is always present, so an unaffected run carries ``0``.

    Secret scrubbing is never silent (#3485): ``metadata.scrubbed_files``
    lists each reviewed file whose diff had values replaced by
    ``[REDACTED]``, with its count (built-in chunks and custom agents
    alike), and ``findings_dropped_scrubbed_line`` names every finding
    dropped because its claim rested on that marker, with the title itself
    scrubbed (counted under ``findings_dropped_by_reason.scrubbed_line``).

    Args:
        result: Review result to serialize.

    Returns:
        Dictionary representation suitable for JSON encoding.
    """
    metadata = asdict(result.metadata)
    # Timings are hoisted out of ``metadata`` into a top-level ``timings``
    # block (#2148): the breakdown is run instrumentation, not review
    # content, and consumers should not have to dig for it.
    metadata.pop("timings", None)
    # #2711: the diff-bounded gate's counts are emitted as explicit top-level
    # keys (below), not as a nested dataclass dict.
    metadata.pop("diff_gate", None)
    # #2269: same treatment for the synthesis block. It is hoisted to the top
    # level and emitted only when the optional pass actually ran, so a default
    # (disabled) run's payload is byte-identical to one from before the pass
    # existed.
    metadata.pop("synthesis", None)
    # #2728: and for the verification block, emitted only when the pass ran.
    metadata.pop("verification", None)
    # #2003: ``asdict`` renders the degradations as raw dataclass dicts with a
    # StrEnum reason; normalize them through the model's own serializer so the
    # reason is a plain string on every consumer.
    degradations = [item.to_dict() for item in result.metadata.coverage_degradations]
    metadata["coverage_degradations"] = degradations
    timings = result.metadata.timings
    payload: dict[str, Any] = {
        "metadata": metadata,
        "timings": timings.to_dict() if timings is not None else None,
        "summary": result.summary,
        "readiness_verdict": result.readiness_verdict.value,
        "pr_summary": (
            asdict(result.pr_summary) if result.pr_summary is not None else None
        ),
        "verdict_reasoning": (
            asdict(result.verdict_reasoning)
            if result.verdict_reasoning is not None
            else None
        ),
        "findings": findings_to_dicts(findings=result.findings),
        # #2101: dropped suggestions are never silent. Each finding carries its
        # own ``suggestion_dropped`` tag; these keys give consumers the run
        # total without re-deriving it from the finding list.
        "suggestions_dropped": count_dropped_suggestions(findings=result.findings),
        "suggestions_dropped_by_reason": drop_reason_counts(
            findings=result.findings,
        ),
        # #2003: a capped or retried run is never presented as a complete one.
        # ``partial`` stays the "chunks went unreviewed" axis; these keys are
        # the sibling "reviewed, but not at full depth" axis.
        "findings_coverage_complete": result.metadata.findings_coverage_complete,
        "coverage_degradations": degradations,
        # #2265: chunk-local contradictions are downgraded, never dropped, so
        # the count is the only way a consumer can see the guard fired.
        "cross_chunk_contradictions": count_cross_chunk_contradictions(
            findings=result.findings,
        ),
        "output_exhaustion_retried": result.metadata.output_exhaustion_retried,
        # #2711: findings the diff-bounded gate dropped or moved are never
        # silent; ``outside_diff`` is the count the issue asked for.
        "findings_dropped_by_reason": {
            "outside_diff": result.metadata.diff_gate.outside_diff,
            # #3485: findings whose claim rested on the scrubber's
            # [REDACTED] marker; each is also named below.
            "scrubbed_line": len(result.metadata.diff_gate.scrubbed_line),
        },
        "findings_dropped_scrubbed_line": [
            drop.to_dict() for drop in result.metadata.diff_gate.scrubbed_line
        ],
        "findings_reanchored": result.metadata.diff_gate.reanchored,
        "findings_unanchored": result.metadata.diff_gate.unanchored,
        # #2720: the per-PR questions the chunks reviewed against, and whether
        # the pass that wrote them saw the whole diff.
        "generated_questions": list(result.metadata.generated_questions),
        "questions_diff_trimmed": result.metadata.questions_diff_trimmed,
    }
    if result.metadata.synthesis is not None:
        payload["synthesis"] = result.metadata.synthesis.to_dict()
    if result.metadata.verification is not None:
        payload["verification"] = result.metadata.verification.to_dict()
    if result.metadata.moved_verification is not None:
        # #3466: prior findings whose location was inferred, and what the
        # verify-before-resolve check decided for them.
        payload["moved_verification"] = result.metadata.moved_verification.to_dict()
    if result.coverage is not None:
        payload["coverage"] = result.coverage.to_dict()
        payload["partial"] = result.metadata.partial
        payload["stopped_reason"] = result.metadata.stopped_reason
    return payload


def review_result_to_json(*, result: ReviewResult) -> str:
    """Serialize a review result to pretty-printed JSON.

    Args:
        result: Review result to serialize.

    Returns:
        JSON string with two-space indentation.
    """
    return json.dumps(review_result_to_dict(result=result), indent=2)


def render_review_json(*, result: ReviewResult) -> str:
    """Render review result as JSON text.

    Args:
        result: Review result to render.

    Returns:
        Pretty-printed JSON string.
    """
    return review_result_to_json(result=result)


def render_review_output(
    *,
    result: ReviewResult,
    output_format: str = "terminal",
    checklist_display: ChecklistDisplay = ChecklistDisplay.OFF,
    question_map: dict[int, str] | None = None,
) -> str | None:
    """Dispatch review output rendering by format.

    Args:
        result: Review result to render.
        output_format: ``terminal`` or ``json``.
        checklist_display: Structured checklist visibility for terminal output.
        question_map: Prompt id to question text for linked terminal display.

    Returns:
        JSON string when ``output_format`` is ``json``; otherwise ``None``.
    """
    if output_format.lower() == "json":
        return render_review_json(result=result)

    from lintro.ai.review.display import render_review_terminal

    render_review_terminal(
        result=result,
        checklist_display=checklist_display,
        question_map=question_map,
    )
    return None
