"""Visible, explicit agent-CLI isolation on ``lintro review --pr`` (#3759).

Codex keeps the user's own ``config.toml`` on a masked head; every ``--pr``
run states how it was isolated before any model runs; the pull request's own
agent-config changes are flagged; and a run that cannot be isolated is refused
unless ``--allow-unisolated-cli`` came from the command line. Tests read the
spawned argv, the raised error, the notice text and the result metadata.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.ai.cli_bounds import isolate_project_config
from lintro.ai.config import AIConfig
from lintro.ai.effective_config import resolve_effective_ai_config
from lintro.ai.enums import AITransport
from lintro.ai.provider_enum import AIProvider
from lintro.ai.providers.anthropic.provider import AnthropicProvider
from lintro.ai.providers.openai.provider import OpenAIProvider
from lintro.ai.review.cli_isolation import CliIsolation, assess_pr_head
from lintro.ai.review.enums.review_checkout import ReviewCheckout
from lintro.ai.review.enums.review_context_error_code import ReviewContextErrorCode
from lintro.ai.review.exceptions import ReviewContextError
from lintro.ai.review.models.changed_file import ChangedFile
from lintro.ai.review.models.pr_metadata import PRMetadata
from lintro.ai.review.models.review_context import ReviewContext
from lintro.ai.review.models.review_metadata import ReviewMetadata
from lintro.ai.review.models.review_result import ReviewResult
from lintro.ai.review.pr_head import PrHeadWorktree
from lintro.ai.review.preparation import (
    ReviewRunRequest,
    execute_review,
    prepare_review,
)
from lintro.cli import cli
from lintro.config.lintro_config import LintroConfig
from lintro.config.review_config import ReviewConfig
from tests.unit.ai.conftest import patch_cli_exec
from tests.unit.ai.providers.test_cli_project_isolation_2925 import (  # noqa: F401 - fixture
    _CLAUDE_COMPLETION,
    _CLAUDE_HELP,
    _CLAUDE_ISOLATION,
    _CODEX_COMPLETION,
    _binaries_on_path,
    _contains_run,
    _runner,
)
from tests.unit.cli.test_review_command import _mock_review_pipeline

_DOC_OFF = ["-c", "project_doc_max_bytes=0"]
_CODEX_HELP_NO_IGNORE = "  --json\n  --sandbox <mode>\n"


async def _argv(
    provider: Any,
    *,
    completion: str,
    help_text: str,
    version: str,
) -> list[list[str]]:
    """Run one completion on a masked head and return every spawned argv.

    Args:
        provider: The CLI provider under test.
        completion: The fake binary's completion stdout.
        help_text: The fake binary's ``--help`` output.
        version: The fake binary's ``--version`` output.

    Returns:
        The completion argvs.
    """
    calls: list[list[str]] = []
    runner = _runner(
        help_text=help_text,
        completion=completion,
        version=version,
        calls=calls,
    )
    with (
        patch_cli_exec(side_effect=runner),
        isolate_project_config(True, workspace_masked=True),
    ):
        await provider.complete("Review this diff", repo_root="/tmp/head")
    return calls


@pytest.mark.usefixtures("_binaries_on_path")
async def test_codex_keeps_the_user_config_on_a_masked_head() -> None:
    """No ``--ignore-user-config``: ``~/.codex/config.toml`` providers still apply."""
    calls = await _argv(
        OpenAIProvider(transport=AITransport.CLI),
        completion=_CODEX_COMPLETION,
        help_text=_CODEX_HELP_NO_IGNORE,
        version="codex-cli 0.159.2",
    )

    assert_that(calls).is_length(1)
    assert_that(_contains_run(calls[0], _DOC_OFF)).is_true()
    assert_that(calls[0]).does_not_contain("--ignore-user-config")


@pytest.mark.usefixtures("_binaries_on_path")
async def test_codex_drops_the_user_config_only_when_the_head_is_unmasked() -> None:
    """An ``--allow-unisolated-cli`` run on a full head keeps #2925's flag."""
    calls: list[list[str]] = []
    runner = _runner(
        help_text="  --json\n  --ignore-user-config\n",
        completion=_CODEX_COMPLETION,
        version="codex-cli 0.159.2",
        calls=calls,
    )
    provider = OpenAIProvider(transport=AITransport.CLI)
    with (
        patch_cli_exec(side_effect=runner),
        isolate_project_config(True, workspace_masked=False),
    ):
        await provider.complete("Review this diff", repo_root="/tmp/head")

    assert_that(_contains_run(calls[0], [*_DOC_OFF, "--ignore-user-config"])).is_true()


@pytest.mark.usefixtures("_binaries_on_path")
async def test_claude_keeps_its_isolation_flags_on_a_masked_head() -> None:
    """Masking is a second layer for Claude, never a replacement for its flags."""
    calls = await _argv(
        AnthropicProvider(transport=AITransport.CLI),
        completion=_CLAUDE_COMPLETION,
        help_text=_CLAUDE_HELP,
        version="2.1.318 (Claude Code)",
    )

    assert_that(_contains_run(calls[0], _CLAUDE_ISOLATION)).is_true()


