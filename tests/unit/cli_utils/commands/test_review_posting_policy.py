"""The CLI applies the posting policy before any surface reads the result.

Companion to the GitHub-surface test in
``tests/unit/ai/review/test_github.py``: that one covers the single place a
thread is opened, this one covers the single place ``lintro review`` marks
``posted_inline`` (#2572). The gate is worthless if the terminal output, the
JSON payload, or ``--post`` ever sees findings the policy has not touched, so
the apply point is asserted to run ahead of ``_emit_output``.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from assertpy import assert_that

from lintro.ai.config import AIConfig
from lintro.ai.review.enums.review_verdict import ReviewVerdict
from lintro.ai.review.finding_matcher import (
    count_blocking_findings,
    derive_verdict,
)
from lintro.ai.review.models.finding_record import FindingRecord
from lintro.ai.review.models.review_finding import ReviewFinding, Severity
from lintro.ai.review.models.review_metadata import ReviewMetadata
from lintro.ai.review.models.review_result import ReviewResult
from lintro.ai.review.models.review_state import ReviewState
from lintro.ai.review.models.sticky_request import StickyRequest
from lintro.ai.review.models.suggested_change import SuggestedChange
from lintro.ai.review.sticky.assembly import advance_review_state
from lintro.cli_utils.commands import review as review_command
from lintro.enums.confidence_level import ConfidenceLevel


def _finding(**overrides: Any) -> ReviewFinding:
    """Build a review finding for the CLI apply-point test.

    Args:
        **overrides: Fields to override on the base finding.

    Returns:
        The constructed finding.
    """
    fields: dict[str, Any] = {
        "severity": Severity.P2,
        "category": "logic-bug",
        "file": "src/app.py",
        "line": 12,
        "title": "Posted as a thread",
        "description": "The branch is never taken.",
        "cause": "Off by one.",
        "fix": "Compare with >=.",
        "confidence": "high",
    }
    fields.update(overrides)
    return ReviewFinding(**fields)


#: The GitHub target and transport profile the post tail reads. Both are plain
#: value holders on the real types, so a namespace stands in for them.
_TARGETS = SimpleNamespace(effective_repo="o/r", resolved_pr=7, state_pr=7)
_PROFILE = SimpleNamespace(
    transport=SimpleNamespace(value="api"),
    auth_mode="token",
)


@pytest.fixture
def emitted(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Stub every step around the apply point and capture what it emits.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        A dict the stubbed ``_emit_output`` fills in.
    """
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        review_command,
        "validate_result_suggested_patches",
        lambda *, result, context: result,
    )
    monkeypatch.setattr(
        review_command,
        "build_prompt_question_map",
        lambda *, items: {},
    )
    monkeypatch.setattr(
        review_command,
        "_execute_advisory",
        lambda **kwargs: [],
    )
    monkeypatch.setattr(
        review_command,
        "_emit_output",
        lambda **kwargs: captured.update(result=kwargs["result"]),
    )
    return captured


def _result(*findings: ReviewFinding) -> ReviewResult:
    """Wrap findings in a minimal completed review result.

    Args:
        *findings: Findings the round reported.

    Returns:
        The constructed result.
    """
    return ReviewResult(
        metadata=ReviewMetadata(
            model="m",
            provider="p",
            context_window=1000,
            depth=1,
            chunks_total=1,
            chunks_current=1,
            files_reviewed=1,
            files_total=1,
            checklist_items=0,
        ),
        summary="s",
        findings=findings,
    )


