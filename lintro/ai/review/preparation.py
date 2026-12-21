"""Shared review preparation and execution for every review adapter (#2300).

``lintro review`` and the MCP ``lintro_review`` tool used to perform the same
sequence independently: collect the diff context, classify the changed files,
select and format the checklist, build the optional lint digest, resolve
sensitivity and custom agents, and finally call
:func:`~lintro.ai.review.orchestrator.run_review`. Two copies of one sequence
drift, which is exactly what epic #1972 (problem 2) records.

This module is that sequence, once:

* :class:`ReviewRunRequest` — the typed inputs a review needs, built by an
  adapter from its own argument surface (Click options, an MCP envelope).
* :func:`prepare_review` — deterministic, provider-free preparation. It reads
  git and the workspace config and returns a :class:`PreparedReview`; it never
  constructs a provider and never issues a provider call, so two adapters
  handed equal requests produce equal prepared reviews.
* :func:`execute_review` — the one call into the orchestrator, with the
  adapter's own execution policy (:class:`ReviewExecutionPolicy`) passed
  explicitly rather than hidden behind callbacks.

What stays with the adapters is policy, not preparation: Click validation and
usage errors, MCP's envelope and workspace session, terminal/JSON rendering,
GitHub posting, resume-state persistence, the MCP budget clamp, and process
exit codes. See ADR-0006 section B for the ownership table.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from lintro.ai.review import (
    classify_changed_files,
    collect_review_context,
    format_checklist_for_prompt,
    get_all_checklist_items,
    select_checklist_items,
)
from lintro.ai.review.cli_isolation import (
    PrHeadAssessment,
    assess_pr_head,
    require_isolable_origin,
)
from lintro.ai.review.diff_scope import scope_review_diff
from lintro.ai.review.enums.custom_agent_mode import CustomAgentMode
from lintro.ai.review.enums.review_strictness import ReviewStrictness
from lintro.ai.review.exceptions import known_review_head
from lintro.ai.review.lint_completeness import LintRunCounts
from lintro.ai.review.orchestrator import run_review
from lintro.ai.review.pr_head_guard import RemoveOnError
from lintro.ai.review.preparation_resolvers import (
    apply_timeout,
    build_lint_digest,
    build_lint_digest_from_report,
    lint_facts_missing_note,
    resolve_custom_agent_mode,
    resolve_custom_agents,
    resolve_review_depth,
    resolve_review_strictness,
)
from lintro.ai.review.sensitivity import resolve_sensitivity_policy
from lintro.ai.review.session import ReviewSessionOptions
from lintro.ai.transport import apply_resolved_transport

if TYPE_CHECKING:
    from pathlib import Path

    from lintro.ai.config import AIConfig
    from lintro.ai.providers.base import BaseAIProvider
    from lintro.ai.resolved_ai_config import ResolvedAIConfig
    from lintro.ai.review.custom_agents import CustomAgentSpec
    from lintro.ai.review.models import (
        ChecklistItem,
        FileClassification,
        ReviewContext,
    )
    from lintro.ai.review.models.review_result import ReviewResult
    from lintro.ai.review.models.review_state import ReviewState
    from lintro.ai.review.pr_budget import PrBudget
    from lintro.ai.review.progress import ReviewProgressCallback
    from lintro.ai.review.sensitivity import ReviewSensitivityPolicy
    from lintro.config.lintro_config import LintroConfig
    from lintro.config.review_config import ReviewSynthesisConfig, ReviewVerifyMode

__all__ = [
    "DEFAULT_EXECUTION_POLICY",
    "PreparedReview",
    "ReviewExecutionPolicy",
    "ReviewRunRequest",
    "execute_review",
    "prepare_review",
    "resolve_custom_agent_mode",
    "resolve_review_depth",
    "resolve_review_strictness",
]


@dataclass(frozen=True, slots=True)
class ReviewRunRequest:
    """One adapter's request for a review, before anything has been resolved.

    Every field is an input an adapter genuinely owns: the diff selection, the
    review shape, and the workspace the review is anchored to. The ``None``
    fields mean "not requested", and :func:`prepare_review` falls back to the
    project config for those — so a request built from an MCP envelope and one
    built from Click options resolve identically.

    Attributes:
        workspace_root: Absolute workspace root the review is anchored to.
        lintro_config: Loaded project configuration. The ``review:`` section
            supplies every default the request leaves unset.
        base: Base git ref for the diff, or None for the default branch.
        uncommitted: Review staged and unstaged working-tree changes.
        pr_number: GitHub pull request number to review, when the diff comes
            from ``gh`` rather than a local branch.
        repo: ``owner/name`` repository for the pull-request diff.
        paths: Path prefixes the review is limited to; empty means the whole
            diff.
        depth: Requested review depth (1-3), or None for ``review.depth``.
        strictness: Requested strictness preset, or None for
            ``review.strictness``.
        with_lint: Run lintro on the changed files and include a digest of
            the results in the review prompt.
        lint_report: Saved lintro JSON report to digest instead of running
            the tools (``--lint-report``, #2571). Takes precedence over
            ``with_lint``; the CLI rejects the two together.
        lint_report_missing: Why the caller has no report to pass
            (``--lint-report-missing``). Surfaces as the header's
            linter-facts note when ``lint_report`` is None.
        semantic_chunks: Force semantic chunking for this run. Config's
            ``review.force_semantic_chunking`` can enable it independently.
        timeout: Per-run API timeout override in seconds, or None.
        custom_agent_mode: How user-defined review agents participate, or
            None for ``review.custom_agents``. A caller that deliberately
            wants the built-in checklist only passes
            :attr:`CustomAgentMode.DISABLED` explicitly.
        allow_unisolated_cli: ``--allow-unisolated-cli`` (#3759). Command line
            only, never read from configuration a pull request could change.
    """

    workspace_root: Path
    lintro_config: LintroConfig
    base: str | None = None
    uncommitted: bool = False
    pr_number: int | None = None
    repo: str | None = None
    paths: tuple[str, ...] = ()
    depth: int | None = None
    strictness: str | None = None
    with_lint: bool = False
    lint_report: Path | None = None
    lint_report_missing: str | None = None
    semantic_chunks: bool = False
    timeout: float | None = None
    custom_agent_mode: CustomAgentMode | None = None
    allow_unisolated_cli: bool = False


@dataclass(frozen=True, slots=True)
class PreparedReview:
    """Everything a review run needs, resolved once and shared by both surfaces.

    Two adapters that build equal :class:`ReviewRunRequest` values over the
    same workspace must produce equal ``PreparedReview`` values — that equality
    is the parity contract ``tests/unit/ai/review/test_cli_mcp_parity.py``
    asserts. ``context_collection_seconds`` is wall-clock and is therefore
    excluded from equality while still travelling with the value.

    Attributes:
        ai_config: Effective AI configuration with the request's timeout and
            the resolved transport profile already applied.
        context: Collected review diff context.
        classifications: Domain classification per changed file.
        checklist_items: Checklist items selected for this diff.
        checklist_text: Checklist rendered for the prompt.
        depth: Effective review depth.
        strictness: Effective strictness preset.
        sensitivity: Sensitivity policy resolved from the preset and config
            overrides.
        force_semantic_chunking: Whether the single-chunk fast path is skipped.
        custom_agents: Discovered user-defined review agents.
        run_builtin_checklist: Whether the built-in checklist passes run.
        synthesis: Cross-chunk synthesis configuration (#2269).
        verify: Which findings the verification pass re-checks (#2728).
        workspace_root: Absolute workspace root the review is anchored to.
        verify_moved_findings: ``review.verify_moved_findings`` (#3466).
        lint_digest: ``--with-lint`` / ``--lint-report`` digest for the
            prompt, or None.
        lint_tool_count: Number of lint tools that ran to a complete
            verdict for the digest.
        lint_issue_count: Total issues those tools reported.
        lint_note: Why a requested ``--lint-report`` could not be used, or
            why none was passed (#2571), for the review header. Empty
            otherwise.
        lint_incomplete_count: Number of lint tools that did not run or did
            not complete (#3497); the digest names each.
        pr_head: The ``--pr`` run's agent-CLI isolation and the agent
            configuration the pull request changes (#3759), or None.
        context_collection_seconds: Wall-clock seconds spent collecting the
            diff context. Excluded from equality: it measures the run, not the
            preparation.
    """

    ai_config: AIConfig
    context: ReviewContext
    classifications: list[FileClassification]
    checklist_items: list[ChecklistItem]
    checklist_text: str
    depth: int
    strictness: ReviewStrictness
    sensitivity: ReviewSensitivityPolicy
    force_semantic_chunking: bool
    custom_agents: tuple[CustomAgentSpec, ...]
    run_builtin_checklist: bool
    synthesis: ReviewSynthesisConfig
    verify: ReviewVerifyMode
    workspace_root: Path
    verify_moved_findings: bool = True
    lint_digest: str | None = None
    lint_tool_count: int = 0
    lint_issue_count: int = 0
    lint_note: str = ""
    lint_incomplete_count: int = 0
    pr_head: PrHeadAssessment | None = None
    context_collection_seconds: float = field(default=0.0, compare=False)

    def with_max_cost_usd(self, *, max_cost_usd: float | None) -> PreparedReview:
        """Return a copy whose effective spend ceiling is ``max_cost_usd``.

        The clamp itself is adapter policy — MCP's per-call ``max_cost_usd``
        argument may only lower the operator's ceiling (ADR-0008 invariant 6) —
        but applying it must not mean rebuilding the prepared review, so the
        shared layer owns the copy.

        Args:
            max_cost_usd: The ceiling to run under, or None for uncapped.

        Returns:
            PreparedReview: A copy carrying the new ceiling.
        """
        return replace(
            self,
            ai_config=self.ai_config.model_copy(
                update={"max_cost_usd": max_cost_usd},
            ),
        )


@dataclass(frozen=True, slots=True)
class ReviewExecutionPolicy:
    """Adapter-owned knobs that are not part of deterministic preparation.

    Each field is something one surface has and the other genuinely does not:
    terminal progress, the CLI's ``--context-window`` flag, and the CLI's
    resume state and cost-cap gate. They are passed explicitly so a reader can
    see exactly where the two surfaces differ; MCP uses
    :data:`DEFAULT_EXECUTION_POLICY` unchanged.

    Attributes:
        progress: Live progress callback for terminal output.
        context_window_override: Explicit context-window size in tokens.
        prior_state: Resume state from a previous round.
        force_full: Discard carried coverage and review everything again.
        enforce_cost_cap: Honor ``ai.max_cost_usd`` and serialize chunk calls.
        pr_budget: The PR's review budget for this round (#2796), or None.
        state_pr: The PR this run's state is keyed on (#2814), or None.
    """

    progress: ReviewProgressCallback | None = None
    context_window_override: int | None = None
    prior_state: ReviewState | None = None
    force_full: bool = False
    enforce_cost_cap: bool = True
    pr_budget: PrBudget | None = None
    state_pr: int | None = None


#: The policy of a surface with no adapter-specific execution knobs. Its values
#: are exactly ``run_review``'s own defaults, so passing it changes nothing.
DEFAULT_EXECUTION_POLICY = ReviewExecutionPolicy()


def prepare_review(
    request: ReviewRunRequest,
    *,
    resolved: ResolvedAIConfig,
) -> PreparedReview:
    """Resolve everything a review run needs, without touching a provider.

    Deterministic given the workspace and the request: it reads git, the
    project config, and the resolved AI config, and it never constructs a
    provider or issues a provider call. Both adapters call it, which is what
    keeps their preparation from drifting (epic #1972, Phase 3).

    Args:
        request: The adapter's typed request.
        resolved: The effective AI configuration for this invocation, from
            :func:`~lintro.ai.effective_config.resolve_effective_ai_config`.

    Two failures propagate from the helpers this calls, and each adapter
    translates them into its own error surface rather than the shared layer
    picking one: ``ReviewContextError`` when the diff context cannot be
    collected, and ``ReviewPreparationError`` when the request resolves to a
    review that would review nothing.

    Returns:
        PreparedReview: The prepared review, ready for :func:`execute_review`.
    """
    ai_config = apply_resolved_transport(
        apply_timeout(resolved.config, timeout=request.timeout),
    )

    context_started = time.monotonic()
    context = collect_review_context(
        base=request.base,
        uncommitted=request.uncommitted,
        pr_number=request.pr_number,
        repo=request.repo,
        paths=list(request.paths) or None,
        exclude_globs=list(ai_config.exclude_paths),
        allow_unisolated_cli=request.allow_unisolated_cli,
        # Before a single file of the head is written (#3759).
        origin_gate=lambda gated: require_isolable_origin(
            context=gated,
            ai_config=ai_config,
            allow_unisolated_cli=request.allow_unisolated_cli,
        ),
    )
    context_collection_seconds = time.monotonic() - context_started
    # The PR head tree (#2733) is live from here; a preparation step that
    # raises removes it rather than leaving it to the next sweep.
    with known_review_head(context.head_ref), RemoveOnError(context.head_worktree):
        return _prepare_from_context(
            request=request,
            context=context,
            ai_config=ai_config,
            context_collection_seconds=context_collection_seconds,
        )


def _prepare_from_context(
    *,
    request: ReviewRunRequest,
    context: ReviewContext,
    ai_config: AIConfig,
    context_collection_seconds: float,
) -> PreparedReview:
    """Build the prepared review from a collected context.

    Args:
        request: The run request.
        context: The collected review context.
        ai_config: The effective AI configuration.
        context_collection_seconds: Wall-clock seconds collection took.

    Returns:
        PreparedReview: The prepared review, ready for :func:`execute_review`.
    """
    # Before anything else, and before any model or CLI runs (#3759).
    pr_head = assess_pr_head(
        context=context,
        ai_config=ai_config,
        allow_unisolated_cli=request.allow_unisolated_cli,
    )
    context = scope_review_diff(context=context, ai_config=ai_config)  # #3785
    review_config = request.lintro_config.review
    classifications = classify_changed_files(context.changed_files)
    selected_items = select_checklist_items(
        classifications=classifications,
        items=get_all_checklist_items(config=request.lintro_config),
    )
    checklist_text, _prompt_mapping = format_checklist_for_prompt(items=selected_items)

    lint_digest: str | None = None
    lint_counts = LintRunCounts(ran=0, incomplete=0, issues=0)
    lint_note = ""
    if request.lint_report is not None:
        lint_digest, lint_counts, lint_note = build_lint_digest_from_report(
            context=context,
            report_path=request.lint_report,
        )
    elif request.with_lint:
        lint_digest, lint_counts = build_lint_digest(
            context=context,
            lintro_config=request.lintro_config,
        )
    elif request.lint_report_missing:
        # No report and no tool run: the header note is the only lint surface.
        lint_note = lint_facts_missing_note(request.lint_report_missing)

    strictness = resolve_review_strictness(request)
    custom_agent_mode = resolve_custom_agent_mode(request)
    return PreparedReview(
        ai_config=ai_config,
        context=context,
        classifications=classifications,
        checklist_items=selected_items,
        checklist_text=checklist_text,
        depth=resolve_review_depth(request),
        strictness=strictness,
        sensitivity=resolve_sensitivity_policy(
            strictness=strictness,
            overrides=review_config.sensitivity,
        ),
        force_semantic_chunking=(
            request.semantic_chunks or review_config.force_semantic_chunking
        ),
        custom_agents=resolve_custom_agents(
            mode=custom_agent_mode,
            workspace_root=request.workspace_root,
            provider=ai_config.provider,
        ),
        run_builtin_checklist=custom_agent_mode != CustomAgentMode.ONLY,
        synthesis=review_config.synthesis,
        verify=review_config.verify,
        verify_moved_findings=review_config.verify_moved_findings,
        workspace_root=request.workspace_root,
        lint_digest=lint_digest,
        lint_tool_count=lint_counts.ran,
        lint_issue_count=lint_counts.issues,
        lint_note=lint_note,
        lint_incomplete_count=lint_counts.incomplete,
        pr_head=pr_head,
        context_collection_seconds=context_collection_seconds,
    )


def execute_review(
    prepared: PreparedReview,
    *,
    provider: BaseAIProvider,
    policy: ReviewExecutionPolicy = DEFAULT_EXECUTION_POLICY,
) -> ReviewResult:
    """Run the prepared review through the orchestrator facade.

    The provider is supplied by the adapter rather than built here so each
    adapter can label its own construction failures with it, but its *lifetime*
    belongs to the run: :func:`~lintro.ai.review.orchestrator.run_review_async`
    wraps the run in a :class:`~lintro.ai.review.session.ReviewSession` that
    closes this provider — and any provider a custom-agent ``model`` override
    builds — exactly once when the run ends (ADR-0006 section D, #2302). An
    adapter must not reuse the provider after this call returns.

    Args:
        prepared: The prepared review from :func:`prepare_review`.
        provider: Configured AI provider instance.
        policy: Adapter-owned execution knobs. Defaults to
            :data:`DEFAULT_EXECUTION_POLICY`, which matches the
            :class:`~lintro.ai.review.session.ReviewSessionOptions` defaults.

    Returns:
        ReviewResult: The completed review, stamped with the ``--pr`` run's
        agent-CLI isolation (#3759).
    """
    result = run_review(
        prepared.context,
        options=ReviewSessionOptions(
            provider=provider,
            ai_config=prepared.ai_config,
            depth=prepared.depth,
            checklist_items=prepared.checklist_items,
            checklist_text=prepared.checklist_text,
            classifications=prepared.classifications,
            context_window_override=policy.context_window_override,
            lint_results=prepared.lint_digest,
            lint_note=prepared.lint_note,
            progress=policy.progress,
            sensitivity=prepared.sensitivity,
            force_semantic_chunking=prepared.force_semantic_chunking,
            custom_agents=prepared.custom_agents,
            run_builtin_checklist=prepared.run_builtin_checklist,
            workspace_root=prepared.workspace_root,
            context_collection_seconds=prepared.context_collection_seconds,
            prior_state=policy.prior_state,
            force_full=policy.force_full,
            enforce_cost_cap=policy.enforce_cost_cap,
            pr_budget=policy.pr_budget,
            state_pr=policy.state_pr,
            synthesis=prepared.synthesis,
            verify=prepared.verify,
            verify_moved_findings=prepared.verify_moved_findings,
        ),
    )
    head = prepared.pr_head
    if head is None:
        return result
    return replace(
        result,
        metadata=replace(
            result.metadata,
            cli_isolation=head.isolation.value if head.isolation else "",
            agent_config_changes=head.config_changes,
        ),
    )