def _context(
    tmp_path: Path,
    *,
    head_repo: str = "o/r",
    masked: bool = True,
    checkout: ReviewCheckout = ReviewCheckout.HEAD,
) -> ReviewContext:
    """Build a ``--pr`` context whose pull request touches agent configuration.

    Args:
        tmp_path: Directory standing in for the head worktree.
        head_repo: The head repository; another name makes it a fork.
        masked: Whether the head worktree was masked.
        checkout: What the agent's working directory holds.

    Returns:
        The review context.
    """
    changed = [
        ChangedFile(
            path=".cursor/hooks.json",
            status="added",
            additions=3,
            deletions=0,
        ),
        ChangedFile(path="pkg/AGENTS.md", status="modified", additions=1, deletions=1),
        ChangedFile(path="CLAUDE.md", status="deleted", additions=0, deletions=2),
        ChangedFile(path="src/app.py", status="modified", additions=1, deletions=1),
    ]
    tree = tmp_path / "head"
    tree.mkdir(exist_ok=True)
    return ReviewContext(
        base_ref="a",
        head_ref="b",
        changed_files=changed,
        unified_diff="",
        pr_metadata=PRMetadata(
            title="t",
            body="",
            number=1,
            repo="o/r",
            head_repo=head_repo,
        ),
        checkout=checkout,
        repo_root=str(tree),
        head_worktree=PrHeadWorktree(
            path=str(tree),
            repo_root="",
            head_oid="b",
            masked=masked,
            masked_paths=(".cursor/hooks.json", "pkg/AGENTS.md") if masked else (),
        ),
    )


def _ai(provider: str, transport: str = "cli") -> AIConfig:
    """Build an AI config for *provider* on *transport*.

    Args:
        provider: Provider name.
        transport: Transport name.

    Returns:
        The config.
    """
    return AIConfig(
        enabled=True,
        review=True,
        provider=AIProvider(provider),
        transport=AITransport(transport),
    )


@pytest.mark.parametrize(
    ("provider", "transport", "masked", "expected"),
    [
        ("anthropic", "cli", True, CliIsolation.CLI_ENFORCED),
        ("anthropic", "cli", False, CliIsolation.CLI_ENFORCED),
        ("openai", "cli", True, CliIsolation.WORKSPACE_MASKED),
        ("openai", "cli", False, CliIsolation.UNISOLATED),
        ("cursor", "cli", True, CliIsolation.WORKSPACE_MASKED),
        ("openai", "api", True, None),
    ],
)
def test_each_pr_run_reports_its_isolation(
    tmp_path: Path,
    provider: str,
    transport: str,
    masked: bool,
    expected: CliIsolation | None,
) -> None:
    """Same-repository PRs: the status the run prints and stamps."""
    assessment = assess_pr_head(
        context=_context(tmp_path, masked=masked),
        ai_config=_ai(provider, transport),
        allow_unisolated_cli=not masked,
    )

    assert_that(assessment).is_not_none()
    assert_that(getattr(assessment, "isolation", "missing")).is_equal_to(expected)
    notices = " ".join(text for _, text in assessment.notices()) if assessment else ""
    if expected is not None:
        assert_that(notices).contains(f"Agent CLI isolation: {expected.value}")


def test_a_fork_pr_on_cursor_is_refused_without_the_flag(tmp_path: Path) -> None:
    """Cursor cannot switch hooks off; a fork's author needs no write access."""
    with pytest.raises(ReviewContextError) as caught:
        assess_pr_head(
            context=_context(tmp_path, head_repo="someone/r"),
            ai_config=_ai("cursor"),
            allow_unisolated_cli=False,
        )

    assert_that(caught.value.code).is_equal_to(
        ReviewContextErrorCode.PR_HEAD_UNISOLATED,
    )
    assert_that(str(caught.value)).contains("--allow-unisolated-cli", "fork")


def test_a_fork_pr_on_cursor_with_the_flag_runs_masked_and_says_so(
    tmp_path: Path,
) -> None:
    """The opt-in is visible in the notice; Codex forks need no opt-in."""
    cursor = assess_pr_head(
        context=_context(tmp_path, head_repo="someone/r"),
        ai_config=_ai("cursor"),
        allow_unisolated_cli=True,
    )
    codex = assess_pr_head(
        context=_context(tmp_path, head_repo="someone/r"),
        ai_config=_ai("openai"),
        allow_unisolated_cli=False,
    )

    assert_that(getattr(cursor, "isolation", None)).is_equal_to(
        CliIsolation.WORKSPACE_MASKED,
    )
    warnings = [text for warn, text in cursor.notices() if warn] if cursor else []
    assert_that(" ".join(warnings)).contains("Fork pull request on the Cursor CLI")
    assert_that(getattr(codex, "isolation", None)).is_equal_to(
        CliIsolation.WORKSPACE_MASKED,
    )