def _run(*, result: ReviewResult, post: bool = False) -> None:
    """Drive ``_render_post_and_exit`` over a stubbed run.

    Args:
        result: The review result the run completed with.
        post: Whether the run was invoked with ``--post``, so the post tail
            and ``_post_review`` run for real.
    """
    options = SimpleNamespace(
        show_checklist=None,
        advisory_tools=(),
        tool_options=None,
        post=post,
        fail_on_findings=False,
        # Read only by ``_cli_overrides`` on the post tail; every flag unset
        # means the config-source note lists no overrides.
        depth=None,
        strictness=None,
        transport=None,
        provider_override=None,
        model_override=None,
        review_override=None,
        max_cost_usd_override=None,
        provider_options=(),
        timeout=None,
        context_window=None,
        semantic_chunks=False,
        path_filter=(),
    )
    lintro_config = SimpleNamespace(
        config_path=None,
        review=SimpleNamespace(checklist_display=None, auto_resolve=True),
    )
    prepared = SimpleNamespace(
        ai_config=AIConfig(review_inline_min_confidence=ConfidenceLevel.HIGH),
        context=SimpleNamespace(changed_files=(), head_ref="deadbeef"),
        checklist_items=(),
        workspace_root=".",
    )
    # The stubs above mean only the fields named here are ever read, so the
    # namespaces stand in for the real option, config and target dataclasses.
    with pytest.raises(SystemExit):
        review_command._render_post_and_exit(
            options=cast(Any, options),
            lintro_config=cast(Any, lintro_config),
            prepared=cast(Any, prepared),
            result=result,
            prior_state=ReviewState(),
            targets=cast(Any, _TARGETS),
            resolved_profile=cast(Any, _PROFILE),
        )


def test_the_cli_marks_findings_before_any_surface_reads_them(
    emitted: dict[str, Any],
) -> None:
    """A finding below the configured floor reaches output already gated."""
    result = _result(
        _finding(),
        _finding(title="Kept as a note", confidence="medium"),
    )

    _run(result=result)

    flags = {
        finding.title: finding.posted_inline for finding in emitted["result"].findings
    }
    assert_that(flags).is_equal_to(
        {"Posted as a thread": True, "Kept as a note": False},
    )


# --- inline delivery (#3426) --------------------------------------------------


def _delivered(*, emitted: dict[str, Any]) -> dict[str, bool | None]:
    """Map each emitted finding's title to its ``inline_delivered`` value.

    Args:
        emitted: What the stubbed ``_emit_output`` captured.

    Returns:
        Title to delivery flag, for every finding the output rendered.
    """
    return {
        finding.title: finding.inline_delivered
        for finding in emitted["result"].findings
    }


def _stub_poster(
    *,
    monkeypatch: pytest.MonkeyPatch,
    deliver: bool,
) -> None:
    """Replace the GitHub poster with one that fills the delivery sink.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        deliver: Whether the eligible findings' inline review is accepted.
    """
    from lintro.ai.review import github as review_github

    def post_review(**kwargs: Any) -> bool:
        """Record the outcome the real poster would.

        Args:
            **kwargs: The poster's keyword arguments.

        Returns:
            bool: Whether the inline review was accepted.
        """
        delivery = kwargs["options"].inline_delivery
        delivery.attempted = True
        if deliver:
            delivery.delivered.extend(
                f for f in kwargs["result"].findings if f.posted_inline
            )
        return deliver

    monkeypatch.setattr(review_github, "post_review_to_github", post_review)
    monkeypatch.setattr(
        review_command,
        "persist_review_state",
        lambda **kwargs: None,
    )


_THREAD_AND_NOTE = (
    _finding(),
    _finding(title="Kept as a note", confidence="medium"),
)


def test_a_run_that_does_not_post_reports_delivery_not_attempted(
    emitted: dict[str, Any],
) -> None:
    """Without ``--post`` every finding renders ``inline_delivered: None``."""
    _run(result=_result(*_THREAD_AND_NOTE))

    assert_that(_delivered(emitted=emitted)).is_equal_to(
        {"Posted as a thread": None, "Kept as a note": None},
    )


@pytest.mark.parametrize(
    ("deliver", "expected"),
    [
        pytest.param(True, {"Posted as a thread": True}, id="accepted"),
        pytest.param(False, {"Posted as a thread": False}, id="rejected"),
    ],
)
def test_the_output_is_rendered_after_posting_with_its_outcome(
    monkeypatch: pytest.MonkeyPatch,
    emitted: dict[str, Any],
    deliver: bool,
    expected: dict[str, bool],
) -> None:
    """``--post`` output carries what the post delivered, not eligibility.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        emitted: What the stubbed ``_emit_output`` captured.
        deliver: Whether the inline review is accepted.
        expected: Delivery the eligible finding must report.
    """
    _stub_poster(monkeypatch=monkeypatch, deliver=deliver)

    _run(result=_result(*_THREAD_AND_NOTE), post=True)

    assert_that(_delivered(emitted=emitted)).is_equal_to(
        {**expected, "Kept as a note": False},
    )


