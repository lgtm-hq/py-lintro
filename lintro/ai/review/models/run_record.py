"""Per-run statistics record persisted in the review state blob.

The record is composed of four value objects — :class:`RunIdentity`,
:class:`RunCoverage`, :class:`RunUsage` and :class:`RunOutcome` — but it is
persisted **flat**: :meth:`RunRecord.to_dict` emits exactly the sticky-state
keys it always has, and :meth:`RunRecord.from_dict` still reads a legacy blob
that never knew about the grouping. The nesting is an in-process shape only,
so no state blob written by an older lintro becomes unreadable and no blob
written here becomes unreadable to one.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

from lintro.ai.enums.cost_basis import CostBasis
from lintro.ai.enums.model_verification import ModelVerification
from lintro.ai.providers.reported_model import ReportedModel
from lintro.ai.review.enums.review_verdict import ReviewVerdict
from lintro.ai.review.models._coerce import coerce_float, coerce_int
from lintro.ai.review.models.degradation_record import DegradationRecord
from lintro.ai.review.models.run_coverage import RunCoverage
from lintro.ai.review.models.run_identity import RunIdentity
from lintro.ai.review.models.run_outcome import (
    CONVERGENCE_SCORE_PRECISION,
    RunOutcome,
)
from lintro.ai.review.models.run_usage import RunUsage
from lintro.ai.transport import resolve_cost_basis

__all__ = ["RunRecord"]


def _strict_bool(value: object) -> bool:
    """Return ``value`` only when it is a real boolean, else ``False``.

    A legacy blob carrying ``"false"`` as a *string* must not truthy-coerce
    into a positive flag.

    Args:
        value: Raw payload value.

    Returns:
        The boolean itself, or ``False`` for anything that is not a bool.
    """
    return value if isinstance(value, bool) else False


@dataclass(frozen=True, slots=True)
class RunRecord:
    """Statistics for one AI review round on a pull request.

    The four groups partition the ~30 facts a round records by *when they are
    known*: the identity is fixed before the review starts, coverage and usage
    are measured while it runs, and the outcome is derived from what it found.

    Attributes:
        identity: Which round this was, on which commit, run by whom.
        coverage: How much of the diff the round actually reviewed.
        usage: Wall-clock time and provider tokens the round consumed.
        outcome: Findings, verdict and recap the round produced.
    """

    identity: RunIdentity = field(default_factory=RunIdentity)
    coverage: RunCoverage = field(default_factory=RunCoverage)
    usage: RunUsage = field(default_factory=RunUsage)
    outcome: RunOutcome = field(default_factory=RunOutcome)

    def to_dict(self) -> dict[str, Any]:
        """Serialize the run record for the hidden state blob.

        The payload is flat and its key order is fixed: the groups are an
        in-process shape, and the wire format predates them.

        Returns:
            JSON-serializable mapping carrying both the v1 aggregate keys and
            the v2 additions. The optional per-round fields are omitted when
            unset, so a record that predates them round-trips byte-identically
            and keeps rendering as "unknown" rather than as zero.
        """
        identity = self.identity
        coverage = self.coverage
        usage = self.usage
        outcome = self.outcome
        payload: dict[str, Any] = {
            "round": identity.round,
            "timestamp": identity.timestamp,
            "sha": identity.sha,
            "model": identity.model,
            "provider": identity.provider,
            "transport": identity.transport,
            "auth_mode": identity.auth_mode,
            "depth": identity.depth,
            "strictness": identity.strictness,
            "files_reviewed": coverage.files_reviewed,
            "files_skipped": coverage.files_skipped,
            "checks": coverage.checks,
            "duration": round(usage.duration, 2),
            "prompt": usage.prompt,
            "completion": usage.completion,
            "total": usage.total,
            "cost": round(usage.cost, 6),
            "estimated": usage.estimated,
            "verdict": str(outcome.verdict),
            "confidence": outcome.confidence,
            "p1": outcome.p1,
            "p2": outcome.p2,
            "p3": outcome.p3,
            "questions": outcome.questions,
            "downgraded": outcome.downgraded,
            "partial": coverage.partial,
            "chunks_reviewed": coverage.chunks_reviewed,
            "chunks_total": coverage.chunks_total,
        }
        # Written only when set (truthy), in this order, so a record that
        # predates a key round-trips without it.
        optional: tuple[tuple[str, Any], ...] = (
            ("coverage_limited", coverage.coverage_limited),
            ("synthesis_degraded", coverage.synthesis_degraded),
            ("delegated_diff_embedded", coverage.delegated_diff_embedded),
            ("generated_questions", coverage.generated_questions),
            ("questions_diff_trimmed", coverage.questions_diff_trimmed),
            ("delta_since", coverage.delta_since),
            ("delta_reason", coverage.delta_reason),
            ("downgraded_p2", outcome.downgraded_p2),
            ("refuted", outcome.refuted),
            ("verified", outcome.verified),
            ("verification_cut", list(outcome.verification_cut)),
            ("verification_unanswered", outcome.verification_unanswered),
            ("verification_unselected", outcome.verification_unselected),
            ("dropped_outside_diff", outcome.dropped_outside_diff),
            ("cost_basis", usage.cost_basis),
            ("context", usage.context),
            ("merge_base", identity.merge_base),
            # Provenance (#2867). ``first_party`` is written beside
            # ``endpoint`` below because a recorded False must survive.
            ("lane", identity.lane),
            ("endpoint", identity.endpoint),
            ("credential", identity.credential),
            (
                "reported_models",
                [_reported_model_payload(model) for model in identity.reported_models],
            ),
            ("unreported_models", list(identity.unreported_models)),
            ("model_verification", identity.model_verification),
            ("fallback_from", identity.fallback_from),
            ("fallback_reason", identity.fallback_reason),
            ("cost_shadow", round(usage.cost_shadow, 6)),
            ("checkpoint", coverage.checkpoint),
        )
        payload.update({key: value for key, value in optional if value})
        if identity.first_party is not None:
            payload["first_party"] = identity.first_party
        if outcome.verification_selected is not None:
            payload["verification_selected"] = outcome.verification_selected
        if outcome.resolved is not None:
            payload["resolved"] = outcome.resolved
        if outcome.open_after is not None:
            payload["open_after"] = outcome.open_after
        if outcome.narrative:
            payload["narrative"] = outcome.narrative
        if coverage.degradations:
            payload["degradations"] = [
                record.to_dict() for record in coverage.degradations
            ]
        # A non-finite score is dropped rather than written: json.dumps would
        # emit a bare NaN/Infinity token, which is not valid JSON and would
        # make the whole state blob undecodable for every later round. Omitted
        # reads as "not measured", which is what _optional_score already
        # decodes a corrupt value back to (#2099 review).
        score = outcome.convergence_score
        if score is not None and math.isfinite(score):
            payload["convergence_score"] = round(
                score,
                CONVERGENCE_SCORE_PRECISION,
            )
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> RunRecord:
        """Rebuild a run record from an untrusted state-blob mapping.

        Missing keys fall back to defaults, so a v1 record parses cleanly and
        simply carries empty v2 fields.

        Args:
            payload: Decoded JSON mapping for one run.

        Returns:
            The parsed run record, with the flat payload split back into its
            four groups.
        """
        return cls(
            identity=_identity_from_payload(payload=payload),
            coverage=_coverage_from_payload(payload=payload),
            usage=_usage_from_payload(payload=payload),
            outcome=_outcome_from_payload(payload=payload),
        )


def _identity_from_payload(*, payload: dict[str, Any]) -> RunIdentity:
    """Parse the identity group out of a flat state-blob mapping.

    Args:
        payload: Decoded JSON mapping for one run.

    Returns:
        The parsed identity group.
    """
    return RunIdentity(
        round=coerce_int(payload.get("round"), default=1) or 1,
        timestamp=str(payload.get("timestamp", "")),
        sha=str(payload.get("sha", "")),
        model=str(payload.get("model", "")),
        provider=str(payload.get("provider", "")),
        transport=str(payload.get("transport", "")),
        auth_mode=str(payload.get("auth_mode", "")),
        depth=coerce_int(payload.get("depth")),
        strictness=str(payload.get("strictness", "")),
        merge_base=str(payload.get("merge_base", "") or ""),
        endpoint=str(payload.get("endpoint", "") or ""),
        first_party=_optional_bool(payload.get("first_party")),
        credential=str(payload.get("credential", "") or ""),
        reported_models=_reported_models(payload.get("reported_models")),
        # Omission is an older artifact; explicit null is a malformed claim
        # and parses to a disallowed blank rather than disappearing.
        unreported_models=_unreported_models(payload.get("unreported_models", [])),
        lane=str(payload.get("lane", "") or ""),
        model_verification=_parse_verification(payload=payload),
        fallback_from=str(payload.get("fallback_from", "") or ""),
        fallback_reason=str(payload.get("fallback_reason", "") or ""),
    )


#: Longest unrecognised ``model_verification`` value kept on parse.
_UNRECOGNISED_STATE_LIMIT = 32

#: The keys decision B of ADR-0011 added. A stored record carrying none of
#: them was written before the ADR, and its model claim is ``legacy``.
_PROVENANCE_KEYS = (
    "endpoint",
    "first_party",
    "credential",
    "reported_models",
    "unreported_models",
    "lane",
    "model_verification",
)


def _parse_verification(*, payload: dict[str, Any]) -> str:
    """Parse the stored verification state, assigning ``legacy`` by absence.

    Args:
        payload: Decoded JSON mapping for one run.

    Returns:
        The canonical state value; ``legacy`` for a pre-ADR-0011 record;
        empty for omitted or blank state on a provenance-bearing record,
        which the reuse gate excludes even with zero model usage. Explicit
        null reads as ``unreported``. An unrecognised value is kept in a
        bounded form rather than blanked, so a corrupt or newer value cannot
        be mistaken for a round that completed no call.
    """
    if not any(key in payload for key in _PROVENANCE_KEYS):
        return ModelVerification.LEGACY.value
    raw = payload.get("model_verification", "")
    if raw is None:
        return ModelVerification.UNREPORTED.value
    if raw == "":
        return ""
    normalized = str(raw).strip().lower()
    try:
        return ModelVerification(normalized).value
    except ValueError:
        logger.debug(f"Unrecognized model_verification in state blob: {raw!r}")
        return normalized[:_UNRECOGNISED_STATE_LIMIT] or "unrecognized"


def _optional_bool(value: Any) -> bool | None:
    """Return *value* when it is a real bool, else ``None``."""
    return value if isinstance(value, bool) else None


def _reported_model_payload(model: ReportedModel) -> dict[str, str]:
    """Serialize one reported model; empty attributes are omitted."""
    payload = {"model": model.model}
    if model.canonical and model.canonical != model.model:
        payload["canonical"] = model.canonical
    if model.provider:
        payload["provider"] = model.provider
    return payload


def _reported_models(value: Any) -> tuple[ReportedModel, ...]:
    """Parse the stored reported models, accepting bare names too."""
    if not isinstance(value, list):
        return ()
    parsed: list[ReportedModel] = []
    for item in value:
        if isinstance(item, str) and item:
            parsed.append(ReportedModel(model=item, canonical=item))
        elif isinstance(item, dict) and isinstance(item.get("model"), str):
            name = str(item["model"])
            if not name:
                continue
            canonical = item.get("canonical")
            provider = item.get("provider")
            parsed.append(
                ReportedModel(
                    model=name,
                    canonical=(
                        canonical if isinstance(canonical, str) and canonical else name
                    ),
                    provider=provider if isinstance(provider, str) else "",
                ),
            )
    return tuple(parsed)


def _string_tuple(value: Any) -> tuple[str, ...]:
    """Parse a stored list of labels, dropping anything that is not a string."""
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str) and item)


def _unreported_models(value: Any) -> tuple[str, ...]:
    """Keep silent requests; malformed claims stay disallowed, never disappear."""
    if not isinstance(value, list):
        return ("",)
    return tuple(item if isinstance(item, str) else "" for item in value)


def _coverage_from_payload(*, payload: dict[str, Any]) -> RunCoverage:
    """Parse the coverage group out of a flat state-blob mapping.

    Args:
        payload: Decoded JSON mapping for one run.

    Returns:
        The parsed coverage group.
    """
    return RunCoverage(
        files_reviewed=coerce_int(payload.get("files_reviewed")),
        files_skipped=coerce_int(payload.get("files_skipped")),
        checks=coerce_int(payload.get("checks")),
        partial=_strict_bool(payload.get("partial")),
        coverage_limited=_strict_bool(payload.get("coverage_limited")),
        chunks_reviewed=coerce_int(payload.get("chunks_reviewed")),
        chunks_total=coerce_int(payload.get("chunks_total")),
        synthesis_degraded=_strict_bool(payload.get("synthesis_degraded")),
        delegated_diff_embedded=_strict_bool(
            payload.get("delegated_diff_embedded"),
        ),
        generated_questions=coerce_int(payload.get("generated_questions")),
        questions_diff_trimmed=_strict_bool(payload.get("questions_diff_trimmed")),
        delta_since=str(payload.get("delta_since", "") or ""),
        delta_reason=str(payload.get("delta_reason", "") or ""),
        checkpoint=_strict_bool(payload.get("checkpoint")),
        degradations=_degradations_from_payload(payload=payload),
    )


def _degradations_from_payload(
    *,
    payload: dict[str, Any],
) -> tuple[DegradationRecord, ...]:
    """Parse the round's degradation records (#2803).

    Args:
        payload: Decoded JSON mapping for one run.

    Returns:
        The valid records; empty for a v5 record, which never had the key.
    """
    raw = payload.get("degradations")
    if not isinstance(raw, list):
        return ()
    parsed = (DegradationRecord.from_dict(item) for item in raw)
    return tuple(record for record in parsed if record is not None)


def _usage_from_payload(*, payload: dict[str, Any]) -> RunUsage:
    """Parse the usage group out of a flat state-blob mapping.

    Args:
        payload: Decoded JSON mapping for one run.

    Returns:
        The parsed usage group, with the cost basis derived from the legacy
        ``auth_mode`` + ``estimated`` pair when the key is absent.
    """
    # Strict bool only: a legacy blob carrying "false" as a *string* must
    # not truthy-coerce into an estimated cost basis.
    estimated = _strict_bool(payload.get("estimated"))
    if "cost_basis" in payload:
        cost_basis = _parse_cost_basis(payload.get("cost_basis"))
    else:
        # Legacy records (pre-#1923) derive provenance from auth_mode +
        # estimated so sticky consumers still get a truthful label.
        derived = resolve_cost_basis(
            auth_mode=str(payload.get("auth_mode", "")),
            estimated=estimated,
        )
        cost_basis = derived.value if derived is not None else ""
    return RunUsage(
        duration=coerce_float(payload.get("duration")),
        prompt=coerce_int(payload.get("prompt")),
        completion=coerce_int(payload.get("completion")),
        total=coerce_int(payload.get("total")),
        cost=coerce_float(payload.get("cost")),
        estimated=estimated,
        cost_basis=cost_basis,
        context=coerce_int(payload.get("context")),
        cost_shadow=coerce_float(payload.get("cost_shadow")),
    )


def _outcome_from_payload(*, payload: dict[str, Any]) -> RunOutcome:
    """Parse the outcome group out of a flat state-blob mapping.

    Args:
        payload: Decoded JSON mapping for one run.

    Returns:
        The parsed outcome group.
    """
    return RunOutcome(
        verdict=_parse_verdict(payload.get("verdict")),
        confidence=str(payload.get("confidence", "")),
        p1=coerce_int(payload.get("p1")),
        p2=coerce_int(payload.get("p2")),
        p3=coerce_int(payload.get("p3")),
        questions=coerce_int(payload.get("questions")),
        downgraded=coerce_int(payload.get("downgraded")),
        downgraded_p2=coerce_int(payload.get("downgraded_p2")),
        refuted=coerce_int(payload.get("refuted")),
        verified=coerce_int(payload.get("verified")),
        verification_cut=_string_tuple(payload.get("verification_cut")),
        verification_selected=_optional_count(payload.get("verification_selected")),
        verification_unanswered=_optional_count(payload.get("verification_unanswered"))
        or 0,
        verification_unselected=_optional_count(payload.get("verification_unselected"))
        or 0,
        dropped_outside_diff=coerce_int(payload.get("dropped_outside_diff")),
        resolved=_optional_count(payload.get("resolved")),
        open_after=_optional_count(payload.get("open_after")),
        narrative=str(payload.get("narrative", "")),
        convergence_score=_optional_score(payload.get("convergence_score")),
    )


def _parse_cost_basis(value: Any) -> str:
    """Parse a stored cost-basis label from an untrusted state blob.

    Args:
        value: Raw cost_basis value decoded from the state blob.

    Returns:
        A canonical CostBasis value string, or empty when unrecognized.
    """
    try:
        return CostBasis(str(value).lower()).value
    except ValueError:
        logger.debug("Unrecognized stored cost_basis {!r}; leaving empty", value)
        return ""


def _optional_count(value: Any) -> int | None:
    """Parse a count that may be absent from a legacy record.

    Args:
        value: Raw value decoded from the state blob, or ``None`` when the key
            was never written.

    Returns:
        The parsed count, or ``None`` when the key is absent. A present but
        unparsable value also yields ``None``: rendering "unknown" is honest,
        whereas coercing it to zero would claim the round fixed nothing.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float | str):
        try:
            return max(int(float(value)), 0)
        except (TypeError, ValueError, OverflowError):
            # ``int(float("inf"))`` raises OverflowError, and a corrupted blob
            # must degrade to "unknown" rather than abort the whole decode.
            return None
    return None