def test_agent_config_changes_are_flagged_before_review(tmp_path: Path) -> None:
    """Added and modified config is listed; a deletion or ordinary file is not."""
    assessment = assess_pr_head(
        context=_context(tmp_path),
        ai_config=_ai("openai"),
        allow_unisolated_cli=False,
    )
    plain = assess_pr_head(
        context=_context(tmp_path, checkout=ReviewCheckout.NONE),
        ai_config=_ai("openai"),
        allow_unisolated_cli=False,
    )

    changes = getattr(assessment, "config_changes", ())
    assert_that(changes).is_equal_to((".cursor/hooks.json", "pkg/AGENTS.md"))
    text = " ".join(t for _, t in assessment.notices()) if assessment else ""
    assert_that(text).contains("adds or changes agent configuration", "pkg/AGENTS.md")
    assert_that(text).does_not_contain("CLAUDE.md", "src/app.py")
    # A run with no head tree has no isolation line, only the config flag.
    assert_that(getattr(plain, "isolation", "missing")).is_none()


def _request(tmp_path: Path, *, allow: bool) -> ReviewRunRequest:
    """Build a ``--pr`` review request.

    Args:
        tmp_path: Workspace root.
        allow: Whether ``--allow-unisolated-cli`` was passed.

    Returns:
        The request.
    """
    return ReviewRunRequest(
        workspace_root=tmp_path,
        lintro_config=LintroConfig(),
        pr_number=1,
        repo="o/r",
        allow_unisolated_cli=allow,
    )


def test_prepare_refuses_a_cursor_fork_before_any_provider_exists(
    tmp_path: Path,
) -> None:
    """The refusal comes from preparation, which builds no provider; the tree goes."""
    context = _context(tmp_path, head_repo="someone/r")
    resolved = resolve_effective_ai_config(
        {"enabled": True, "review": True, "provider": "cursor", "transport": "cli"},
        diagnostics=False,
    )
    with (
        patch(
            "lintro.ai.review.preparation.collect_review_context",
            return_value=context,
        ),
        pytest.raises(ReviewContextError, match="allow-unisolated-cli"),
    ):
        prepare_review(_request(tmp_path, allow=False), resolved=resolved)

    assert_that((tmp_path / "head").exists()).is_false()


def test_the_result_metadata_carries_isolation_and_config_changes(
    tmp_path: Path,
) -> None:
    """``--output json`` readers see the status and the flagged files."""
    seen: list[dict[str, Any]] = []

    def _collect(**kwargs: Any) -> ReviewContext:
        seen.append(kwargs)
        return _context(tmp_path)

    resolved = resolve_effective_ai_config(
        {"enabled": True, "review": True, "provider": "openai", "transport": "cli"},
        diagnostics=False,
    )
    stub = ReviewResult(
        metadata=ReviewMetadata(
            model="m",
            provider="openai",
            context_window=1,
            depth=1,
            chunks_total=1,
            chunks_current=1,
            files_reviewed=1,
            files_total=1,
            checklist_items=0,
        ),
        summary="done",
    )
    with patch(
        "lintro.ai.review.preparation.collect_review_context",
        side_effect=_collect,
    ):
        prepared = prepare_review(_request(tmp_path, allow=True), resolved=resolved)
    with patch("lintro.ai.review.preparation.run_review", return_value=stub):
        result = execute_review(prepared, provider=MagicMock())

    assert_that(seen[0]).contains_entry({"allow_unisolated_cli": True})
    assert_that(result.metadata.cli_isolation).is_equal_to("workspace-masked")
    assert_that(result.metadata.agent_config_changes).is_equal_to(
        (".cursor/hooks.json", "pkg/AGENTS.md"),
    )


def test_the_flag_comes_from_the_command_line_only() -> None:
    """``--allow-unisolated-cli`` reaches collection; no config key can set it."""
    mock_collect = MagicMock(return_value=MagicMock(changed_files=[], unified_diff=""))
    patches = _mock_review_pipeline(mock_collect=mock_collect)
    with (
        patches["require_ai"],
        patches["get_config"],
        patches["collect_review_context"],
        patches["classify_changed_files"],
        patches["get_all_checklist_items"],
        patches["select_checklist_items"],
        patches["format_checklist_for_prompt"],
        patches["get_provider"],
        patches["run_review"],
        patches["render_review_output"],
    ):
        result = CliRunner().invoke(
            cli,
            ["review", "--pr", "5", "--repo", "o/r", "--allow-unisolated-cli"],
        )
    from_config = resolve_effective_ai_config(
        {
            "enabled": True,
            "review": True,
            "provider": "cursor",
            "allow_unisolated_cli": True,
        },
        diagnostics=False,
    )

    assert_that(result.exit_code).is_equal_to(0)
    assert_that(mock_collect.call_args.kwargs).contains_entry(
        {"allow_unisolated_cli": True},
    )
    assert_that(hasattr(from_config.config, "allow_unisolated_cli")).is_false()
    assert_that(ReviewConfig.model_fields).does_not_contain_key("allow_unisolated_cli")
