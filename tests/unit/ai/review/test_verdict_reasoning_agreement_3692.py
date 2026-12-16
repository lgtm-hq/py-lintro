"""The sticky's verdict heading agrees with the reasoning under it (#3692).

The verdict is derived in code from the open finding records; the reasoning is
the synthesis pass's prose about it. On PR #1914 the two disagreed: the final
sticky was headed "⚠️ Changes requested" for a P2 whose cited line had been
removed, while the reasoning said nothing blocked the merge. Before that, a
blocking heading could render over no reasoning at all.

The rule (ADR-0010): a non-ready heading never renders over missing reasoning,
and a blocking heading over reasoning that names nothing blocking carries a
visible notice. Both notices name the open records that decided the verdict.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from assertpy import assert_that

from lintro.ai.review.enums.finding_status import FindingStatus
from lintro.ai.review.enums.review_verdict import ReviewVerdict
from lintro.ai.review.github_constants import STATE_MARKER_PREFIX
from lintro.ai.review.models.finding_record import FindingRecord
from lintro.ai.review.models.review_finding import ReviewFinding, Severity
from lintro.ai.review.models.review_result import ReviewResult
from lintro.ai.review.models.review_state import ReviewState
from lintro.ai.review.models.sticky_request import StickyRequest
from lintro.ai.review.models.verdict_reasoning import VerdictReasoning
from lintro.ai.review.sticky import advance_review_state, build_sticky_comment
from lintro.ai.review.sticky.reasoning import _verdict_basis
from lintro.ai.review.verdict import VERDICT_RUBRIC_FINE_PRINT

_NAV = "apps/site/src/components/Nav.astro"
_NAV_TITLE = "Mobile menu toggle leaves aria-expanded stale"
_COMMENT_ID = 9001
_MISSING_NOTICE = "**No reasoning was returned for this verdict.**"
_CONFLICT_NOTICE = (
    "**The reasoning below names nothing that blocks the merge, "
    "but the verdict stands.**"
)

#: The final #1914 sticky's reasoning: nothing blocks, no failure mechanism.
_NOTHING_BLOCKS = VerdictReasoning(
    deciding_factor=(
        "Nothing in the supplied digest or visible cross-file evidence blocks "
        "the merge; the digest contains no findings."
    ),
)


def _finding(
    *,
    severity: Severity = Severity.P2,
    file: str = _NAV,
    line: int = 42,
    title: str = _NAV_TITLE,
) -> ReviewFinding:
    """Build a finding at a fixed location.

    Args:
        severity: Finding severity.
        file: Repository-relative path.
        line: Cited line.
        title: Finding title.

    Returns:
        The finding.
    """
    return ReviewFinding(
        severity=severity,
        category="correctness",
        file=file,
        line=line,
        title=title,
        description="The toggle never resets the attribute.",
        cause="The close handler skips it.",
        fix="Reset it in the close handler.",
        confidence="high",
    )


def _body(*, request: StickyRequest) -> str:
    """Render the sticky and drop the hidden state blob.

    Args:
        request: The round's sticky request.

    Returns:
        The rendered Markdown only.
    """
    return build_sticky_comment(request=request).split(STATE_MARKER_PREFIX, 1)[0]


def _reasoning_block(*, body: str) -> str:
    """Return the reasoning section: from its heading to the next heading.

    Args:
        body: The rendered sticky.

    Returns:
        The section text, heading included.
    """
    start = body.index("### Why ")
    end = body.find("\n### ", start + 1)
    return body[start:] if end < 0 else body[start:end]


@pytest.mark.parametrize(
    ("severity", "heading", "named"),
    [
        pytest.param(
            Severity.P1,
            "## 🔎 Lintro Review — ⛔ Blocked",
            "1 open 🔴 P1 blocker",
            id="blocked",
        ),
        pytest.param(
            Severity.P2,
            "## 🔎 Lintro Review — ⚠️ Changes requested",
            "1 open 🟠 P2 warning",
            id="changes-requested",
        ),
        pytest.param(
            Severity.P3,
            "## 🔎 Lintro Review — 🟡 Nits only",
            "1 open 🟡 P3 nit",
            id="nits-only",
        ),
    ],
)
@pytest.mark.parametrize(
    "reasoning",
    [
        pytest.param(None, id="none"),
        pytest.param(VerdictReasoning(deciding_factor="  "), id="empty"),
    ],
)
def test_a_non_ready_heading_never_renders_over_missing_reasoning(
    sample_review_result: ReviewResult,
    severity: Severity,
    heading: str,
    named: str,
    reasoning: VerdictReasoning | None,
) -> None:
    """Missing reasoning gets a notice naming what decided the verdict."""
    result = replace(
        sample_review_result,
        findings=(_finding(severity=severity),),
        verdict_reasoning=reasoning,
    )

    body = _body(request=StickyRequest(result=result))
    block = _reasoning_block(body=body)

    assert_that(body).contains(heading)
    assert_that(block).contains("> [!NOTE]", _MISSING_NOTICE)
    assert_that(block).contains(f"{named}: `{_NAV}:42` {_NAV_TITLE}.")
    assert_that(block).contains(VERDICT_RUBRIC_FINE_PRINT)
    assert_that(block).does_not_contain(_CONFLICT_NOTICE)


def test_a_ready_round_without_reasoning_renders_no_reasoning_section(
    sample_review_result: ReviewResult,
) -> None:
    """Nothing open and nothing said: there is nothing to explain."""
    result = replace(sample_review_result, findings=(), verdict_reasoning=None)

    body = _body(request=StickyRequest(result=result))

    assert_that(body).contains("## 🔎 Lintro Review — ✅ Ready")
    assert_that(body).does_not_contain("### Why ").does_not_contain(_MISSING_NOTICE)


def test_reasoning_that_names_a_failure_renders_without_a_notice(
    sample_review_result: ReviewResult,
) -> None:
    """Reasoning that supports a blocking verdict is printed as written."""
    result = replace(
        sample_review_result,
        findings=(_finding(severity=Severity.P1),),
        verdict_reasoning=VerdictReasoning(
            deciding_factor="The toggle leaves screen readers on a closed menu.",
            failure_mechanism="Assistive tech announces a menu that is gone.",
        ),
    )

    block = _reasoning_block(body=_body(request=StickyRequest(result=result)))

    assert_that(block).starts_with("### Why it's blocked\n\nThe toggle leaves")
    (
        assert_that(block)
        .does_not_contain(_MISSING_NOTICE)
        .does_not_contain(_CONFLICT_NOTICE)
    )


def _round_one(*, base: ReviewResult) -> ReviewState:
    """Round 1 of the #1914 fixture: one P2 posted as an inline thread.

    Args:
        base: Result the round's fields are copied from.

    Returns:
        The persisted state, the record anchored to its inline comment.
    """
    first = replace(
        base,
        findings=(_finding(),),
        verdict_reasoning=VerdictReasoning(
            deciding_factor="The stale attribute misleads screen readers.",
            failure_mechanism="A closed menu is announced as open.",
        ),
    )
    state = advance_review_state(
        request=StickyRequest(result=first, head_sha="sha1"),
    )
    (record,) = state.findings
    return replace(
        state,
        findings=(replace(record, inline_comment_id=_COMMENT_ID),),
    )


def _round_two(
    *,
    base: ReviewResult,
    reviewed_paths: tuple[str, ...],
) -> StickyRequest:
    """Round 2 of the #1914 fixture: the cited line is gone.

    The push removed line 42 of ``Nav.astro``, so the model reports nothing
    and the synthesis pass, reading an empty digest, says nothing blocks.

    Args:
        base: Result the round's fields are copied from.
        reviewed_paths: Files the round read. ``Nav.astro`` absent is the
            #1914 case: nothing re-judged the open record, so it is carried.

    Returns:
        The round's sticky request.
    """
    return StickyRequest(
        result=replace(
            base,
            findings=(),
            verdict_reasoning=_NOTHING_BLOCKS,
            metadata=replace(base.metadata, reviewed_paths=reviewed_paths),
        ),
        prior_state=_round_one(base=base),
        head_sha="sha2",
    )


def _nav_record(*, state: ReviewState) -> FindingRecord:
    """Return the fixture's one record from a persisted state.

    Args:
        state: The state after round 2.

    Returns:
        The ``Nav.astro`` record.
    """
    return next(record for record in state.findings if record.file == _NAV)


def test_1914_a_removed_line_the_round_reread_resolves_and_reads_ready(
    sample_review_result: ReviewResult,
) -> None:
    """Re-read and gone: record, thread, verdict and reasoning all say fixed."""
    request = _round_two(
        base=sample_review_result,
        reviewed_paths=(_NAV, "apps/site/src/pages/index.astro"),
    )

    body = _body(request=request)
    state = advance_review_state(request=request)
    record = _nav_record(state=state)

    assert_that(record.status).is_equal_to(FindingStatus.RESOLVED)
    # The thread is addressed through the record's comment id (lifecycle).
    assert_that(record.inline_comment_id).is_equal_to(_COMMENT_ID)
    assert_that(state.runs[-1].outcome.verdict).is_equal_to(ReviewVerdict.READY)
    assert_that(body).contains("## 🔎 Lintro Review — ✅ Ready")
    assert_that(body).contains(f"~~{_NAV_TITLE}~~")
    block = _reasoning_block(body=body)
    assert_that(block).starts_with("### Why it's ready\n\nNothing in the supplied")
    (
        assert_that(block)
        .does_not_contain(_MISSING_NOTICE)
        .does_not_contain(_CONFLICT_NOTICE)
    )


def test_1914_a_carried_record_under_nothing_blocks_reasoning_is_flagged(
    sample_review_result: ReviewResult,
) -> None:
    """Carried open: the heading stands, and the notice names the record."""
    request = _round_two(
        base=sample_review_result,
        reviewed_paths=("apps/site/src/pages/index.astro",),
    )

    body = _body(request=request)
    state = advance_review_state(request=request)
    record = _nav_record(state=state)

    # Record, thread and verdict agree: still open, thread untouched.
    assert_that(record.status).is_equal_to(FindingStatus.OPEN)
    assert_that(record.inline_comment_id).is_equal_to(_COMMENT_ID)
    assert_that(state.runs[-1].outcome.verdict).is_equal_to(
        ReviewVerdict.CHANGES_REQUESTED,
    )
    assert_that(body).contains("## 🔎 Lintro Review — ⚠️ Changes requested")
    # The narrative is not printed bare under the heading it contradicts.
    block = _reasoning_block(body=body)
    assert_that(block).starts_with(
        f"### Why changes are requested\n\n> [!WARNING]\n> {_CONFLICT_NOTICE}",
    )
    assert_that(block).contains(
        f"1 open 🟠 P2 warning: `{_NAV}:42` {_NAV_TITLE}.",
    )
    assert_that(block.index(_CONFLICT_NOTICE)).is_less_than(
        block.index("Nothing in the supplied digest"),
    )


def test_the_basis_names_five_deciding_records_and_counts_the_rest(
    sample_review_result: ReviewResult,
) -> None:
    """A long list of blockers is capped, never silently cut."""
    records = advance_review_state(
        request=StickyRequest(
            result=replace(
                sample_review_result,
                findings=tuple(
                    _finding(severity=Severity.P1, line=line, title=f"Leak {line}")
                    for line in range(1, 8)
                ),
            ),
        ),
    ).findings

    basis = _verdict_basis(verdict=ReviewVerdict.BLOCKED, records=records)

    assert_that(basis).starts_with("It is derived from 7 open 🔴 P1 blockers: ")
    assert_that(basis).contains(f"`{_NAV}:5` Leak 5 · and 2 more.")
    assert_that(basis).does_not_contain("Leak 6")


def test_a_withheld_verdict_basis_names_the_coverage_rule() -> None:
    """An incomplete round is decided by coverage, not by a severity."""
    basis = _verdict_basis(verdict=ReviewVerdict.INCOMPLETE, records=())

    assert_that(basis).starts_with(
        "It is withheld until every file is reviewed at HEAD.",
    )
