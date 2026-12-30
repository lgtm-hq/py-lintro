"""Multi-turn fix refinement for unverified AI fixes.

When validation shows that an applied fix did not resolve the original
issue, this module reverts the fix, generates a refined suggestion using
the refinement prompt (which includes the previous attempt and the
validation error), applies the refined fix, and returns it for
re-validation.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from lintro.ai.apply import apply_fixes
from lintro.ai.exceptions import AITurnLimitError
from lintro.ai.fix import _call_fix_ai
from lintro.ai.fix_context import extract_context, read_file_safely
from lintro.ai.fix_parsing import AIFixParseError, parse_fix_response
from lintro.ai.paths import resolve_workspace_file, to_provider_path
from lintro.ai.prompts import REFINEMENT_PROMPT_TEMPLATE
from lintro.ai.sanitize import make_boundary_marker, sanitize_code_content
from lintro.ai.secrets import redact_secrets

if TYPE_CHECKING:
    from lintro.ai.config import AIConfig
    from lintro.ai.models import AIFixSuggestion
    from lintro.ai.providers.base import BaseAIProvider
    from lintro.ai.telemetry import AITelemetry
    from lintro.ai.validation import ValidationResult


def _revert_fix(
    suggestion: AIFixSuggestion,
    workspace_root: Path,
    *,
    search_radius: int = 5,
) -> bool:
    """Revert an applied fix by replacing suggested_code back with original_code.

    Args:
        suggestion: The applied suggestion to revert.
        workspace_root: Workspace root for path resolution.
        search_radius: Max lines above/below the target line to search.

    Returns:
        True if the revert succeeded.
    """
    from lintro.ai.models import AIFixSuggestion as _Suggestion

    # Build a "reverse" suggestion: swap original and suggested code
    reverse = _Suggestion(
        file=suggestion.file,
        line=suggestion.line,
        code=suggestion.code,
        original_code=suggestion.suggested_code,
        suggested_code=suggestion.original_code,
    )
    applied = apply_fixes(
        [reverse],
        workspace_root=workspace_root,
        auto_apply=True,
        search_radius=search_radius,
    )
    return len(applied) > 0


async def refine_unverified_fixes(
    *,
    applied_suggestions: list[AIFixSuggestion],
    validation: ValidationResult,
    provider: BaseAIProvider,
    ai_config: AIConfig,
    workspace_root: Path,
    cost_callback: Callable[[float], None] | None = None,
    telemetry: AITelemetry | None = None,
) -> tuple[list[AIFixSuggestion], float]:
    """Attempt one refinement round for unverified fixes.

    For each unverified fix:
    1. Revert the original suggestion
    2. Generate a refined fix using the refinement prompt
    3. Apply the refined fix

    Ordinary exceptions during generation, response parsing, or refined-fix
    application are logged and skipped for that suggestion. The file reader
    returns None on OSError or UnicodeDecodeError, so those read failures skip
    the suggestion rather than propagate.

    Args:
        applied_suggestions: All suggestions that were applied.
        validation: Validation result identifying unverified fixes.
        provider: AI provider instance.
        ai_config: AI configuration.
        workspace_root: Workspace root path.
        cost_callback: Receives each completed response's cost before parsing,
            plus spend carried by turn-limit exceptions, including charges from
            a round that later exits exceptionally.
        telemetry: Optional accumulator for responses and turn-limit outcomes,
            updated before parsing or applying, including rejected refinements.

    Returns:
        Tuple of (successfully refined suggestions, total observed provider cost),
        including malformed responses, responses that yield no applied fix, and
        spend carried by turn-limit exceptions.

    Raises:
        KeyboardInterrupt: Re-raised immediately.
        SystemExit: Re-raised immediately.

    Note:
        Cancellation (asyncio.CancelledError) also propagates. Ordinary exceptions
        propagate from validation-detail processing before the loop, or from
        reversion and file/context/prompt preparation before the per-suggestion
        try block. Exceptions from cost_callback while handling a turn-limit
        error also propagate.
    """
    # Identify unverified suggestions from validation details.
    # Detail format: "[code] file:line - issue still present"
    detail_re = re.compile(r"^\[([^\]]+)\]\s+(.+?):(\d+)\s+[-\u2014]\s+")
    unverified_keys: set[tuple[str, str, int]] = set()
    for detail in validation.details:
        if "issue still present" not in detail:
            continue
        m = detail_re.match(detail)
        if m:
            unverified_keys.add((m.group(2), m.group(1), int(m.group(3))))
        else:
            logger.debug(
                "Skipping unparseable validation detail: {} (no regex match)",
                detail,
            )

    if not unverified_keys:
        return [], 0.0

    refined: list[AIFixSuggestion] = []
    total_cost = 0.0

    for suggestion in applied_suggestions:
        if (suggestion.file, suggestion.code, suggestion.line) not in unverified_keys:
            continue

        logger.debug(
            f"Refinement: reverting {suggestion.file}:{suggestion.line} "
            f"[{suggestion.code}]",
        )

        # Step 1: Revert the fix
        if not _revert_fix(
            suggestion,
            workspace_root,
            search_radius=ai_config.fix_search_radius,
        ):
            logger.debug(
                f"Refinement: revert failed for {suggestion.file}:{suggestion.line}",
            )
            continue

        # Validate the file path is within the workspace root
        resolved_path = resolve_workspace_file(suggestion.file, workspace_root)
        if resolved_path is None:
            logger.debug(
                f"Refinement: file {suggestion.file} is outside "
                f"workspace root {workspace_root}, skipping",
            )
            continue

        # Step 2: Read current file content and build refinement prompt
        file_content = read_file_safely(str(resolved_path))
        if file_content is None:
            continue

        context, context_start, context_end = extract_context(
            file_content,
            suggestion.line,
            context_lines=ai_config.context_lines,
        )

        previous_suggestion = redact_secrets(
            sanitize_code_content(
                f"original_code: {suggestion.original_code}\n"
                f"suggested_code: {suggestion.suggested_code}\n"
                f"explanation: {suggestion.explanation}",
            ),
        )

        # Find the matching validation detail for the error message
        error_detail = ""
        code_tag = f"[{suggestion.code}]"
        line_tag = f":{suggestion.line} "
        file_tag = suggestion.file
        for detail in validation.details:
            if code_tag in detail and line_tag in detail and file_tag in detail:
                error_detail = detail
                break

        boundary = make_boundary_marker()
        safe_file = sanitize_code_content(
            to_provider_path(suggestion.file, workspace_root),
        )
        safe_error = redact_secrets(
            sanitize_code_content(
                error_detail or "Issue still present after fix",
            ),
        )
        prompt = REFINEMENT_PROMPT_TEMPLATE.format(
            tool_name=sanitize_code_content(suggestion.tool_name or "unknown"),
            code=suggestion.code,
            file=safe_file,
            line=suggestion.line,
            previous_suggestion=previous_suggestion,
            new_error=safe_error,
            context_start=context_start,
            context_end=context_end,
            code_context=redact_secrets(sanitize_code_content(context)),
            boundary=boundary,
        )

        # Step 3: Generate refined fix
        try:
            response = await _call_fix_ai(
                provider=provider,
                ai_config=ai_config,
                prompt=prompt,
                max_tokens=ai_config.max_tokens,
                workspace_root=workspace_root,
                telemetry=telemetry,
            )
            total_cost += response.cost_estimate
            if cost_callback is not None:
                cost_callback(response.cost_estimate)

            refined_suggestion = parse_fix_response(
                response.content,
                suggestion.file,
                suggestion.line,
                suggestion.code,
            )

            if refined_suggestion is None:
                logger.debug(
                    f"Refinement: no valid suggestion for "
                    f"{suggestion.file}:{suggestion.line}",
                )
                continue

            refined_suggestion.tool_name = suggestion.tool_name
            refined_suggestion.selected_file = suggestion.selected_file
            refined_suggestion.input_tokens = response.input_tokens
            refined_suggestion.output_tokens = response.output_tokens
            refined_suggestion.cost_estimate = response.cost_estimate

            # Step 4: Apply the refined fix
            applied = apply_fixes(
                [refined_suggestion],
                workspace_root=workspace_root,
                auto_apply=True,
                search_radius=ai_config.fix_search_radius,
            )
            if applied:
                refined.extend(applied)
                logger.debug(
                    f"Refinement: applied refined fix for "
                    f"{suggestion.file}:{suggestion.line}",
                )
            else:
                logger.debug(
                    f"Refinement: refined fix failed to apply for "
                    f"{suggestion.file}:{suggestion.line}",
                )

        except (KeyboardInterrupt, SystemExit):
            raise
        except AIFixParseError as exc:
            logger.debug(
                f"Refinement failed for {suggestion.file}:{suggestion.line}: "
                f"malformed response ({exc})",
            )
        except Exception as exc:
            if isinstance(exc, AITurnLimitError):
                total_cost += exc.cost_estimate
                if cost_callback is not None:
                    cost_callback(exc.cost_estimate)
            logger.debug(
                f"Refinement failed for {suggestion.file}:{suggestion.line} "
                f"({type(exc).__name__}: {exc})",
                exc_info=True,
            )

    return refined, total_cost
