"""AI fix pipeline: generate, classify, apply, validate, post-summary."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger as loguru_logger

from lintro.ai.apply import apply_fixes
from lintro.ai.audit import write_audit_log
from lintro.ai.budget import CostBudget
from lintro.ai.checkpoints import checkpoint_ref_exists
from lintro.ai.display import render_fixes, render_summary, render_validation
from lintro.ai.enums import ConfidenceLevel
from lintro.ai.exceptions import AINotAvailableError
from lintro.ai.fix import generate_fixes_from_params
from lintro.ai.fix_params import FixGenParams
from lintro.ai.interactive import review_fixes_interactive
from lintro.ai.metadata import (
    attach_fix_suggestions_metadata,
    attach_fixed_count_metadata,
    attach_telemetry_metadata,
    attach_validation_counts_metadata,
)
from lintro.ai.refinement import refine_unverified_fixes
from lintro.ai.risk import is_safe_style_fix
from lintro.ai.summary import generate_post_fix_summary
from lintro.ai.telemetry import AITelemetry
from lintro.ai.undo import UndoState, diff_undo, prepare_fix_batch
from lintro.ai.validation import ValidationResult, validate_applied_fixes, verify_fixes
from lintro.enums.output_format import OutputFormat

if TYPE_CHECKING:
    from lintro.ai.config import AIConfig
    from lintro.ai.models import AIFixSuggestion
    from lintro.ai.providers.base import BaseAIProvider
    from lintro.models.core.tool_result import ToolResult
    from lintro.parsers.base_issue import BaseIssue
    from lintro.utils.console.logger import ThreadSafeConsoleLogger


def _confidence_numeric(value: ConfidenceLevel | str) -> int:
    """Return numeric ordering for a confidence value (3=high, 2=medium, 1=low)."""
    try:
        return ConfidenceLevel(value).numeric_order
    except ValueError:
        return 1


async def _generate_all_suggestions(
    by_tool: dict[str, tuple[ToolResult, list[BaseIssue]]],
    provider: BaseAIProvider,
    ai_config: AIConfig,
    logger: ThreadSafeConsoleLogger,
    workspace_root: Path,
    is_json: bool,
    telemetry: AITelemetry,
    budget: CostBudget,
) -> list[AIFixSuggestion]:
    """Iterate tools, generate fix suggestions, and collect telemetry.

    Args:
        by_tool: Issues grouped by tool name with their tool result.
        provider: AI provider instance.
        ai_config: AI configuration.
        logger: Console logger for progress output.
        workspace_root: Workspace root path.
        is_json: Whether output is JSON (suppresses console progress).
        telemetry: Telemetry accumulator to update.
        budget: Session cost budget tracker, optionally uncapped.

    Returns:
        All generated fix suggestions across tools.
    """
    all_suggestions: list[AIFixSuggestion] = []
    remaining_budget = ai_config.max_fix_attempts

    total_fix_issues = sum(len(issues) for _, issues in by_tool.values())
    if not is_json and total_fix_issues > 0:
        logger.console_output(
            f"  AI: generating fixes for {total_fix_issues} issues...",
        )

    def _progress_callback(completed: int, total: int) -> None:
        if not is_json:
            logger.console_output(
                f"  AI: generating fixes... {completed}/{total}",
            )

    for tool_name, (result, issues) in by_tool.items():
        if remaining_budget <= 0:
            break
        if not issues:
            continue
        budget.check()

        loguru_logger.debug(
            f"AI fix: {tool_name} has {len(issues)} issues, budget={remaining_budget}",
        )

        response_costs: list[float] = []
        fix_params = FixGenParams(
            tool_name=tool_name,
            workspace_root=workspace_root,
            max_issues=remaining_budget,
            max_workers=ai_config.max_parallel_calls,
            max_tokens=ai_config.max_tokens,
            max_retries=ai_config.max_retries,
            timeout=ai_config.api_timeout,
            context_lines=ai_config.context_lines,
            base_delay=ai_config.retry_base_delay,
            max_delay=ai_config.retry_max_delay,
            backoff_factor=ai_config.retry_backoff_factor,
            max_prompt_tokens=ai_config.max_prompt_tokens,
            enable_cache=ai_config.enable_cache,
            cache_ttl=ai_config.cache_ttl,
            cache_max_entries=ai_config.cache_max_entries,
            progress_callback=_progress_callback,
            fallback_models=ai_config.fallback_models,
            sanitize_mode=ai_config.sanitize_mode,
            ai_config=ai_config,
            cost_callback=response_costs.append,
            telemetry=telemetry,
        )
        try:
            suggestions = await generate_fixes_from_params(issues, provider, fix_params)
        finally:
            # Settle observed responses even if generation exits exceptionally.
            tool_cost = sum(response_costs)
            budget.record(tool_cost)
        for suggestion in suggestions:
            if not suggestion.tool_name:
                suggestion.tool_name = tool_name
        remaining_budget -= len(issues[:remaining_budget])

        if ai_config.verbose:
            loguru_logger.info(
                f"AI fix: {tool_name} generated {len(suggestions)} suggestions",
            )

        if ai_config.verbose:
            loguru_logger.info(
                f"AI fix: {tool_name} cost=${tool_cost:.6f}, "
                f"cumulative=${telemetry.total_cost_usd:.6f}",
            )

        all_suggestions.extend(suggestions)

        if suggestions:
            attach_fix_suggestions_metadata(result, suggestions)

    return all_suggestions


def _filter_by_confidence(
    all_suggestions: list[AIFixSuggestion],
    ai_config: AIConfig,
) -> list[AIFixSuggestion]:
    """Apply confidence threshold filter and log diagnostics."""
    threshold = _confidence_numeric(ai_config.min_confidence)
    filtered = [
        s for s in all_suggestions if _confidence_numeric(s.confidence) >= threshold
    ]

    if ai_config.verbose and filtered:
        confidence_counts: dict[str, int] = {}
        risk_counts: dict[str, int] = {}
        for s in filtered:
            confidence_counts[s.confidence] = confidence_counts.get(s.confidence, 0) + 1
            risk_label = s.risk_level or "unclassified"
            risk_counts[risk_label] = risk_counts.get(risk_label, 0) + 1
        loguru_logger.info(
            f"AI fix: confidence breakdown: {confidence_counts}",
        )
        loguru_logger.info(
            f"AI fix: risk breakdown: {risk_counts}",
        )

    return filtered


def _report_checkpoints(
    undo_states: list[UndoState | None],
    logger: ThreadSafeConsoleLogger,
    is_json: bool,
) -> None:
    """Print how to inspect or undo what this run changed.

    Only git-backed checkpoints are reported: they outlive the process, so
    ``git diff <ref>`` and ``git restore --source=<ref> --worktree -- <path>``
    remain usable after lintro exits. A checkpoint whose diff is empty changed
    nothing and is silently skipped.

    Args:
        undo_states: Rollback handles captured during this run, in order.
        logger: Console logger.
        is_json: Whether stdout is reserved for a machine-readable document.
    """
    if is_json:
        return
    for state in undo_states:
        if state is None or state.kind != "git" or state.checkpoint is None:
            continue
        if not checkpoint_ref_exists(state.checkpoint):
            continue
        try:
            changed = diff_undo(state)
        except Exception as exc:
            loguru_logger.debug(f"Checkpoint diff unavailable: {exc}")
            continue
        if not changed.strip():
            continue
        logger.console_output(
            f"  AI: checkpoint {state.checkpoint.ref} "
            "(git diff <ref> to review, "
            "git restore --source=<ref> --worktree -- <path> to undo)",
        )


def _apply_or_review(
    all_suggestions: list[AIFixSuggestion],
    ai_config: AIConfig,
    logger: ThreadSafeConsoleLogger,
    is_json: bool,
    workspace_root: Path,
) -> tuple[int, int, list[AIFixSuggestion]]:
    """Auto-apply safe fixes, then auto-apply or interactively review the rest.

    Returns (applied, rejected, applied_suggestions).
    """
    applied = 0
    rejected = 0
    applied_suggestions: list[AIFixSuggestion] = []
    safe_suggestions = [s for s in all_suggestions if is_safe_style_fix(s)]
    risky_suggestions = [s for s in all_suggestions if not is_safe_style_fix(s)]
    safe_failed = 0
    safe_fast_path_applied = False
    retention = ai_config.checkpoint_retention
    undo_states: list[UndoState | None] = []

    # Fast path: auto-apply deterministic style-only fixes when non-interactive.
    if (
        ai_config.auto_apply_safe_fixes
        and safe_suggestions
        and (is_json or not sys.stdin.isatty())
    ):
        safe_fast_path_applied = True
        undo_state = prepare_fix_batch(
            safe_suggestions,
            workspace_root,
            retention=retention,
        )
        undo_states.append(undo_state)
        applied_safe = apply_fixes(
            safe_suggestions,
            workspace_root=workspace_root,
            auto_apply=True,
            search_radius=ai_config.fix_search_radius,
        )
        applied_suggestions.extend(applied_safe)
        applied += len(applied_safe)
        safe_failed = len(safe_suggestions) - len(applied_safe)
        if not is_json:
            msg = (
                f"  AI: auto-applied {len(applied_safe)}/{len(safe_suggestions)}"
                f" safe-style fixes"
            )
            if safe_failed:
                msg += f" ({safe_failed} failed)"
            logger.console_output(msg)

    if ai_config.auto_apply:
        auto_apply_candidates = (
            risky_suggestions if safe_fast_path_applied else all_suggestions
        )
        undo_state = prepare_fix_batch(
            auto_apply_candidates,
            workspace_root,
            retention=retention,
        )
        undo_states.append(undo_state)
        auto_applied = apply_fixes(
            auto_apply_candidates,
            workspace_root=workspace_root,
            auto_apply=True,
            search_radius=ai_config.fix_search_radius,
        )
        applied_suggestions.extend(auto_applied)
        applied += len(auto_applied)
        rejected = len(auto_apply_candidates) - len(auto_applied) + safe_failed
        if not is_json:
            logger.console_output(
                f"  AI: auto-applied {applied}/{len(all_suggestions)} fixes",
            )
    elif not is_json:
        review_candidates = (
            risky_suggestions if safe_fast_path_applied else all_suggestions
        )
        undo_state = prepare_fix_batch(
            review_candidates,
            workspace_root,
            retention=retention,
        )
        undo_states.append(undo_state)
        accepted_count, rejected_count, interactive_applied = review_fixes_interactive(
            review_candidates,
            validate_after_group=ai_config.validate_after_group,
            workspace_root=workspace_root,
            search_radius=ai_config.fix_search_radius,
            undo_state=undo_state,
        )
        applied += accepted_count
        rejected += rejected_count + safe_failed
        applied_suggestions.extend(interactive_applied)

    _report_checkpoints(undo_states, logger, is_json)
    return applied, rejected, applied_suggestions


async def _verify_and_refine(
    applied_suggestions: list[AIFixSuggestion],
    by_tool: dict[str, tuple[ToolResult, list[BaseIssue]]],
    provider: BaseAIProvider,
    ai_config: AIConfig,
    logger: ThreadSafeConsoleLogger,
    is_json: bool,
    workspace_root: Path,
    telemetry: AITelemetry,
    budget: CostBudget,
) -> ValidationResult | None:
    """Verify applied fixes and attempt refinement for unverified ones.

    Returns the ValidationResult (or None).
    """
    validation = verify_fixes(
        applied_suggestions=applied_suggestions,
        by_tool=by_tool,
        workspace_root=workspace_root,
    )
    if not is_json and validation and (validation.verified or validation.unverified):
        val_output = render_validation(validation)
        if val_output:
            logger.console_output(val_output)

    if (
        validation
        and validation.unverified > 0
        and ai_config.max_refinement_attempts >= 1
    ):
        response_costs: list[float] = []
        try:
            refined, refinement_cost = await refine_unverified_fixes(
                applied_suggestions=applied_suggestions,
                validation=validation,
                provider=provider,
                ai_config=ai_config,
                workspace_root=workspace_root,
                cost_callback=response_costs.append,
                telemetry=telemetry,
            )
        finally:
            # A later refinement failure must not discard earlier responses.
            budget.record(sum(response_costs))
        if refined:
            re_validation = validate_applied_fixes(
                refined,
                workspace_root=workspace_root,
            )
            if re_validation:
                validation.verified += re_validation.verified
                validation.unverified -= re_validation.verified
                # Merge per-tool counters from refinement re-validation
                for tool, count in re_validation.verified_by_tool.items():
                    validation.verified_by_tool[tool] = (
                        validation.verified_by_tool.get(tool, 0) + count
                    )
                    # Decrease unverified for the same tool accordingly
                    if tool in validation.unverified_by_tool:
                        validation.unverified_by_tool[tool] = max(
                            0,
                            validation.unverified_by_tool[tool] - count,
                        )
                if not is_json and re_validation.verified:
                    logger.console_output(
                        f"  AI: refinement verified "
                        f"{re_validation.verified} additional fix(es)",
                    )
            if ai_config.verbose:
                loguru_logger.info(
                    f"AI fix: refinement cost=${refinement_cost:.6f}",
                )

    return validation


async def run_fix_pipeline(
    *,
    fix_issues: list[tuple[ToolResult, BaseIssue]],
    provider: BaseAIProvider,
    ai_config: AIConfig,
    logger: ThreadSafeConsoleLogger,
    output_format: str,
    workspace_root: Path,
    all_results: list[ToolResult],
    budget: CostBudget | None = None,
) -> tuple[int, int, list[AIFixSuggestion]]:
    """Generate and optionally apply AI fix suggestions across all tools.

    This is the main fix pipeline that:
    1. Groups issues by tool and generates fix suggestions
    2. Classifies fixes as safe-style or behavioral-risk
    3. Auto-applies safe fixes in non-interactive mode
    4. Presents risky fixes for interactive review
    5. Re-runs tools to verify fixes
    6. Generates post-fix summary

    Args:
        fix_issues: List of (tool_result, issue) pairs to fix.
        provider: AI provider instance.
        ai_config: AI configuration.
        logger: Console logger for output.
        output_format: Output format string.
        workspace_root: Workspace root path.
        all_results: Required owning run list receiving validated rerun replacements.
        budget: Session cost budget tracker. Omission creates a fresh
            unlimited tracker for this pipeline run.

    Returns:
        Tuple of (fixes_applied, fixes_failed).

    Raises:
        BaseException: Whatever verification, refinement or the post-fix
            summary raised once fixes were applied, re-raised unchanged after
            the run was recorded.
    """
    budget = budget if budget is not None else CostBudget()
    telemetry = AITelemetry()

    by_tool: dict[str, tuple[ToolResult, list[BaseIssue]]] = {}
    for result, issue in fix_issues:
        if result.name not in by_tool:
            by_tool[result.name] = (result, [])
        by_tool[result.name][1].append(issue)
    original_by_tool = {name: result for name, (result, _) in by_tool.items()}

    is_json = output_format.lower() == OutputFormat.JSON

    # Step 1: Generate suggestions across all tools
    all_suggestions = await _generate_all_suggestions(
        by_tool,
        provider,
        ai_config,
        logger,
        workspace_root,
        is_json,
        telemetry,
        budget,
    )

    # Step 2: Apply confidence threshold filter
    total_generated = len(all_suggestions)
    all_suggestions = _filter_by_confidence(all_suggestions, ai_config)

    if not all_suggestions:
        telemetry.successful_fixes = 0
        telemetry.failed_fixes = total_generated
        await asyncio.to_thread(
            write_audit_log,
            workspace_root,
            [],
            0,
            telemetry.total_cost_usd,
        )
        attach_telemetry_metadata(
            [r for r, _ in by_tool.values()],
            telemetry,
        )
        return (0, 0, [])

    # Dry-run mode: display fixes but do not apply them
    if ai_config.dry_run:
        if not is_json:
            rendered = render_fixes(
                all_suggestions,
                show_cost=ai_config.show_cost_estimate,
            )
            if rendered:
                logger.console_output(rendered)
            logger.console_output(
                "  AI: dry-run mode — fixes displayed but not applied",
            )
        return (0, 0, all_suggestions)

    # Step 3: Apply or review fixes
    applied, rejected, applied_suggestions = _apply_or_review(
        all_suggestions,
        ai_config,
        logger,
        is_json,
        workspace_root,
    )

    telemetry.successful_fixes = applied
    telemetry.failed_fixes = total_generated - applied

    # Fixes are on disk from here: whatever verification or the summary
    # raises, the audit log and telemetry still record them, and a failure
    # to record never replaces that error (#3494).
    try:
        # Step 4: Verify and refine applied fixes
        validation = None
        if applied_suggestions:
            validation = await _verify_and_refine(
                applied_suggestions,
                by_tool,
                provider,
                ai_config,
                logger,
                is_json,
                workspace_root,
                telemetry,
                budget,
            )

        # Publish after verification/refinement returns normally. An earlier exception
        # leaves the owning list's original result envelopes in place.
        _publish_verified_results(
            all_results,
            by_tool,
            original_by_tool,
            applied_suggestions,
            validation,
        )

        await _post_fix_summary(
            applied=applied,
            rejected=rejected,
            validation=validation,
            applied_suggestions=applied_suggestions,
            by_tool=by_tool,
            fix_issues=fix_issues,
            provider=provider,
            ai_config=ai_config,
            logger=logger,
            is_json=is_json,
            workspace_root=workspace_root,
        )
    except BaseException:
        await _record_fix_run(
            workspace_root=workspace_root,
            applied_suggestions=applied_suggestions,
            rejected=rejected,
            telemetry=telemetry,
            by_tool=by_tool,
            raise_failures=False,
        )
        raise
    await _record_fix_run(
        workspace_root=workspace_root,
        applied_suggestions=applied_suggestions,
        rejected=rejected,
        telemetry=telemetry,
        by_tool=by_tool,
        raise_failures=True,
    )

    return (applied, len(all_suggestions) - applied, applied_suggestions)


async def _record_fix_run(
    *,
    workspace_root: Path,
    applied_suggestions: list[AIFixSuggestion],
    rejected: int,
    telemetry: AITelemetry,
    by_tool: dict[str, tuple[ToolResult, list[BaseIssue]]],
    raise_failures: bool,
) -> None:
    """Write the audit log and attach telemetry, each independently.

    Each step runs even when the other fails, and each failure is logged as
    a warning naming what could not be recorded. With ``raise_failures`` the
    first failure is re-raised after both steps ran, which keeps main's
    outcome for a run that otherwise succeeded: an audit log that cannot be
    written fails the run, though telemetry is still attached. Without it (an
    exception is already in flight), nothing is raised, so the original error
    reaches the caller (#3494).

    Args:
        workspace_root: Workspace root receiving the audit log.
        applied_suggestions: Successfully applied AI suggestions.
        rejected: Number of fixes rejected.
        telemetry: Telemetry for this run.
        by_tool: Current per-tool results receiving the telemetry metadata.
        raise_failures: Whether to re-raise the first failure.

    Raises:
        Exception: The audit failure, else the telemetry failure, only when
            ``raise_failures``.
    """
    audit_failed = False
    try:
        # Audit-log writing takes a blocking inter-process file lock (with a
        # sleep-based retry on Windows), so it runs off the event loop.
        await asyncio.to_thread(
            write_audit_log,
            workspace_root,
            applied_suggestions,
            rejected,
            telemetry.total_cost_usd,
        )
    except Exception as exc:
        audit_failed = True
        loguru_logger.warning(f"AI audit log could not be written: {exc}")
        if raise_failures:
            raise
    finally:
        try:
            attach_telemetry_metadata([r for r, _ in by_tool.values()], telemetry)
        except Exception as exc:
            loguru_logger.warning(f"AI telemetry could not be attached: {exc}")
            # Never replace the audit failure already propagating.
            if raise_failures and not audit_failed:
                raise


async def _post_fix_summary(
    *,
    applied: int,
    rejected: int,
    validation: ValidationResult | None,
    applied_suggestions: list[AIFixSuggestion],
    by_tool: dict[str, tuple[ToolResult, list[BaseIssue]]],
    fix_issues: list[tuple[ToolResult, BaseIssue]],
    provider: BaseAIProvider,
    ai_config: AIConfig,
    logger: ThreadSafeConsoleLogger,
    is_json: bool,
    workspace_root: Path,
) -> None:
    """Render the post-fix summary, best-effort.

    The fixes are already applied and verified when this runs, so a provider
    that has become unavailable is reported as a warning rather than raised:
    raising here would turn a successful fix run into an AI error with
    nothing recorded (#3494).

    Args:
        applied: Number of fixes applied.
        rejected: Number of fixes rejected.
        validation: Verification counts, when a check could run.
        applied_suggestions: Successfully applied AI suggestions.
        by_tool: Current per-tool results after verification.
        fix_issues: The (tool_result, issue) pairs the run started from.
        provider: AI provider instance.
        ai_config: AI configuration.
        logger: Console logger for output.
        is_json: Whether stdout is reserved for a machine-readable document.
        workspace_root: Workspace root path.
    """
    # Only when validation confirms outcomes.
    if is_json or validation is None or (applied == 0 and rejected == 0):
        return
    applied_for_summary = applied
    if validation.verified or validation.unverified:
        applied_for_summary = validation.verified

    # Applied fixes use the de-duplicated replacements in by_tool.
    # Without applied suggestions, verification/refinement did not run,
    # so fix_issues still holds current results with no rerun replacements.
    if applied_suggestions:
        unique_results: list[ToolResult] | None = [
            result for result, _ in by_tool.values()
        ]
    else:
        unique_results = _unique_results_from_fix_issues(fix_issues)
    if not unique_results:
        return

    try:
        post_summary = await generate_post_fix_summary(
            applied=applied_for_summary,
            rejected=rejected,
            remaining_results=unique_results,
            provider=provider,
            ai_config=ai_config,
            max_tokens=ai_config.max_tokens,
            workspace_root=workspace_root,
            timeout=ai_config.api_timeout,
            max_retries=ai_config.max_retries,
            base_delay=ai_config.retry_base_delay,
            max_delay=ai_config.retry_max_delay,
            backoff_factor=ai_config.retry_backoff_factor,
            fallback_models=ai_config.fallback_models,
        )
    except AINotAvailableError as exc:
        # WARNING reaches the console sink, so the reason is visible.
        loguru_logger.warning(f"AI post-fix summary skipped: {exc}")
        return
    if post_summary:
        output = render_summary(
            post_summary,
            show_cost=ai_config.show_cost_estimate,
        )
        if output:
            logger.console_output(output)


def _publish_verified_results(
    results: list[ToolResult],
    by_tool: dict[str, tuple[ToolResult, list[BaseIssue]]],
    original_by_tool: dict[str, ToolResult],
    applied_suggestions: list[AIFixSuggestion],
    validation: ValidationResult | None,
) -> None:
    """Publish validated rerun replacements and their separate AI fix counts.

    Args:
        results: Owning run list supplied by the orchestrator.
        by_tool: Current per-tool results after verification.
        original_by_tool: Original result identities selected for each tool.
        applied_suggestions: Successfully applied AI suggestions.
        validation: Verification counts, when a check could run.
    """
    for index, result in enumerate(results):
        if result is original_by_tool.get(result.name):
            results[index] = by_tool[result.name][0]
    applied_by_tool: dict[str, int] = {}
    for suggestion in applied_suggestions:
        if not suggestion.tool_name:
            continue
        applied_by_tool[suggestion.tool_name] = (
            applied_by_tool.get(suggestion.tool_name, 0) + 1
        )
    for tool_name, (result, _issues) in by_tool.items():
        attach_fixed_count_metadata(
            result=result,
            fixed_count=applied_by_tool.get(tool_name, 0),
        )
        attach_validation_counts_metadata(
            result,
            verified_count=(
                validation.verified_by_tool.get(tool_name, 0) if validation else 0
            ),
            unverified_count=(
                validation.unverified_by_tool.get(tool_name, 0) if validation else 0
            ),
        )


def _unique_results_from_fix_issues(
    fix_issues: list[tuple[ToolResult, BaseIssue]],
) -> list[ToolResult]:
    """Return unique tool results preserving first-seen order."""
    remaining_results = [result for result, _ in fix_issues]
    seen: set[str] = set()
    unique_results: list[ToolResult] = []
    for result in remaining_results:
        if result.name in seen:
            continue
        seen.add(result.name)
        unique_results.append(result)
    return unique_results