# --- state persistence (review thread on #2583, round 2) ----------------------


@pytest.fixture
def persisted(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Stub the provider and the orchestrator, capture what the round persists.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        A dict the stubbed ``persist_review_state`` fills in.
    """
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        review_command,
        "get_provider",
        lambda *args, **kwargs: SimpleNamespace(name="stub"),
    )
    monkeypatch.setattr(
        review_command,
        "_stamp_metadata",
        lambda *, result, stamp: result,
    )
    monkeypatch.setattr(
        review_command,
        "persist_review_state",
        lambda **kwargs: captured.update(kwargs),
    )
    return captured


def _round(
    *,
    monkeypatch: pytest.MonkeyPatch,
    result: ReviewResult,
    post: bool,
) -> ReviewResult:
    """Drive ``_run_round`` over a stubbed provider and orchestrator.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        result: The result the orchestrator returns for this round.
        post: Whether the run was invoked with ``--post``.

    Returns:
        The result the round hands back to the render/post tail.
    """
    monkeypatch.setattr(
        review_command,
        "execute_review",
        lambda prepared, *, provider, policy: result,
    )
    options = SimpleNamespace(post=post, force_full=False, output_format="terminal")
    prepared = SimpleNamespace(
        ai_config=AIConfig(),
        context=SimpleNamespace(changed_files=(), head_ref="deadbeef", base_ref="main"),
        workspace_root=".",
    )
    policy = SimpleNamespace(prior_state=None)
    return review_command._run_round(
        options=cast(Any, options),
        prepared=cast(Any, prepared),
        policy=cast(Any, policy),
        stamp=cast(Any, SimpleNamespace()),
        targets=cast(Any, SimpleNamespace(state_pr=7, effective_repo="o/r")),
        console=cast(Any, SimpleNamespace()),
    )


def _records(*, result: ReviewResult) -> tuple[FindingRecord, ...]:
    """Track a persisted result the way ``persist_review_state`` would.

    Args:
        result: The result handed to the persist call.

    Returns:
        The finding records the store would carry into the next round.
    """
    return advance_review_state(
        request=StickyRequest(result=result, prior_state=None, head_sha="deadbeef"),
    ).findings


@pytest.mark.parametrize("post", [True, False], ids=["posted", "not-posted"])
def test_a_gated_p1_never_reaches_the_state_store_as_an_open_record(
    monkeypatch: pytest.MonkeyPatch,
    persisted: dict[str, Any],
    post: bool,
) -> None:
    """The store is marked before it is written, with or without ``--post``.

    The store is what the next round matches against, so an unmarked write
    would record a note as an open inline finding: the next board would read
    BLOCKED and a converged skip would exit 1 on a finding the verdict of the
    round that found it deliberately ignored.
    """
    gated = _finding(severity=Severity.P1, confidence="low", title="Only a note")

    _round(monkeypatch=monkeypatch, result=_result(gated), post=post)

    written = persisted["result"]
    assert_that([f.posted_inline for f in written.findings]).is_equal_to([False])
    records = _records(result=written)
    assert_that(records).is_empty()
    assert_that(derive_verdict(findings=records)).is_not_equal_to(
        ReviewVerdict.BLOCKED,
    )
    assert_that(count_blocking_findings(findings=records)).is_equal_to(0)


def test_the_post_tail_hands_the_poster_a_marked_result_and_re_persists(
    monkeypatch: pytest.MonkeyPatch,
    emitted: dict[str, Any],
) -> None:
    """``--post`` runs the real ``_post_review``, ids captured or not.

    The re-persist used to be guarded on captured comment ids, so a round whose
    inline batch GitHub rejected — or that gated every finding — left the
    ledger's last word to the pre-post write.
    """
    from lintro.ai.review import github as review_github

    posted: dict[str, Any] = {}

    def post_review(**kwargs: Any) -> bool:
        """Capture the posted result and report a successful post."""
        posted.update(result=kwargs["result"], options=kwargs["options"])
        return True

    monkeypatch.setattr(
        review_github,
        "post_review_to_github",
        post_review,
    )
    persisted: dict[str, Any] = {}
    monkeypatch.setattr(
        review_command,
        "persist_review_state",
        lambda **kwargs: persisted.update(kwargs),
    )

    _run(
        result=_result(
            _finding(),
            _finding(title="Kept as a note", confidence="medium"),
        ),
        post=True,
    )

    flags = {
        finding.title: finding.posted_inline for finding in posted["result"].findings
    }
    assert_that(flags).is_equal_to(
        {"Posted as a thread": True, "Kept as a note": False},
    )
    assert_that(posted["options"].posting_policy.inline_min_confidence).is_equal_to(
        ConfidenceLevel.HIGH,
    )
    assert_that(persisted["inline_comment_ids"]).is_empty()
    assert_that(persisted["result"]).is_same_as(posted["result"])


def test_a_state_load_that_raises_removes_the_prepared_tree(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Any exit of the adapter window before the run removes the tree (#2733)."""
    from lintro.ai.review.pr_head import PrHeadWorktree

    tree = tmp_path / "head-tree"
    tree.mkdir()

    def _boom(**kwargs: Any) -> Any:
        raise RuntimeError("state store down")

    monkeypatch.setattr(review_command, "load_prior_review_state", _boom)
    prepared = SimpleNamespace(
        ai_config=AIConfig(),
        context=SimpleNamespace(
            changed_files=(),
            head_ref="deadbeef",
            base_ref="main",
            head_worktree=PrHeadWorktree(path=str(tree), repo_root="", head_oid=""),
        ),
        workspace_root=".",
    )
    with pytest.raises(RuntimeError):
        review_command._finish_review(
            options=cast(
                Any,
                SimpleNamespace(post=False, force_full=False, output_format="json"),
            ),
            lintro_config=cast(Any, SimpleNamespace()),
            resolved_ai=cast(Any, SimpleNamespace(config=AIConfig())),
            prepared=cast(Any, prepared),
            targets=cast(
                Any,
                SimpleNamespace(state_pr=7, effective_repo="o/r", resolved_pr=None),
            ),
        )

    assert_that(tree.exists()).is_false()


# --- suggested-patch validation (#2921) ---------------------------------------


def test_the_cli_emits_a_too_wide_suggestion_narrowed_to_its_block(
    emitted: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real validation pass narrows a same-start, too-wide change.

    The model names lines 2-5 but its ``before`` block is ``b``/``c``, found
    once at line 2. Every surface ``lintro review`` renders (terminal, JSON,
    ``--post``) reads the result handed to ``_emit_output``, so the change
    there must cover 2-3; the model's 2-5 would delete ``d`` and ``e``.

    Args:
        emitted: Captured output of the stubbed render step.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from lintro.ai.review import patch_validation

    monkeypatch.setattr(
        review_command,
        "validate_result_suggested_patches",
        patch_validation.validate_result_suggested_patches,
    )
    monkeypatch.setattr(
        "lintro.ai.review.context.collection.make_head_file_reader",
        lambda *, context: {"src/app.py": "a\nb\nc\nd\ne\nf\n"}.get,
    )
    finding = _finding(
        line=2,
        suggested_change=SuggestedChange(
            start_line=2,
            end_line=5,
            replacement="B\nC",
            before="b\nc",
        ),
    )

    _run(result=_result(finding))

    change = emitted["result"].findings[0].suggested_change
    span = (change.start_line, change.end_line) if change is not None else None
    assert_that(span).is_equal_to((2, 3))
    assert_that(emitted["result"].findings[0].suggested_code).is_equal_to("B\nC")
