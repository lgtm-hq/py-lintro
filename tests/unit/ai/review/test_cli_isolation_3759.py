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
from lintro.ai.effective_config import resolve_effective_ai_config
from lintro.ai.enums import AITransport
from lintro.ai.providers.anthropic.provider import AnthropicProvider
from lintro.ai.providers.openai.provider import OpenAIProvider
from lintro.ai.review.enums.checklist_display import ChecklistDisplay
from lintro.ai.review.enums.review_strictness import ReviewStrictness
from lintro.ai.review.exceptions import ReviewContextError
from lintro.ai.review.models.review_context import ReviewContext
from lintro.ai.review.models.review_metadata import ReviewMetadata
from lintro.ai.review.models.review_result import ReviewResult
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
from tests.unit.ai.review.test_pr_origin_3759 import make_context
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
    context = make_context(tmp_path, head_repo="someone/r")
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
        return make_context(tmp_path)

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


def test_the_isolation_status_is_printed_under_normal_logging(tmp_path: Path) -> None:
    """The real CLI shows the normal status, not only warnings, before the run."""
    context = make_context(tmp_path)
    config = MagicMock(ai={"enabled": True, "provider": "openai", "transport": "cli"})
    config.review.depth = 1
    config.review.strictness = ReviewStrictness.BALANCED
    config.review.force_semantic_chunking = False
    config.review.checklist_display = ChecklistDisplay.OFF
    patches = _mock_review_pipeline(
        mock_collect=MagicMock(return_value=context),
        mock_config=config,
    )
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
        result = CliRunner().invoke(cli, ["review", "--pr", "5", "--repo", "o/r"])

    assert_that(result.exit_code).is_equal_to(0)
    assert_that(result.output).contains(
        "Agent CLI isolation: workspace-masked",
        "2 agent-config path(s) masked",
        "adds or changes agent configuration (.cursor/hooks.json, pkg/AGENTS.md)",
    )
