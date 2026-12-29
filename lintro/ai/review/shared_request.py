"""Only a complete first answer may stand for several original groups."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from lintro.ai.exceptions import AIError, AITurnLimitError
from lintro.ai.json_response import iter_json_candidates
from lintro.ai.review.cli_limits import is_cli_output_exhaustion
from lintro.ai.review.merge import ChunkReviewPartial
from lintro.ai.review.response_pipeline import invoke_chunk_review

if TYPE_CHECKING:
    from lintro.ai.providers.response import AIResponse
    from lintro.ai.review.response_pipeline import ChunkCallResult, ChunkReviewRequest


class RetryGroupsError(Exception):
    """Return original groups to the queue without crediting any coverage."""

    def __init__(
        self,
        *,
        usage: AIResponse | AITurnLimitError | None,
        seconds: float,
        context_tokens: int = 0,
    ) -> None:
        """Keep only the bill, even if the remaining budget prevents a retry."""
        super().__init__("Shared request needs separate group reviews")
        self.spent = ChunkReviewPartial(
            findings=(),
            provider_seconds=seconds,
            context_tokens=context_tokens,
            input_tokens=usage.input_tokens if usage else 0,
            output_tokens=usage.output_tokens if usage else 0,
            cost_estimate=usage.cost_estimate if usage else 0.0,
            turns=usage.turns if usage else None,
        )


def _usable(payload: dict[str, Any]) -> bool:
    """Reject malformed rows before the tolerant individual parser drops them."""
    findings = payload.get("findings")
    flags = payload.get("flagged_files")
    if flags is None:
        flags = []
    return (
        isinstance(findings, list)
        and isinstance(flags, list)
        and all(
            isinstance(f, dict)
            and isinstance(f.get("file"), str)
            and bool(f["file"].strip())
            and isinstance(f.get("title"), str)
            and bool(f["title"].strip())
            for f in findings
        )
        and all(
            isinstance(f, dict)
            and isinstance(f.get("path"), str)
            and bool(f["path"].strip())
            and isinstance(f.get("reason"), str)
            and bool(f["reason"].strip())
            for f in flags
        )
    )


async def shared_answer(
    *,
    request: ChunkReviewRequest,
) -> tuple[ChunkCallResult, dict[str, Any]]:
    """Attempt a joint answer once. Only original groups enter ordinary recovery.

    Args:
        request: Compatible groups sharing the same request budget.

    Returns:
        The successful call and its parsed answer.

    Raises:
        RetryGroupsError: A limit or unusable answer requires separate requests.
        AIError: A stop or provider failure still ends the run.
    """
    started = time.monotonic()
    try:
        call = await invoke_chunk_review(request=request)
    except AIError as exc:
        if not isinstance(exc, AITurnLimitError) and not is_cli_output_exhaustion(exc):
            raise
        raise RetryGroupsError(
            usage=exc if isinstance(exc, AITurnLimitError) else None,
            seconds=time.monotonic() - started,
        ) from exc
    response = call.response
    candidate = next(iter_json_candidates(content=response.content), None)
    # Reported usage is not a stop reason. It can span tool turns or
    # exceed a limit that a provider only includes in its prompt.
    if (
        call.coverage_degradations
        or response.json_from_prose
        or candidate is None
        or not candidate.whole
        or not isinstance(candidate.payload, dict)
        or not _usable(candidate.payload)
    ):
        raise RetryGroupsError(
            usage=response,
            seconds=call.elapsed,
            context_tokens=call.context_tokens,
        )
    return call, candidate.payload
