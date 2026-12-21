"""A review that left files unread never reads as done (#3785).

Three gates: a deletion deferred over the diff ceiling stays owed on every
surface, a round of only generated files keeps the open-P1 gate of the rounds
before it, and a finding-free deferral fails the standalone command. The size
the ceiling measures is also the size the CLI is sent, whatever bytes the
diff holds.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404 - CompletedProcess fixtures only; no process spawn
from pathlib import Path
from unittest.mock import patch

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.ai.enums import AITransport, CliBareMode
from lintro.ai.providers import cli_transport
from lintro.ai.providers.anthropic.provider import AnthropicProvider
from lintro.ai.review import diff_scope, generated_files
from lintro.ai.review.cli_limits import (
    assert_cli_diff_within_ceiling,
    measure_diff_size,
)
from lintro.ai.review.coverage import review_eligible_paths
from lintro.ai.review.diff_scope import scope_review_diff
from lintro.ai.review.enums.coverage_degradation_reason import (
    CoverageDegradationReason,
)
from lintro.ai.review.enums.file_skip_reason import FileSkipReason
from lintro.ai.review.enums.review_context_error_code import ReviewContextErrorCode
from lintro.ai.review.enums.review_verdict import ReviewVerdict
from lintro.ai.review.exceptions import REVIEW_HEAD_ATTR, ReviewContextError
from lintro.ai.review.file_selection import (
    DEFERRED_AWAITING_REASON,
    DIFF_BUDGET_GUIDANCE,
)
from lintro.ai.review.github_status import post_review_no_changes_to_github
from lintro.ai.review.models.changed_file import ChangedFile
from lintro.ai.review.models.coverage_degradation import (
    SYNTHESIS_CHUNK_INDEX,
    CoverageDegradation,
)
from lintro.ai.review.models.review_context import ReviewContext
from lintro.ai.review.models.review_metadata import ReviewMetadata
from lintro.ai.review.models.review_result import ReviewResult
from lintro.ai.review.models.review_state import ReviewState
from lintro.ai.review.models.skipped_file import SkippedFile
from lintro.ai.review.models.sticky_request import StickyRequest
from lintro.ai.review.no_changes import (
    MAX_LISTED_SKIPS,
    no_changes_banner,
    no_changes_payload,
)
from lintro.ai.review.output import render_review_json
from lintro.ai.review.sticky import advance_review_state, build_sticky_comment
from lintro.ai.text_bytes import encode_transport_text, transport_byte_length
from lintro.cli import cli
from lintro.mcp.toolkits.review import _BudgetPolicy, _review_payload
from tests.unit.ai.conftest import CLAUDE_HELP, patch_cli_exec
from tests.unit.ai.review.comment_reporter import CommentReporter
from tests.unit.ai.review.test_diff_budget_partial_3785 import _CEILING, _CLI, _review
from tests.unit.cli.test_review_command import _mock_review_pipeline

_WORKFLOW = ".github/workflows/release.yml"
_GENERATED_SKIP = SkippedFile(
    path="uv.lock",
    reason=FileSkipReason.GENERATED,
    detail="lockfile, 9,000 bytes",
    diff_bytes=9_000,
)


@pytest.fixture(autouse=True)
def _no_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the scope step off git: these contexts are synthetic.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr(diff_scope, "_base_attributes", lambda **_: {})
    monkeypatch.setattr(generated_files, "read_base_headers", lambda **_: frozenset())


def _edit_and_oversized_deletion() -> ReviewContext:
    """Build a small source edit beside a deleted workflow over the ceiling.

    Returns:
        The context, as collection would hand it to the scope step.
    """
    rows = (_CEILING * 2) // 50
    removed = "".join(f"-row {index:04d} {'x' * 39}\n" for index in range(rows))
    return ReviewContext(
        base_ref="base",
        head_ref="head",
        changed_files=[
            ChangedFile(path="src/app.py", status="modified", additions=1, deletions=1),
            ChangedFile(path=_WORKFLOW, status="deleted", additions=0, deletions=rows),
        ],
        unified_diff=(
            "diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n"
            "+++ b/src/app.py\n@@ -1 +1 @@\n-value = 1\n+value = 2\n"
            f"diff --git a/{_WORKFLOW} b/{_WORKFLOW}\ndeleted file mode 100644\n"
            f"--- a/{_WORKFLOW}\n+++ /dev/null\n@@ -1,{rows} +0,0 @@\n{removed}"
        ),
    )


async def test_a_deferred_deletion_stays_awaiting_on_every_surface(
    tmp_path: Path,
) -> None:
    """One clean small edit beside an unread deletion is never ``Ready``."""
    scoped = scope_review_diff(
        context=_edit_and_oversized_deletion(),
        ai_config=_CLI,
    )
    assert_that([file.path for file in scoped.changed_files]).is_equal_to(
        ["src/app.py"],
    )
    assert_that([file.path for file in scoped.deferred_files]).is_equal_to(
        [_WORKFLOW],
    )

    result = await _review(scoped, tmp_path)

    coverage = result.coverage
    assert coverage is not None
    assert_that(result.findings).is_empty()
    assert_that(result.readiness_verdict).is_equal_to(ReviewVerdict.INCOMPLETE)
    assert_that(coverage.awaiting).is_equal_to(1)
    assert_that(coverage.eligible).is_equal_to(2)
    assert_that(coverage.complete).is_false()
    assert_that(list(result.awaiting_paths)).is_equal_to([_WORKFLOW])
    assert_that(dict(result.awaiting_reasons)).is_equal_to(
        {_WORKFLOW: DEFERRED_AWAITING_REASON},
    )
    assert_that(result.deferred_over_diff_budget).is_equal_to((_WORKFLOW,))

    board = build_sticky_comment(
        request=StickyRequest(result=result, prior_state=None, head_sha="head"),
    )
    assert_that(board).contains(
        "Lintro Review — ⚠️ Incomplete",
        "Verdict withheld — 1 of 2 files not yet reviewed.",
        f"`{_WORKFLOW}` — {DEFERRED_AWAITING_REASON}",
    )
    assert_that(board).does_not_contain("Lintro Review — ✅ Ready")
    assert_that(board.replace("`", "")).contains(DIFF_BUDGET_GUIDANCE)

    envelope = json.loads(render_review_json(result=result))
    assert_that(envelope["readiness_verdict"]).is_equal_to("incomplete")
    assert_that(envelope["coverage"]["complete"]).is_false()
    assert_that(envelope["coverage"]["awaiting"]).is_equal_to(1)
    assert_that(envelope["findings_coverage_complete"]).is_false()

    tool_result = _review_payload(
        result=result,
        budget=_BudgetPolicy(
            requested_usd=None,
            configured_usd=None,
            effective_usd=None,
            clamped=False,
        ),
    )
    assert_that(tool_result["readiness_verdict"]).is_equal_to("incomplete")
    assert_that(tool_result["coverage"]["complete"]).is_false()
    assert_that(tool_result["coverage"]["awaiting"]).is_equal_to(1)
    assert_that(tool_result["findings_coverage_complete"]).is_false()


def test_only_a_deferred_deletion_stays_in_the_denominator() -> None:
    """A deletion the round read, or one left out on purpose, is not owed."""
    files = [
        ChangedFile(path="src/app.py", status="modified", additions=1, deletions=1),
        ChangedFile(path=_WORKFLOW, status="deleted", additions=0, deletions=9),
        ChangedFile(path="old/uv.lock", status="deleted", additions=0, deletions=9),
    ]

    read = review_eligible_paths(changed_files=files)
    deferred = review_eligible_paths(
        changed_files=files,
        skipped=[
            SkippedFile(path=_WORKFLOW, reason=FileSkipReason.DIFF_BUDGET),
            SkippedFile(path="old/uv.lock", reason=FileSkipReason.GENERATED),
        ],
    )

    assert_that(read).is_equal_to(("src/app.py",))
    assert_that(deferred).is_equal_to((_WORKFLOW, "src/app.py"))


def _no_changes(*skipped: SkippedFile) -> ReviewContextError:
    """Build the empty-selection error preparation raises.

    Args:
        *skipped: Files left out before the selection came up empty.

    Returns:
        The error, with the review head attached as preparation attaches it.
    """
    error = ReviewContextError(
        "No changes left to review.",
        code=ReviewContextErrorCode.NO_CHANGES,
        skipped_files=skipped,
    )
    setattr(error, REVIEW_HEAD_ATTR, "feature")
    return error


def _invoke_skip(
    *,
    error: ReviewContextError,
    state: ReviewState,
) -> tuple[int, dict[str, object]]:
    """Run ``lintro review --output json`` into an empty selection.

    Args:
        error: What preparation raises.
        state: The stored state of the earlier rounds.

    Returns:
        The exit code and the JSON envelope the command printed.
    """
    patches = _mock_review_pipeline()
    with (
        patches["require_ai"],
        patches["get_config"],
        patch("lintro.cli_utils.commands.review.prepare_review", side_effect=error),
        patch(
            "lintro.cli_utils.commands.review.load_prior_review_state",
            return_value=state,
        ),
    ):
        result = CliRunner().invoke(cli, ["review", "--output", "json"])
    start = result.output.index("{")
    return result.exit_code, json.loads(result.output[start:])


def test_an_all_generated_round_keeps_the_open_p1_gate(
    sample_review_result: ReviewResult,
) -> None:
    """A P1 an earlier ``--include-generated`` round left still exits 1."""
    state = advance_review_state(request=StickyRequest(result=sample_review_result))

    code, envelope = _invoke_skip(error=_no_changes(_GENERATED_SKIP), state=state)

    assert_that(code).is_equal_to(1)
    assert_that(envelope["outcome"]).is_equal_to("no_changes")
    assert_that(envelope["review_ran"]).is_false()
    assert_that(envelope["open_p1"]).is_equal_to(1)
    assert_that(envelope["skipped_files"]).is_equal_to(
        [
            {
                "path": "uv.lock",
                "reason": "generated",
                "detail": _GENERATED_SKIP.label,
            },
        ],
    )


def test_an_all_generated_round_without_an_open_p1_exits_zero() -> None:
    """Nothing blocking was left behind, so the skip is clean."""
    code, envelope = _invoke_skip(
        error=_no_changes(_GENERATED_SKIP),
        state=ReviewState(),
    )

    assert_that(code).is_equal_to(0)
    assert_that(envelope).does_not_contain_key("open_p1")


def test_an_empty_selection_with_nothing_left_out_is_not_gated(
    sample_review_result: ReviewResult,
) -> None:
    """A diff with no changes at all keeps its exit: no file went unread."""
    state = advance_review_state(request=StickyRequest(result=sample_review_result))

    code, envelope = _invoke_skip(error=_no_changes(), state=state)

    assert_that(code).is_equal_to(0)
    assert_that(envelope).does_not_contain_key("open_p1")


def test_the_github_skip_names_the_files_and_resolves_nothing(
    sample_review_result: ReviewResult,
) -> None:
    """The banner lists each skipped file and reason over the stored board."""
    request = StickyRequest(result=sample_review_result)
    state = advance_review_state(request=request)
    before = state.to_dict()
    reporter = CommentReporter((build_sticky_comment(request=request),))

    posted = post_review_no_changes_to_github(
        reporter=reporter,
        prior_state=state,
        skipped_files=(_GENERATED_SKIP,),
    )

    assert_that(posted).is_true()
    assert_that(reporter.comments[1]).contains(
        "No reviewable changes, no review ran.",
        "1 open P1 finding from an earlier round stay open",
        "Files left out of the review:",
        "`uv.lock` — generated file or lockfile, excluded by default "
        "(--include-generated) — lockfile, 9,000 bytes",
        "Fail-open default",
    )
    assert_that(state.to_dict()).is_equal_to(before)


def test_the_skip_banner_caps_its_list_and_cannot_ping_anyone() -> None:
    """A long list is counted, and a path cannot carry a live mention."""
    skipped = [
        SkippedFile(path=f"@team-{index}/gen.py", reason=FileSkipReason.GENERATED)
        for index in range(MAX_LISTED_SKIPS + 3)
    ]

    banner = no_changes_banner(skipped_files=skipped, open_p1=0)

    assert_that(banner).contains("… and 3 more")
    assert_that(banner).does_not_contain("@team")
    assert_that(banner).does_not_contain("open P1")
    assert_that(banner.count("/gen.py` — ")).is_equal_to(MAX_LISTED_SKIPS)
    assert_that(no_changes_payload(_no_changes(*skipped))).does_not_contain_key(
        "open_p1",
    )


def _deferred_result() -> ReviewResult:
    """Build a finding-free result that deferred one file over the ceiling.

    Returns:
        The result ``run_review`` would hand the command.
    """
    return ReviewResult(
        metadata=ReviewMetadata(
            model="gpt-4o",
            provider="openai",
            context_window=128_000,
            depth=1,
            chunks_total=1,
            chunks_current=1,
            files_reviewed=1,
            files_total=1,
            checklist_items=0,
            coverage_degradations=(
                CoverageDegradation(
                    reason=CoverageDegradationReason.DIFF_BUDGET_DEFERRED,
                    chunk_index=SYNTHESIS_CHUNK_INDEX,
                    split=False,
                    limit=_CEILING,
                    detail="1 of 2 files deferred",
                    paths=(_WORKFLOW,),
                ),
            ),
        ),
        summary="Reviewed in part.",
        findings=(),
    )


def test_a_finding_free_deferral_fails_the_standalone_command() -> None:
    """Nothing resumes deferred files, so the command exits 1 and says why."""
    patches = _mock_review_pipeline()
    with (
        patches["require_ai"],
        patches["get_config"],
        patches["collect_review_context"],
        patches["classify_changed_files"],
        patches["get_all_checklist_items"],
        patches["select_checklist_items"],
        patches["format_checklist_for_prompt"],
        patches["get_provider"],
        patch(
            "lintro.ai.review.preparation.run_review",
            return_value=_deferred_result(),
        ),
        patches["render_review_output"],
    ):
        result = CliRunner().invoke(cli, ["review"])

    assert_that(result.exit_code).is_equal_to(1)
    assert_that(result.output).contains(
        "Review incomplete: 1 file(s) over ai.cli_max_diff_bytes were not reviewed",
        "Raise ai.cli_max_diff_bytes or narrow with ai.exclude_paths.",
    )
    assert_that(result.output).does_not_contain("resume")


def _latin1_context() -> ReviewContext:
    """Build a diff holding a Latin-1 byte, as git's output is decoded.

    Returns:
        A two-file context whose first file carries the escaped byte.
    """
    line = b"+price = '\xa3100'\n".decode("utf-8", errors="surrogateescape")
    return ReviewContext(
        base_ref="base",
        head_ref="head",
        changed_files=[
            ChangedFile(path="src/menu.py", status="added", additions=1, deletions=0),
            ChangedFile(path="src/app.py", status="added", additions=1, deletions=0),
        ],
        unified_diff=(
            "diff --git a/src/menu.py b/src/menu.py\nnew file mode 100644\n"
            f"--- /dev/null\n+++ b/src/menu.py\n@@ -0,0 +1 @@\n{line}"
            "diff --git a/src/app.py b/src/app.py\nnew file mode 100644\n"
            "--- /dev/null\n+++ b/src/app.py\n@@ -0,0 +1 @@\n+value = 1\n"
        ),
    )


def test_a_retained_latin1_byte_is_sized_and_sent_the_same_way() -> None:
    """Sizing, the backstop and the stdin payload agree on a non-UTF-8 diff."""
    scoped = scope_review_diff(context=_latin1_context(), ai_config=_CLI)
    diff = scoped.unified_diff
    assert_that(scoped.changed_files).is_length(2)

    payload = encode_transport_text(diff)

    assert_that(payload).contains(b"\xa3100")
    assert_that(payload.decode("utf-8", errors="surrogateescape")).is_equal_to(diff)
    assert_that(measure_diff_size(unified_diff=diff).bytes).is_equal_to(len(payload))
    assert_that(diff_scope._size(diff)).is_equal_to(len(payload))
    assert_cli_diff_within_ceiling(context=scoped, cli_max_diff_bytes=len(payload))
    with pytest.raises(ReviewContextError) as raised:
        assert_cli_diff_within_ceiling(
            context=scoped,
            cli_max_diff_bytes=len(payload) - 1,
        )
    assert_that(raised.value.code).is_equal_to(ReviewContextErrorCode.DIFF_TOO_LARGE)


def test_the_ceiling_counts_bytes_at_a_multibyte_boundary() -> None:
    """A two-byte character one byte over the ceiling is over on both sides."""
    body = "+" + "é" * 20 + "\n"
    context = ReviewContext(
        base_ref="base",
        head_ref="head",
        changed_files=[
            ChangedFile(path="docs/a.md", status="added", additions=1, deletions=0),
        ],
        unified_diff=(
            "diff --git a/docs/a.md b/docs/a.md\nnew file mode 100644\n"
            f"--- /dev/null\n+++ b/docs/a.md\n@@ -0,0 +1 @@\n{body}"
        ),
    )
    size = transport_byte_length(context.unified_diff)
    assert_that(size).is_equal_to(len(context.unified_diff) + 20)

    fits = _CLI.model_copy(update={"cli_max_diff_bytes": max(size, 10_000)})
    scoped = scope_review_diff(context=context, ai_config=fits)
    assert_that(scoped.deferred_files).is_empty()
    assert_cli_diff_within_ceiling(context=scoped, cli_max_diff_bytes=size)

    # The last character straddles the ceiling: its first byte fits, its
    # second does not, and a character count would call the diff smaller.
    assert_that(len(context.unified_diff)).is_less_than(size - 1)
    with pytest.raises(ReviewContextError):
        assert_cli_diff_within_ceiling(context=context, cli_max_diff_bytes=size - 1)
    with pytest.raises(ReviewContextError) as raised:
        diff_scope._fit_ceiling(context=context, ceiling=size - 1, strict=False)
    assert_that(raised.value.code).is_equal_to(ReviewContextErrorCode.DIFF_TOO_LARGE)
    assert_that(str(raised.value)).contains(f"{size:,} bytes > {size - 1:,} byte")


def test_a_lone_surrogate_git_never_writes_does_not_raise() -> None:
    """Text that is not an escaped byte is still encoded, never an exception."""
    assert_that(encode_transport_text("a\ud800b")).is_equal_to(b"a?b")
    assert_that(transport_byte_length("a\ud800b")).is_equal_to(3)


async def test_the_cli_transport_sends_the_bytes_the_ceiling_measured() -> None:
    """A prompt holding a Latin-1 byte reaches the agent CLI's stdin intact."""
    prompt = "DIFF\n" + b"+price = '\xa3100'\n".decode(
        "utf-8",
        errors="surrogateescape",
    )
    with (
        patch(
            "lintro.ai.providers.anthropic.provider._find_claude",
            return_value="/usr/local/bin/claude",
        ),
        patch.object(
            cli_transport,
            "encode_transport_text",
            wraps=encode_transport_text,
        ) as encode,
        patch_cli_exec(help_text=CLAUDE_HELP) as mock_run,
    ):
        provider = AnthropicProvider(
            transport=AITransport.CLI,
            cli_bare=CliBareMode.ALWAYS,
        )
        mock_run.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout='{"result":"ok","usage":{"input_tokens":1,"output_tokens":1}}',
            stderr="",
        )
        await provider.complete(prompt)

    sent = [call.args[0] for call in encode.call_args_list if call.args[0] == prompt]
    assert_that(sent).is_not_empty()
    assert_that(encode_transport_text(sent[-1])).ends_with(b"\xa3100'\n")
    assert_that(transport_byte_length(prompt)).is_equal_to(len(prompt))