def _optional_score(value: Any) -> float | None:
    """Parse a convergence score that may be absent from a legacy record.

    Args:
        value: Raw value decoded from the state blob, or ``None`` when the key
            was never written.

    Returns:
        The parsed score, or ``None`` when the key is absent or unusable. A
        corrupted value degrades to "not measured" rather than to ``0.0``: a
        zero is the strongest possible evidence of convergence, and inventing
        one from bad data would stop re-reviewing a PR that still has open
        blockers. Negative values are impossible by construction, so they are
        rejected the same way.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float | str):
        try:
            parsed = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(parsed) or parsed < 0:
            return None
        return round(parsed, CONVERGENCE_SCORE_PRECISION)
    return None


def _parse_verdict(value: Any) -> ReviewVerdict:
    """Parse a stored verdict label from an untrusted state blob.

    An unrecognized label must never fail open: reporting ``READY`` for a
    corrupted or renamed value would fabricate a clean bill of health for a run
    that may have been blocked. The neutral middle value is used instead, and
    the anomaly is logged.

    Args:
        value: Raw verdict value decoded from the state blob.

    Returns:
        The parsed verdict, or ``CHANGES_REQUESTED`` when unrecognized or
        absent. A v1 record carries no verdict key at all, so that absence is
        treated as the same neutral fallback without logging — it is expected
        on every migrated legacy run, not an anomaly.
    """
    if value is None:
        return ReviewVerdict.CHANGES_REQUESTED
    try:
        return ReviewVerdict(str(value).lower())
    except ValueError:
        logger.debug(
            f"Unrecognized stored review verdict {value!r}; treating as "
            f"{ReviewVerdict.CHANGES_REQUESTED}",
        )
        return ReviewVerdict.CHANGES_REQUESTED
