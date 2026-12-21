"""Review run metadata."""

from __future__ import annotations

from dataclasses import dataclass, field

from lintro.ai.providers.reported_model import ReportedModel
from lintro.ai.review.diff_gate import DiffGateCounts
from lintro.ai.review.enums.coverage_degradation_reason import (
    NARRATIVE_DEGRADATION_REASONS,
    SYNTHESIS_DEGRADATION_REASONS,
    CoverageDegradationReason,
)
from lintro.ai.review.models.coverage_degradation import CoverageDegradation
from lintro.ai.review.models.moved_verification import (
    MovedVerdictEntry,
    MovedVerificationSummary,
)
from lintro.ai.review.models.review_timings import ReviewTimings
from lintro.ai.review.models.scrubbed_file import ScrubbedFile
from lintro.ai.review.models.skipped_file import SkippedFile
from lintro.ai.review.models.synthesis_outcome import SynthesisOutcome
from lintro.ai.review.models.verification_outcome import VerificationSummary


@dataclass(frozen=True, slots=True)
class ReviewMetadata:
    """Metadata describing an AI review run.

    Attributes:
        model (str): Model identifier used for the review.
        provider (str): Provider name (anthropic, openai, etc.).
        context_window (int): Model context window in tokens.
        depth (int): Review depth level (1-3).
        chunks_total (int): Total semantic chunks processed.
        chunks_current (int): Chunks included in this result view.
        files_reviewed (int): Number of changed files included in review.
        files_total (int): Total changed files in the diff.
        checklist_items (int): Number of checklist items in the prompt.
        token_usage (dict[str, int]): Aggregated token usage counters.
        cost_estimate_usd (float): Estimated cost in USD.
        base_ref (str): Base git ref for the diff.
        head_ref (str): Head git ref for the diff.
        timestamp (str): ISO 8601 UTC timestamp of the review run.
        strictness (str): Sensitivity preset (focused, balanced, thorough).
        token_usage_estimated (bool): True when token counts were estimated
            locally (e.g. CLI transport) rather than reported by the provider.
            Drives ``~`` / exact labeling in the posted PR comment.
        partial (bool): True when the review stopped before every chunk was
            reviewed (e.g. cost cap reached mid-run).
        chunks_reviewed (int): Number of chunks actually reviewed. Equals
            ``chunks_total`` for a complete review; smaller when ``partial``.
        stopped_reason (str): Human-readable reason a partial review stopped
            (e.g. "cost cap"). Empty for a complete review.
        duration_seconds (float): Wall-clock duration of the review run.
        transport (str): Transport used for the review (``api`` or ``cli``).
            Empty for legacy records that predate transport stamping.
        auth_mode (str): How the provider call authenticated —
            ``api_key`` or ``subscription`` (see
            ``lintro.ai.transport.AuthMode``). Empty when unknown.
        cost_basis (str): Provenance of ``cost_estimate_usd`` — ``billed``,
            ``estimated``, or ``unpriceable`` (#1923). Empty when unknown.
        provider_source (str): Provenance of ``provider`` — ``flag``,
            ``env``, ``config``, or ``default`` (#1970). Empty on legacy
            records.
        model_source (str): Provenance of ``model`` (#1970). Empty on
            legacy records.
        transport_source (str): Provenance of ``transport`` (#1970). Empty
            on legacy records.
        max_cost_usd (float | None): Effective ``ai.max_cost_usd`` ceiling
            for this run. ``None`` means uncapped (#2024). Unset on
            legacy records (same default, so they must not be labeled
            uncapped without ``max_cost_usd_source``).
        max_cost_usd_source (str): Provenance of ``max_cost_usd`` (#2024).
            Empty on legacy records.
        pr_budget_usd (float | None): ``ai.review_pr_budget_usd`` for the PR
            (#2796). ``None`` when unset: no check and no sticky line.
        pr_budget_spent_usd (float): The PR's review spend including this
            round: prior rounds' ``usage.cost`` plus ``cost_estimate_usd``.
        pr_budget_enforced (bool): Whether reaching the budget stops a round;
            False for a config-only budget on an unpriceable basis.
        phase_timings (dict[str, float]): Per-phase wall-clock seconds for
            regression visibility. Keys include ``context_collection``,
            ``provider`` (chunk + custom-agent provider calls), and
            ``parse_merge``. Kept as a flat mapping for backward
            compatibility; ``timings`` carries the full breakdown.
        diff_gate (DiffGateCounts): What the diff-bounded finding gate did
            across every chunk (#2711): outside drops, re-anchors, unanchored.
        timings (ReviewTimings | None): Full per-phase timing breakdown
            (ordered spans plus per-chunk queued/in-flight detail, #2148).
            ``None`` on legacy records and merge-only placeholders.
        generated_questions (tuple[str, ...]): The per-PR "consider" questions
            every chunk prompt carried (#2720); empty when none were generated.
        questions_diff_trimmed (bool): True when the question pass saw only a
            prefix of the PR diff because the whole diff did not fit its budget.
        delta_since (str): The prior round's head the chunk calls read the
            delta from (#2627); empty on a full round.
        delta_reason (str): :class:`~lintro.ai.review.enums.delta_reason.DeltaReason`
            value naming why the round was a delta or a full read.
        merge_base (str): ``merge-base(base, head)`` at review time, recorded
            so the next round can detect a merge from the base (#2627).
        reviewed_ranges (tuple[tuple[str, int, int], ...]): ``(path, start,
            end)`` old-side line ranges (the prior head's coordinates) a delta
            round's hunks showed for the files it narrowed; a prior finding on
            such a file outside them is carried, never resolved. Empty on a
            full round.
        relocated_findings (tuple[tuple[str, str, int, str], ...]): ``(key,
            path, line, line_sha)`` locations the round mapped prior open
            findings to (#3403), on a delta round and a full round alike
            (#3413); the matcher judges and persists each record there rather
            than at its stale stored location. A ``line_sha`` of
            ``"unmapped"``, ``"unchecked"`` or ``"base-moved"`` (#3467) holds
            the record where it was stored
            (:data:`~lintro.ai.review.models.delta_plan.LOCATION_HOLDS`).
        moved_verdicts (tuple[MovedVerdictEntry, ...]): ``(key, verdict,
            path, line, line_sha)`` for each prior open finding whose location
            was inferred and that no report matched (#3466): the provider's
            ``fixed`` / ``present`` / ``unknown`` answer, and the in-diff
            location a ``present`` answer moved it to. The matcher resolves
            such a finding only on ``fixed``.
        changed_anchors (tuple[str, ...] | None): Keys of the prior open
            findings whose anchored line git saw edited or removed since the
            head that last placed them (#3836). An in-place finding no report
            matched resolves only when listed; any other is carried open and
            unverified. ``None`` when the round did not compute it (not a
            pull request, fixtures), which keeps resolve-on-absence.
        moved_verification (MovedVerificationSummary | None): Counts for those
            findings: verified fixed, verified present, held. ``None`` when
            the round had none or never reached the completed path.
        custom_agents_run (int): Number of user-defined review agents that
            completed a pass in this run (issue #1245).
        custom_agents_skipped (int): Number of discovered agents that did not
            run because they are disabled or matched no changed file.
        reviewed_paths (tuple[str, ...]): Repository-relative paths the review
            actually looked at, in sorted order.
        skipped_files (tuple[SkippedFile, ...]): Changed files excluded from
            the review, each carrying the reason it was excluded (#1910).
        coverage_degradations (tuple[CoverageDegradation, ...]): Chunk-level
            limits that may have suppressed findings (#2003), one entry per
            limit event — an output-exhaustion split, or a failed depth
            pass — so one chunk can contribute both. Every chunk was still
            reviewed, so this is a *depth* limit and deliberately distinct
            from ``partial``, which means chunks went unreviewed. Empty for a
            clean run.
        synthesis (SynthesisOutcome | None): What the final cross-chunk
            synthesis pass did (#2269), or ``None`` when the pass did not
            run — which is the default, and every run before the pass
            existed. Surfaces render nothing at all for ``None``.
        verification (VerificationSummary | None): What the verification
            pass did (#2728): how many findings it put to the verifier and
            how many it confirmed, refuted or downgraded. ``None`` when the
            run never reached the completed path (a stopped run) or the
            result predates the pass. Surfaces render nothing for ``None``
            and nothing for a pass that selected no finding.
        endpoint (str): Host the transport was pointed at (#2867, ADR-0011
            B). Empty on legacy records and on a run that made no call.
        first_party (bool | None): Whether ``endpoint`` is the provider's
            own. ``None`` when not recorded.
        credential (str): The credential kind actually forwarded
            (:class:`~lintro.ai.enums.credential_kind.CredentialKind`).
        reported_models (tuple[ReportedModel, ...]): Every model the
            transport named as having answered, with its canonical name and
            reported provider, in first-seen order.
        unreported_models (tuple[str, ...]): Requested models of silent
            calls or carried sources; these are not reported evidence.
        model_verification (str): The
            :class:`~lintro.ai.enums.model_verification.ModelVerification`
            state; on a fully carried no-call round, the weakest state of
            its covering source rounds. Empty when neither exists.
        lane (str): The review lane the CI wrapper exported, if any.
        fallback_from (str): The lane that failed before any chunk completed
            and handed this round to its lane (ADR-0011 D, #2872), or empty.
        fallback_reason (str): The error kind that lane failed with, or empty.
        shadow_price_model (str): The first-party model whose list table
            prices a non-first-party run's shadow figure; empty means the
            requested model's own table.
        cost_reported (bool): Whether the transport reported a cost figure
            of its own, so ``list_price_shadow`` can be told from
            ``unpriceable``.
        lint_facts_note (str): Why the run had no linter facts to cite when
            a saved report was requested with ``--lint-report`` but could
            not be used — missing, oversized, or malformed (#2571). Rendered
            under the review header so a reader knows the model reviewed
            from the diff alone. Empty when facts were loaded or never asked
            for.
        diff_source (str): Source of the diff (github, local-git, or git).
        scrubbed_files (tuple[ScrubbedFile, ...]): Reviewed files whose diff
            had secret values replaced by ``[REDACTED]`` before it was sent
            (#3485), each with its redaction count, sorted by path. Empty
            when nothing was scrubbed.
        cli_isolation (str): How a ``--pr`` run kept the agent CLI from the
            PR head's configuration (#3759): ``cli-enforced``,
            ``workspace-masked`` or ``unisolated``. Empty off ``--pr`` and
            when no agent CLI read a head tree.
        agent_config_changes (tuple[str, ...]): Agent configuration files
            (hooks, rules, skills, instruction files) a ``--pr`` run's pull
            request adds or changes, found before any model ran (#3759).
    """

    model: str
    provider: str
    context_window: int
    depth: int
    chunks_total: int
    chunks_current: int
    files_reviewed: int
    files_total: int
    checklist_items: int
    token_usage: dict[str, int] = field(default_factory=dict)
    cost_estimate_usd: float = 0.0
    base_ref: str = ""
    head_ref: str = ""
    timestamp: str = ""
    strictness: str = "balanced"
    token_usage_estimated: bool = False
    partial: bool = False
    chunks_reviewed: int = 0
    stopped_reason: str = ""
    duration_seconds: float = 0.0
    transport: str = ""
    auth_mode: str = ""
    cost_basis: str = ""
    provider_source: str = ""
    model_source: str = ""
    transport_source: str = ""
    max_cost_usd: float | None = None
    max_cost_usd_source: str = ""
    pr_budget_usd: float | None = None
    pr_budget_spent_usd: float = 0.0
    pr_budget_enforced: bool = False
    phase_timings: dict[str, float] = field(default_factory=dict)
    diff_gate: DiffGateCounts = field(default_factory=DiffGateCounts)
    timings: ReviewTimings | None = None
    generated_questions: tuple[str, ...] = field(default_factory=tuple)
    questions_diff_trimmed: bool = False
    delta_since: str = ""
    delta_reason: str = ""
    merge_base: str = ""
    reviewed_ranges: tuple[tuple[str, int, int], ...] = field(default_factory=tuple)
    relocated_findings: tuple[tuple[str, str, int, str], ...] = field(
        default_factory=tuple,
    )
    moved_verdicts: tuple[MovedVerdictEntry, ...] = field(default_factory=tuple)
    changed_anchors: tuple[str, ...] | None = None
    moved_verification: MovedVerificationSummary | None = None
    custom_agents_run: int = 0
    custom_agents_skipped: int = 0
    reviewed_paths: tuple[str, ...] = field(default_factory=tuple)
    skipped_files: tuple[SkippedFile, ...] = field(default_factory=tuple)
    coverage_degradations: tuple[CoverageDegradation, ...] = field(
        default_factory=tuple,
    )
    synthesis: SynthesisOutcome | None = None
    verification: VerificationSummary | None = None
    endpoint: str = ""
    first_party: bool | None = None
    credential: str = ""
    reported_models: tuple[ReportedModel, ...] = field(default_factory=tuple)
    unreported_models: tuple[str, ...] = field(default_factory=tuple)
    model_verification: str = ""
    lane: str = ""
    fallback_from: str = ""
    fallback_reason: str = ""
    shadow_price_model: str = ""
    cost_reported: bool = False
    lint_facts_note: str = ""
    diff_source: str = ""
    scrubbed_files: tuple[ScrubbedFile, ...] = field(default_factory=tuple)
    cli_isolation: str = ""
    agent_config_changes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def findings_coverage_complete(self) -> bool:
        """Return whether the run's per-file finding depth was limited.

        "Complete" means no chunk was split and re-reviewed after output
        exhaustion, no file's diff was cut, no split half was lost and no
        optional depth pass failed. The cross-chunk synthesis reasons do not
        count (#2702): findings coverage is per file and every file was
        reviewed at depth whether or not the whole-PR narrative pass saw all
        of it; a truncated or failed synthesis is a narrative degradation,
        reported through :attr:`synthesis_degraded` and the synthesis note,
        because what it can miss is cross-chunk duplicate merging and
        cross-file findings, not per-file coverage (#2269). There is no
        per-call findings cap to hit (lintro-ops milestone 0, decision A).

        Returns:
            True when ``coverage_degradations`` holds no per-file reason.
            ``partial`` is a separate axis: a run can be complete in coverage
            depth and still have stopped early.
        """
        return all(
            item.reason in NARRATIVE_DEGRADATION_REASONS
            for item in self.coverage_degradations
        )

    @property
    def synthesis_degraded(self) -> bool:
        """Return whether the cross-chunk synthesis pass was limited.

        Returns:
            True when the run recorded a truncated or failed synthesis pass
            (#2702). Orthogonal to :attr:`findings_coverage_complete`.
        """
        return any(
            item.reason in SYNTHESIS_DEGRADATION_REASONS
            for item in self.coverage_degradations
        )

    @property
    def delegated_diff_embedded(self) -> bool:
        """Return whether a delegated-diff opt-in was not honoured.

        Returns:
            True when at least one chunk embedded the redacted diff because the
            provider's read-only tool surface cannot run ``git diff`` (#2685).
        """
        return any(
            item.reason is CoverageDegradationReason.DELEGATED_DIFF_EMBEDDED
            for item in self.coverage_degradations
        )

    @property
    def output_exhaustion_retried(self) -> bool:
        """Return whether any chunk was retried after output exhaustion.

        Returns:
            True when at least one chunk hit the provider output-token
            ceiling and had its answer re-obtained — split and re-reviewed in
            halves, or, for a single-file chunk that cannot be split, retried
            once unchanged.
        """
        return any(
            item.reason is CoverageDegradationReason.OUTPUT_EXHAUSTION_RETRIED
            for item in self.coverage_degradations
        )
