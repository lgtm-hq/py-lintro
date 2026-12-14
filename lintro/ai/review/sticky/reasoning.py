"""The sticky board's reasoning section, and the notice that keeps it honest.

The heading states the verdict derived in code from the open finding records;
the reasoning is the synthesis pass's prose about it. The two can disagree
(#3692): on PR #1914 a "Changes requested" heading sat over reasoning that
said nothing blocked the merge. This module renders the section so that a
non-ready heading never stands over missing reasoning, and a blocking one never
stands over reasoning that names nothing blocking without a visible notice
(ADR-0010, "Verdict heading and reasoning").
"""

from __future__ import annotations

from collections.abc import Sequence

from lintro.ai.review.enums.review_verdict import ReviewVerdict
from lintro.ai.review.github_constants import _SEVERITY_EMOJI
from lintro.ai.review.github_render import sanitize_comment_text
from lintro.ai.review.models.finding_record import FindingRecord
from lintro.ai.review.models.review_result import ReviewResult
from lintro.ai.review.models.verdict_reasoning import VerdictReasoning
from lintro.ai.review.sticky.cells import (
    _cell,
    _location,
    _plural,
    _sorted_open_records,
)
from lintro.ai.review.sticky.constants import (
    _REASONING_HEADINGS,
    _TITLE_LIMIT,
    _VERDICT_NOUNS,
    _VERDICT_SEVERITY,
)
from lintro.ai.review.verdict import VERDICT_RUBRIC_FINE_PRINT

#: Verdicts that hold the merge back; their reasoning has to say what does.
_BLOCKING_VERDICTS = frozenset(
    {ReviewVerdict.BLOCKED, ReviewVerdict.CHANGES_REQUESTED},
)


#: Deciding findings a reasoning notice names before counting the rest.
_BASIS_LIMIT = 5


def _verdict_basis(
    *,
    verdict: ReviewVerdict,
    records: Sequence[FindingRecord],
) -> str:
    """Say what decided the verdict, from the records that decided it.

    The verdict is derived in code from the open records
    (:func:`~lintro.ai.review.finding_matcher.derive_verdict`), so the records
    of the deciding severity are its whole explanation. Naming them here is
    what lets the board explain a verdict the model's reasoning did not.

    Args:
        verdict: Readiness verdict derived from ``records``.
        records: Every tracked finding record the verdict was derived from.

    Returns:
        One sentence naming the deciding findings, or the coverage rule for a
        withheld verdict, followed by the derivation rubric.
    """
    rubric = f"<sub>{VERDICT_RUBRIC_FINE_PRINT}</sub>"
    if verdict is ReviewVerdict.INCOMPLETE:
        return f"It is withheld until every file is reviewed at HEAD. {rubric}"
    severity = _VERDICT_SEVERITY.get(verdict)
    if severity is None:
        return rubric
    deciding = [
        record
        for record in _sorted_open_records(records=tuple(records), limit=None)
        if not record.is_question and record.severity is severity
    ]
    if not deciding:
        return rubric
    count = len(deciding)
    named = " · ".join(
        f"`{_location(record=record)}` {_cell(text=record.title, limit=_TITLE_LIMIT)}"
        for record in deciding[:_BASIS_LIMIT]
    )
    more = f" · and {count - _BASIS_LIMIT} more" if count > _BASIS_LIMIT else ""
    noun = _plural(count=count, noun=_VERDICT_NOUNS[verdict])
    return (
        f"It is derived from {count} open {_SEVERITY_EMOJI[severity]} "
        f"{severity.value} {noun}: {named}{more}. {rubric}"
    )


def _reasoning_notice(
    *,
    reasoning: VerdictReasoning | None,
    verdict: ReviewVerdict,
    records: Sequence[FindingRecord],
) -> str:
    """Flag reasoning that is missing, or that does not support the verdict.

    The heading states the derived verdict and the reasoning is the model's
    prose about it, so the two can disagree (#3692). The board never prints a
    non-ready heading over nothing, and never prints a blocking heading over
    reasoning that names nothing blocking without saying so. In both cases
    the notice names the open findings that decided the verdict.

    The synthesis contract (``synthesis_system.md``) leaves
    ``failure_mechanism`` empty exactly when nothing blocks the merge, so an
    empty one under a blocking verdict is the disagreement.

    Args:
        reasoning: The model's verdict reasoning, possibly ``None``.
        verdict: Readiness verdict derived from ``records``.
        records: Every tracked finding record the verdict was derived from.

    Returns:
        A GitHub alert blockquote, or an empty string when the reasoning
        supports the verdict.
    """
    basis = _verdict_basis(verdict=verdict, records=records)
    if reasoning is None or reasoning.is_empty:
        return f"> [!NOTE]\n> **No reasoning was returned for this verdict.** {basis}"
    if verdict in _BLOCKING_VERDICTS and not reasoning.failure_mechanism.strip():
        return (
            "> [!WARNING]\n"
            "> **The reasoning below names nothing that blocks the merge, "
            f"but the verdict stands.** {basis}"
        )
    return ""


def _reasoning_section(
    *,
    result: ReviewResult,
    verdict: ReviewVerdict,
    records: Sequence[FindingRecord],
) -> str:
    """Render the model's verdict reasoning and the files it points at.

    The heading, the verdict and the notice all read the one derived verdict
    and the records it was derived from, so the section cannot head a verdict
    with reasoning that contradicts it unmarked (#3692).

    Args:
        result: Current review result.
        verdict: Readiness verdict derived from ``records``.
        records: Every tracked finding record the verdict was derived from.

    Returns:
        The reasoning section, or an empty string when there is nothing to
        explain (no reasoning and nothing open).
    """
    reasoning = result.verdict_reasoning
    has_reasoning = reasoning is not None and not reasoning.is_empty
    if not has_reasoning and verdict is ReviewVerdict.READY:
        return ""

    lines = [f"### {_REASONING_HEADINGS[verdict]}"]
    notice = _reasoning_notice(reasoning=reasoning, verdict=verdict, records=records)
    if notice:
        lines.extend(["", notice])
    if reasoning is not None:
        for paragraph in (reasoning.deciding_factor, reasoning.failure_mechanism):
            text = sanitize_comment_text(paragraph, limit=2000).strip()
            if text:
                lines.extend(["", text])
    if reasoning is not None and reasoning.files_needing_attention:
        files = " · ".join(
            f"`{sanitize_comment_text(path, limit=200)}`"
            for path in reasoning.files_needing_attention
        )
        lines.extend(["", f"**Files needing attention:** {files}"])
    return "\n".join(lines)
