"""An oversized diff is reviewed in part, and says so on every surface (#3785).

Generated files and lockfiles no longer count against
``ai.cli_max_diff_bytes``; a hand-authored diff still over it keeps the
highest-priority files that fit and defers the rest. The deferral is a
recorded coverage degradation and the verdict is withheld.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from assertpy import assert_that
from click.testing import CliRunner
from rich.console import Console

from lintro.ai.config import AIConfig
from lintro.ai.enums import AITransport
from lintro.ai.providers.response import AIResponse
from lintro.ai.review import diff_scope, generated_files
from lintro.ai.review.cli_limits import assert_cli_diff_within_ceiling
from lintro.ai.review.coverage_degradation import describe_coverage_degradations
from lintro.ai.review.diff_scope import rank_changed_file, scope_review_diff
from lintro.ai.review.display import render_review_terminal
from lintro.ai.review.enums.coverage_degradation_reason import (
    CoverageDegradationReason,
)
from lintro.ai.review.enums.diff_category import DiffCategory
from lintro.ai.review.enums.file_domain import FileDomain
from lintro.ai.review.enums.file_skip_reason import FileSkipReason
from lintro.ai.review.enums.review_context_error_code import ReviewContextErrorCode
from lintro.ai.review.enums.review_verdict import ReviewVerdict
from lintro.ai.review.exceptions import ReviewContextError
from lintro.ai.review.file_selection import DEFERRED_AWAITING_REASON
from lintro.ai.review.github_review_body import _files_section
from lintro.ai.review.models.changed_file import ChangedFile
from lintro.ai.review.models.review_context import ReviewContext
from lintro.ai.review.models.review_result import ReviewResult
from lintro.ai.review.models.sticky_request import StickyRequest
from lintro.ai.review.orchestrator import run_review_async
from lintro.ai.review.pr_budget import PrBudget
from lintro.ai.review.session import ReviewSessionOptions
from lintro.ai.review.sticky import build_sticky_comment
from lintro.cli import cli
from tests.unit.ai.review.scratch_repo_fixtures import fake_provider
from tests.unit.cli.test_review_command import _mock_review_pipeline, _unscoped

_CEILING = 10_000
_CLI = AIConfig(
    enabled=True,
    review=True,
    transport=AITransport.CLI,
    cli_max_diff_bytes=_CEILING,
)
#: Hand-authored files of an oversized change, with their diff body sizes.
_HAND_AUTHORED: dict[str, int] = {
    ".github/workflows/ci.yml": 400,
    "lintro/auth/token.py": 700,
    "src/app.py": 2_000,
    "pyproject.toml": 300,
    "tests/test_app.py": 1_500,
    "docs/notes.md": 600,
    "docs/guide.md": 6_000,
    "tests/fixtures/big.json": 5_000,
}
_DEFERRED = ["docs/guide.md", "tests/fixtures/big.json"]


def _section(path: str, *, size: int) -> str:
    """Return an added-file diff section whose body is about ``size`` bytes.

    Args:
        path: Repository-relative path.
        size: Approximate byte size of the added lines.

    Returns:
        The unified diff section.
    """
    rows = max(size // 50, 1)
    body = "".join(f"+row {index:04d} {'x' * 39}\n" for index in range(rows))
    return (
        f"diff --git a/{path} b/{path}\nnew file mode 100644\n"
        f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{rows} @@\n{body}"
    )


def _context(files: dict[str, int]) -> ReviewContext:
    """Build a review context of added files with the given diff sizes.

    Args:
        files: Diff body size per path.

    Returns:
        The context, as collection would hand it to the scope step.
    """
    return ReviewContext(
        base_ref="base",
        head_ref="head",
        changed_files=[
            ChangedFile(path=path, status="added", additions=1, deletions=0)
            for path in files
        ],
        unified_diff="".join(_section(path, size=size) for path, size in files.items()),
    )


@pytest.fixture(autouse=True)
def _no_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the scope step off git: these contexts are synthetic.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr(
        diff_scope,
        "_base_attributes",
        lambda **_: {"": "docs/reference/** linguist-generated=true\n"},
    )
    monkeypatch.setattr(generated_files, "read_base_headers", lambda **_: frozenset())


def test_generated_bulk_no_longer_refuses_a_small_hand_authored_change() -> None:
    """A diff over the ceiling only because of generated files is fully reviewed."""
    context = _context(
        {
            "src/app.py": 2_000,
            "pyproject.toml": 300,
            "uv.lock": 9_000,
            "docs/reference/workflows.md": 8_000,
        },
    )
    with pytest.raises(ReviewContextError):
        assert_cli_diff_within_ceiling(context=context, cli_max_diff_bytes=_CEILING)

    scoped = scope_review_diff(context=context, ai_config=_CLI)

    assert_cli_diff_within_ceiling(context=scoped, cli_max_diff_bytes=_CEILING)
    assert_that([file.path for file in scoped.changed_files]).is_equal_to(
        ["src/app.py", "pyproject.toml"],
    )
    assert_that(scoped.deferred_files).is_empty()
    assert_that(scoped.scope_degradations).is_empty()
    skipped = {entry.path: entry for entry in scoped.skipped_files}
    assert_that(set(skipped)).is_equal_to({"uv.lock", "docs/reference/workflows.md"})
    assert_that(skipped["uv.lock"].reason).is_equal_to(FileSkipReason.GENERATED)
    assert_that(skipped["uv.lock"].detail).starts_with("lockfile, ")
    assert_that(skipped["uv.lock"].diff_bytes).is_greater_than(9_000)
    assert_that(skipped["uv.lock"].label).contains("--include-generated")


def test_an_oversized_diff_reviews_the_highest_priority_files_that_fit() -> None:
    """Workflows, security and source go first; bulk docs and fixtures are deferred."""
    scoped = scope_review_diff(context=_context(_HAND_AUTHORED), ai_config=_CLI)

    assert_cli_diff_within_ceiling(context=scoped, cli_max_diff_bytes=_CEILING)
    assert_that({file.path for file in scoped.changed_files}).is_equal_to(
        set(_HAND_AUTHORED) - set(_DEFERRED),
    )
    assert_that(sorted(file.path for file in scoped.deferred_files)).is_equal_to(
        _DEFERRED,
    )
    deferred = {entry.path: entry for entry in scoped.skipped_files}
    assert_that(sorted(deferred)).is_equal_to(_DEFERRED)
    assert_that(deferred["docs/guide.md"].reason).is_equal_to(
        FileSkipReason.DIFF_BUDGET,
    )
    assert_that(deferred["docs/guide.md"].detail).starts_with("docs, ")
    assert_that(deferred["tests/fixtures/big.json"].detail).starts_with("tests, ")
    assert_that(deferred["docs/guide.md"].diff_bytes).is_greater_than(6_000)


def test_the_deferral_is_a_recorded_degradation_with_category_bytes() -> None:
    """The degradation carries the ceiling, the paths and the per-category bytes."""
    scoped = scope_review_diff(context=_context(_HAND_AUTHORED), ai_config=_CLI)

    (degradation,) = scoped.scope_degradations
    assert_that(degradation.reason).is_equal_to(
        CoverageDegradationReason.DIFF_BUDGET_DEFERRED,
    )
    assert_that(degradation.limit).is_equal_to(_CEILING)
    assert_that(list(degradation.paths)).is_equal_to(_DEFERRED)
    assert_that(degradation.detail).starts_with("2 of 8 files deferred; ")
    assert_that(degradation.detail).matches(
        r"reviewed bytes: code [\d,]+, tests [\d,]+, docs [\d,]+, config [\d,]+; "
        r"deferred bytes: docs [\d,]+, tests [\d,]+; "
        r"generated bytes excluded: 0$",
    )
    assert_that(degradation.to_dict()).contains_key("limit", "detail")


@pytest.mark.parametrize(
    ("path", "domains", "expected"),
    [
        (".github/workflows/ci.yml", [FileDomain.CI], (0, DiffCategory.CODE)),
        (
            "lintro/auth/token.py",
            [FileDomain.SOURCE, FileDomain.SECURITY],
            (0, DiffCategory.CODE),
        ),
        ("src/app.py", [FileDomain.SOURCE], (1, DiffCategory.CODE)),
        (
            "scripts/run.sh",
            [FileDomain.SHELL, FileDomain.SOURCE],
            (1, DiffCategory.CODE),
        ),
        (
            "pyproject.toml",
            [FileDomain.DEPS, FileDomain.CONFIG],
            (2, DiffCategory.CONFIG),
        ),
        ("tests/test_app.py", [FileDomain.TEST], (3, DiffCategory.TESTS)),
        ("docs/guide.md", [FileDomain.DOCS], (4, DiffCategory.DOCS)),
        ("tests/fixtures/big.json", [FileDomain.CONFIG], (4, DiffCategory.TESTS)),
    ],
)
def test_files_are_ranked_security_and_ci_first_and_bulk_last(
    path: str,
    domains: list[FileDomain],
    expected: tuple[int, DiffCategory],
) -> None:
    """The order an oversized diff is reviewed in is fixed and explainable."""
    assert_that(rank_changed_file(path=path, domains=domains)).is_equal_to(expected)


def test_strict_mode_refuses_instead_of_reviewing_in_part() -> None:
    """``ai.cli_strict_diff_ceiling`` keeps the old fail-closed refusal."""
    strict = _CLI.model_copy(update={"cli_strict_diff_ceiling": True})

    with pytest.raises(ReviewContextError) as raised:
        scope_review_diff(context=_context(_HAND_AUTHORED), ai_config=strict)

    message = str(raised.value)
    assert_that(raised.value.code).is_equal_to(ReviewContextErrorCode.DIFF_TOO_LARGE)
    assert_that(message).contains(
        "ai.cli_strict_diff_ceiling is set",
        "Bytes by category: ",
        "Raise ai.cli_max_diff_bytes",
        "ai.exclude_paths",
    )


def test_a_diff_with_no_file_that_fits_is_still_refused() -> None:
    """Nothing can be reviewed when every file alone is over the ceiling."""
    with pytest.raises(ReviewContextError) as raised:
        scope_review_diff(context=_context({"src/huge.py": 20_000}), ai_config=_CLI)

    assert_that(raised.value.code).is_equal_to(ReviewContextErrorCode.DIFF_TOO_LARGE)
    assert_that(str(raised.value)).contains("no single file fits", "code 2")


def test_the_api_transport_has_no_ceiling_to_fit() -> None:
    """The ceiling is a CLI-transport limit; the API transport reviews it all."""
    api = AIConfig(enabled=True, review=True, cli_max_diff_bytes=_CEILING)

    scoped = scope_review_diff(context=_context(_HAND_AUTHORED), ai_config=api)

    assert_that(scoped.changed_files).is_length(len(_HAND_AUTHORED))
    assert_that(scoped.scope_degradations).is_empty()


async def _review(
    context: ReviewContext,
    tmp_path: Path,
    *,
    ai_config: AIConfig = _CLI,
    pr_budget: PrBudget | None = None,
) -> ReviewResult:
    """Run a scoped context through the orchestrator with a quiet provider.

    Args:
        context: The scoped review context.
        tmp_path: Workspace the run is anchored to.
        ai_config: The run's AI configuration.
        pr_budget: The pull request's review budget for the round, if any.

    Returns:
        The review result.
    """
    payload = {
        "summary": {"headline": "Reviewed.", "walkthrough": []},
        "checklist": [],
        "findings": [],
        "file_assessments": [],
    }
    response = AIResponse(
        content=json.dumps(payload),
        model="fake-model",
        provider="fake",
        input_tokens=10,
        output_tokens=20,
        cost_estimate=0.0,
    )
    context.repo_root = str(tmp_path)
    with patch(
        "lintro.ai.review.provider_call.call_ai",
        new=AsyncMock(return_value=response),
    ):
        return await run_review_async(
            context=context,
            options=ReviewSessionOptions(
                provider=fake_provider(),
                ai_config=ai_config,
                depth=1,
                checklist_items=[],
                checklist_text="",
                classifications=[],
                pr_budget=pr_budget,
            ),
        )


async def test_a_partial_review_withholds_the_verdict_and_names_the_gap(
    tmp_path: Path,
) -> None:
    """Deferred files stay owed: coverage is incomplete, never read as Ready."""
    scoped = scope_review_diff(context=_context(_HAND_AUTHORED), ai_config=_CLI)

    result = await _review(scoped, tmp_path)

    metadata = result.metadata
    coverage = result.coverage
    assert coverage is not None
    assert_that(result.readiness_verdict).is_equal_to(ReviewVerdict.INCOMPLETE)
    assert_that(coverage.complete).is_false()
    assert_that(coverage.awaiting).is_equal_to(len(_DEFERRED))
    assert_that(coverage.eligible).is_equal_to(len(_HAND_AUTHORED))
    assert_that(sorted(result.awaiting_paths)).is_equal_to(_DEFERRED)
    assert_that(dict(result.awaiting_reasons)).is_equal_to(
        dict.fromkeys(_DEFERRED, DEFERRED_AWAITING_REASON),
    )
    assert_that(metadata.findings_coverage_complete).is_false()
    assert_that(sorted(metadata.reviewed_paths)).is_equal_to(
        sorted(set(_HAND_AUTHORED) - set(_DEFERRED)),
    )
    assert_that(sorted(entry.path for entry in metadata.skipped_files)).is_equal_to(
        _DEFERRED,
    )
    note = describe_coverage_degradations(metadata=metadata)
    assert_that(note).starts_with(
        f"the diff is over ai.cli_max_diff_bytes ({_CEILING:,} bytes)",
    )
    assert_that(note).contains(
        "2 of 8 files deferred",
        "deferred bytes: docs ",
        "raise ai.cli_max_diff_bytes or narrow with ai.exclude_paths",
    )
    assert_that(note).does_not_contain("Every chunk was reviewed")
    board = build_sticky_comment(
        request=StickyRequest(result=result, prior_state=None, head_sha="head"),
    )
    assert_that(board).contains(
        "Lintro Review — ⚠️ Incomplete · ⚠️ Partial review",
        "Verdict withheld — 2 of 8 files not yet reviewed.",
        "raise `ai.cli_max_diff_bytes` or narrow with `ai.exclude_paths`",
        f"`docs/guide.md` — {DEFERRED_AWAITING_REASON}",
        "Coverage limited",
        "deferred bytes: docs ",
    )
    assert_that(board).does_not_contain("cost cap")


async def test_a_cost_stop_over_a_deferral_says_what_the_next_round_can_resume(
    tmp_path: Path,
) -> None:
    """The stop resumes only the files that fit; the rest need the ceiling."""
    scoped = scope_review_diff(context=_context(_HAND_AUTHORED), ai_config=_CLI)
    result = await _review(scoped, tmp_path)
    stopped = replace(
        result,
        metadata=replace(
            result.metadata,
            partial=True,
            stopped_reason="cost cap ($5.00) reached",
            max_cost_usd=5.0,
        ),
    )

    board = build_sticky_comment(
        request=StickyRequest(result=stopped, prior_state=None, head_sha="head"),
    )

    assert_that(board).contains(
        "Verdict withheld — 2 of 8 files not yet reviewed.",
        "`$5.00` stopped this round after ",
        "the next round resumes with the unreviewed files that fit "
        "`ai.cli_max_diff_bytes`.",
        "The files deferred over it stay deferred: raise "
        "`ai.cli_max_diff_bytes` or narrow with `ai.exclude_paths`.",
    )
    assert_that(board).does_not_contain("resumes with the unreviewed files first")


async def test_a_spent_pr_budget_over_a_deferral_promises_no_resume(
    tmp_path: Path,
) -> None:
    """The PR budget outlasts the round, so no later round resumes by itself."""
    capped = _CLI.model_copy(update={"max_cost_usd": 5.0})
    scoped = scope_review_diff(context=_context(_HAND_AUTHORED), ai_config=capped)

    result = await _review(
        scoped,
        tmp_path,
        ai_config=capped,
        pr_budget=PrBudget(budget_usd=2.0, prior_spend_usd=2.0, enforced=True),
    )
    # What the review command stamps on the run before it is posted.
    stamped = replace(
        result,
        metadata=replace(
            result.metadata,
            max_cost_usd=5.0,
            pr_budget_usd=2.0,
            pr_budget_spent_usd=2.0,
            pr_budget_enforced=True,
        ),
    )
    board = build_sticky_comment(
        request=StickyRequest(result=stamped, prior_state=None, head_sha="head"),
    )

    assert_that(result.metadata.stopped_reason).is_equal_to(
        "PR budget ($2.00) reached",
    )
    assert_that(board).contains(
        "Verdict withheld — 8 of 8 files not yet reviewed.",
        "The PR review budget (`$2.00`) stopped this round after 0 files",
        "Later rounds stop at the same budget: raise `ai.review_pr_budget_usd` "
        "(`LINTRO_AI_REVIEW_PR_BUDGET_USD`) to review the files that fit "
        "`ai.cli_max_diff_bytes`.",
        "The files deferred over it stay deferred whatever the budget: raise "
        "`ai.cli_max_diff_bytes` or narrow with `ai.exclude_paths`.",
    )
    assert_that(board).does_not_contain("`$5.00` stopped")
    assert_that(board).does_not_contain("the next round resumes")


async def test_a_spent_pr_budget_within_the_ceiling_asks_only_for_the_budget(
    tmp_path: Path,
) -> None:
    """With nothing deferred, the diff ceiling is not part of the advice."""
    scoped = scope_review_diff(context=_context({"src/app.py": 2_000}), ai_config=_CLI)

    result = await _review(
        scoped,
        tmp_path,
        pr_budget=PrBudget(budget_usd=2.0, prior_spend_usd=2.0, enforced=True),
    )
    board = build_sticky_comment(
        request=StickyRequest(result=result, prior_state=None, head_sha="head"),
    )

    assert_that(board).contains(
        "The PR review budget stopped this round after 0 files.",
        "raise `ai.review_pr_budget_usd` (`LINTRO_AI_REVIEW_PR_BUDGET_USD`) to "
        "review the rest.",
    )
    assert_that(board).does_not_contain("the next round resumes")
    assert_that(board).does_not_contain("ai.cli_max_diff_bytes")


async def test_generated_skips_are_totalled_on_the_review_surfaces(
    tmp_path: Path,
) -> None:
    """The review body and the terminal say what was left out, and how big."""
    scoped = scope_review_diff(
        context=_context({"src/app.py": 2_000, "uv.lock": 9_000}),
        ai_config=_CLI,
    )

    result = await _review(scoped, tmp_path)

    assert_that(result.readiness_verdict).is_equal_to(ReviewVerdict.READY)
    assert_that(result.metadata.findings_coverage_complete).is_true()
    section = _files_section(result=result)
    assert_that(section).contains(
        "Generated files and lockfiles not reviewed: 1 (",
        "--include-generated",
        "`uv.lock` — skipped (generated file or lockfile",
    )
    console = Console(record=True, width=200)
    render_review_terminal(result=result, console=console)
    assert_that(console.export_text()).contains(
        "Generated files and lockfiles not reviewed: 1 (",
    )


@pytest.mark.parametrize(
    ("argv", "expected"),
    [(["review"], False), (["review", "--include-generated"], True)],
)
def test_the_include_generated_flag_sets_the_config_for_the_run(
    argv: list[str],
    expected: bool,
) -> None:
    """``--include-generated`` is ``ai.review_include_generated`` for one run."""
    scope = MagicMock(side_effect=_unscoped)
    patches = _mock_review_pipeline()
    with (
        patches["require_ai"],
        patches["get_config"],
        patches["collect_review_context"],
        patch("lintro.ai.review.preparation.scope_review_diff", scope),
        patches["classify_changed_files"],
        patches["get_all_checklist_items"],
        patches["select_checklist_items"],
        patches["format_checklist_for_prompt"],
        patches["get_provider"],
        patches["run_review"],
        patches["render_review_output"],
    ):
        result = CliRunner().invoke(cli, argv)

    assert_that(result.exit_code).is_equal_to(0)
    config = scope.call_args.kwargs["ai_config"]
    assert_that(config.review_include_generated).is_equal_to(expected)
