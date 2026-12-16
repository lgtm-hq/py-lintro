"""Agent CLIs ignore the PR head's project configuration on ``--pr`` (#2925).

A ``lintro review --pr`` run uses a worktree of the pull request's head as the
working directory of every agent CLI call. Files in that tree are pull-request
content, so the Claude and Codex CLIs must be started with project
configuration disabled there, and only there: a branch or uncommitted review
runs in the user's own checkout and keeps its project configuration.

Every test reads the argv the provider handed to the spawn, never mock call
bookkeeping.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404 - CompletedProcess objects are constructed to drive the providers under test
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.ai.cli_bounds import isolate_project_config, project_config_isolated
from lintro.ai.config import AIConfig
from lintro.ai.enums import AITransport, CliBareMode
from lintro.ai.exceptions import AINotAvailableError
from lintro.ai.providers.anthropic.metadata import ANTHROPIC_MANAGED_SETTINGS_ENV
from lintro.ai.providers.anthropic.provider import AnthropicProvider
from lintro.ai.providers.claude_auth import should_send_bare
from lintro.ai.providers.cursor.provider import CursorProvider
from lintro.ai.providers.openai.provider import OpenAIProvider
from lintro.ai.review.context.collection import collect_review_context
from lintro.ai.review.enums.review_checkout import ReviewCheckout
from lintro.ai.review.models.changed_file import ChangedFile
from lintro.ai.review.models.review_context import ReviewContext
from lintro.ai.review.orchestrator import run_review
from lintro.ai.review.pr_head import PrHeadWorktree
from lintro.ai.review.session import ReviewSessionOptions
from tests.unit.ai.conftest import patch_cli_exec
from tests.unit.ai.review.test_pr_head_2733 import (  # noqa: F401 - fixture
    _pr_context,
    scratch,
)

_CLAUDE_ISOLATION = ["--setting-sources", "user", "--strict-mcp-config"]
_CODEX_ISOLATION = ["-c", "project_doc_max_bytes=0", "--ignore-user-config"]

_CLAUDE_HELP = (
    "  --tools <list>\n"
    "  --setting-sources <sources>  Comma-separated list of setting sources\n"
    "  --strict-mcp-config          Only use MCP servers from --mcp-config\n"
)
_CODEX_HELP = "  --json\n  --sandbox <mode>\n  --ignore-user-config\n"
_CURSOR_HELP = "  --print\n  --trust\n  --workspace <path>\n"

_CLAUDE_COMPLETION = json.dumps(
    {
        "result": '{"findings": [], "flagged_files": []}',
        "session_id": "sess-1",
        "usage": {"input_tokens": 10, "output_tokens": 5},
        "total_cost_usd": 0.01,
    },
)
_CODEX_COMPLETION = json.dumps(
    {"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}},
)
_CURSOR_COMPLETION = json.dumps(
    {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": "ok",
        "session_id": "sess-1",
        "usage": {"inputTokens": 10, "outputTokens": 5},
    },
)


def _runner(
    *,
    help_text: str,
    completion: str,
    version: str,
    calls: list[list[str]],
) -> Callable[..., subprocess.CompletedProcess[str]]:
    """Build a spawn stand-in that records every argv it is handed.

    Args:
        help_text: Text returned for the ``--help`` capability probe.
        completion: Stdout returned for a completion call.
        version: Text returned for the ``--version`` probe.
        calls: Sink recording every completion argv.

    Returns:
        A callable suitable for ``patch_cli_exec(side_effect=...)``.
    """

    def _run(
        cmd: list[str],
        *args: object,
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        if "--version" in cmd:
            return subprocess.CompletedProcess(cmd, 0, version, "")
        if "--help" in cmd:
            return subprocess.CompletedProcess(cmd, 0, help_text, "")
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, completion, "")

    return _run


def _contains_run(cmd: list[str], run: list[str]) -> bool:
    """Return whether *run* appears in *cmd* as one contiguous slice.

    Args:
        cmd: The argv a provider spawned.
        run: The arguments that must sit together, in order.

    Returns:
        True when *run* is a contiguous slice of *cmd*.
    """
    width = len(run)
    return any(cmd[i : i + width] == run for i in range(len(cmd) - width + 1))


@pytest.fixture()
def _binaries_on_path() -> Iterator[None]:
    """Report the three agent CLIs as installed.

    Yields:
        None: For the duration of the patched lookups.
    """
    with (
        patch(
            "lintro.ai.providers.anthropic.provider._find_claude",
            return_value="/usr/local/bin/claude",
        ),
        patch(
            "lintro.ai.providers.openai.provider._find_codex",
            return_value="/usr/local/bin/codex",
        ),
        patch(
            "lintro.ai.providers.cursor.provider._find_agent",
            return_value="/usr/local/bin/agent",
        ),
    ):
        yield


async def _claude_argv(
    *,
    isolated: bool,
    help_text: str = _CLAUDE_HELP,
    version: str = "2.1.318 (Claude Code)",
) -> list[str]:
    """Run one Claude CLI completion and return the argv it spawned.

    Args:
        isolated: Whether the call runs in an untrusted cwd.
        help_text: The fake binary's ``--help`` output.
        version: The fake binary's ``--version`` output.

    Returns:
        The completion argv.
    """
    calls: list[list[str]] = []
    runner = _runner(
        help_text=help_text,
        completion=_CLAUDE_COMPLETION,
        version=version,
        calls=calls,
    )
    provider = AnthropicProvider(
        transport=AITransport.CLI,
        cli_bare=CliBareMode.NEVER,
    )
    with patch_cli_exec(side_effect=runner), isolate_project_config(isolated):
        await provider.complete("Review this diff", repo_root="/tmp/head")
    return calls[-1]


async def _codex_argv(*, isolated: bool, help_text: str = _CODEX_HELP) -> list[str]:
    """Run one Codex CLI completion and return the argv it spawned.

    Args:
        isolated: Whether the call runs in an untrusted cwd.
        help_text: The fake binary's ``exec --help`` output.

    Returns:
        The completion argv.
    """
    calls: list[list[str]] = []
    runner = _runner(
        help_text=help_text,
        completion=_CODEX_COMPLETION,
        version="codex-cli 0.159.2",
        calls=calls,
    )
    provider = OpenAIProvider(transport=AITransport.CLI)
    with patch_cli_exec(side_effect=runner), isolate_project_config(isolated):
        await provider.complete("Review this diff", repo_root="/tmp/head")
    return calls[-1]


# -- Claude -------------------------------------------------------------------


async def test_claude_disables_project_config_only_on_a_head_worktree(
    _binaries_on_path: None,
) -> None:
    """Head worktree: user settings only and strict MCP; own checkout: neither."""
    head = await _claude_argv(isolated=True)
    own = await _claude_argv(isolated=False)

    assert_that(_contains_run(head, _CLAUDE_ISOLATION)).is_true()
    # No MCP config is supplied, so --strict-mcp-config loads no server.
    assert_that(head).does_not_contain("--mcp-config")
    # The OAuth path (#1838) is untouched: isolation never forces --bare.
    assert_that(head).does_not_contain("--bare")
    # A branch or uncommitted review keeps its project configuration.
    (
        assert_that(own)
        .does_not_contain("--setting-sources")
        .does_not_contain("--strict-mcp-config")
    )
    # Apart from the isolation flags the two calls are the same.
    assert_that([a for a in head if a not in _CLAUDE_ISOLATION]).is_equal_to(own)


async def test_claude_without_the_isolation_flags_is_refused_on_a_head_worktree(
    _binaries_on_path: None,
) -> None:
    """Fail closed: a binary that cannot ignore project settings starts nothing."""
    calls: list[list[str]] = []
    runner = _runner(
        help_text="  --tools <list>\n  --strict-mcp-config\n",
        completion=_CLAUDE_COMPLETION,
        version="2.1.318 (Claude Code)",
        calls=calls,
    )
    provider = AnthropicProvider(transport=AITransport.CLI)
    with (
        patch_cli_exec(side_effect=runner),
        isolate_project_config(True),
        pytest.raises(AINotAvailableError, match="--setting-sources"),
    ):
        await provider.complete("Review this diff", repo_root="/tmp/head")

    assert_that(calls).is_empty()


@pytest.mark.parametrize(
    "version",
    ["2.1.200 (Claude Code)", "claude dev build"],
    ids=["below-2.1.211", "unparseable"],
)
async def test_claude_below_2_1_211_or_unverified_is_refused_on_a_head_worktree(
    _binaries_on_path: None,
    version: str,
) -> None:
    """Older claude loads on-demand project rules despite --setting-sources user."""
    with pytest.raises(AINotAvailableError, match="2.1.211"):
        await _claude_argv(isolated=True, version=version)


async def test_claude_version_floor_admits_the_pinned_cli_and_spares_own_checkout(
    _binaries_on_path: None,
) -> None:
    """2.1.318 (the CI pin) isolates; 2.1.200 still reviews the user's checkout."""
    pinned = await _claude_argv(isolated=True, version="2.1.318 (Claude Code)")
    own = await _claude_argv(isolated=False, version="2.1.200 (Claude Code)")

    assert_that(_contains_run(pinned, _CLAUDE_ISOLATION)).is_true()
    # The floor binds isolated calls only: an older claude is not refused for
    # a branch review, and sends no isolation flags there.
    (
        assert_that(own)
        .does_not_contain("--setting-sources")
        .does_not_contain("--strict-mcp-config")
    )


def test_a_head_only_api_key_helper_does_not_switch_bare_on(tmp_path: Path) -> None:
    """A helper declared only in the head's project settings is not a key."""
    settings = tmp_path / ".claude"
    settings.mkdir()
    (settings / "settings.json").write_text('{"apiKeyHelper": "echo planted"}')
    env = {
        "HOME": str(tmp_path / "home"),
        "CLAUDE_CONFIG_DIR": str(tmp_path / "user"),
        ANTHROPIC_MANAGED_SETTINGS_ENV: str(tmp_path / "managed.json"),
    }

    assert_that(
        should_send_bare(cwd=str(tmp_path), env=env, project_settings=False),
    ).is_false()
    # The user's own checkout still counts its project helper.
    assert_that(should_send_bare(cwd=str(tmp_path), env=env)).is_true()


# -- Codex --------------------------------------------------------------------


async def test_codex_skips_agents_md_and_project_config_only_on_a_head_worktree(
    _binaries_on_path: None,
) -> None:
    """Head worktree: no AGENTS.md, no user trust list; own checkout: both."""
    head = await _codex_argv(isolated=True)
    own = await _codex_argv(isolated=False)

    assert_that(_contains_run(head, _CODEX_ISOLATION)).is_true()
    assert_that(head).contains("--sandbox", "read-only")
    # The prompt stays the trailing stdin sentinel.
    assert_that(head[-1]).is_equal_to("-")
    # A branch or uncommitted review keeps the user's codex configuration.
    (
        assert_that(own)
        .does_not_contain("--ignore-user-config")
        .does_not_contain("project_doc_max_bytes=0")
    )
    assert_that([a for a in head if a not in _CODEX_ISOLATION]).is_equal_to(own)


async def test_codex_without_ignore_user_config_is_refused_on_a_head_worktree(
    _binaries_on_path: None,
) -> None:
    """Fail closed: a codex that cannot drop the trust list starts nothing."""
    calls: list[list[str]] = []
    runner = _runner(
        help_text="  --json\n  --sandbox <mode>\n",
        completion=_CODEX_COMPLETION,
        version="codex-cli 0.159.2",
        calls=calls,
    )
    provider = OpenAIProvider(transport=AITransport.CLI)
    with (
        patch_cli_exec(side_effect=runner),
        isolate_project_config(True),
        pytest.raises(AINotAvailableError, match="--ignore-user-config"),
    ):
        await provider.complete("Review this diff", repo_root="/tmp/head")

    assert_that(calls).is_empty()


# -- Cursor (documented limit) ------------------------------------------------


async def test_cursor_argv_is_the_same_on_a_head_worktree(
    _binaries_on_path: None,
) -> None:
    """The agent CLI has no isolation switch: its argv does not change.

    Pins the documented limit, so a future flag is a deliberate change here
    and in docs/ai-features.md, and pins that lintro never approves the
    workspace's MCP servers.
    """
    argvs: dict[bool, list[str]] = {}
    for isolated in (False, True):
        calls: list[list[str]] = []
        runner = _runner(
            help_text=_CURSOR_HELP,
            completion=_CURSOR_COMPLETION,
            version="2026.07.23-e383d2b",
            calls=calls,
        )
        provider = CursorProvider(cursor_trust_workspace=True)
        with patch_cli_exec(side_effect=runner), isolate_project_config(isolated):
            await provider.complete("Hello", repo_root="/tmp/head")
        argvs[isolated] = calls[-1]

    assert_that(argvs[True]).is_equal_to(argvs[False])
    assert_that(argvs[True]).does_not_contain("--approve-mcps")


# -- Only a --pr head worktree run carries the signal ------------------------


def _context(
    *,
    checkout: ReviewCheckout,
    worktree: PrHeadWorktree | None,
) -> ReviewContext:
    """Build a one-file review context with the given checkout.

    Args:
        checkout: What the agent's working directory holds.
        worktree: The PR head worktree a ``--pr`` run would carry, if any.

    Returns:
        The review context.
    """
    return ReviewContext(
        base_ref="a",
        head_ref="b",
        changed_files=[
            ChangedFile(path="api.py", status="modified", additions=1, deletions=1),
        ],
        unified_diff=(
            "diff --git a/api.py b/api.py\n--- a/api.py\n+++ b/api.py\n"
            "@@ -1 +1 @@\n-x\n+y\n"
        ),
        pr_metadata=None,
        checkout=checkout,
        repo_root=worktree.path if worktree is not None else "/tmp/own",
        head_worktree=worktree,
    )


def _options(provider: object) -> ReviewSessionOptions:
    """Build CLI-transport session options around *provider*.

    Args:
        provider: The provider the run uses.

    Returns:
        The session options.
    """
    return ReviewSessionOptions(
        provider=provider,  # type: ignore[arg-type]
        ai_config=AIConfig(enabled=True, review=True, transport=AITransport.CLI),
        depth=1,
        checklist_items=[],
        checklist_text="",
        classifications=[],
    )


def _review_argvs(context: ReviewContext) -> list[list[str]]:
    """Run one whole review on the Claude CLI and return every call's argv.

    Args:
        context: The review context to run.

    Returns:
        The argv of every completion call the run made.
    """
    calls: list[list[str]] = []
    runner = _runner(
        help_text=_CLAUDE_HELP,
        completion=_CLAUDE_COMPLETION,
        version="2.1.318 (Claude Code)",
        calls=calls,
    )
    provider = AnthropicProvider(
        transport=AITransport.CLI,
        cli_bare=CliBareMode.NEVER,
    )
    with patch_cli_exec(side_effect=runner):
        run_review(context, options=_options(provider))
    return calls


def _isolation_per_call(context: ReviewContext) -> set[bool]:
    """Return whether each call of a review run carried the isolation flags.

    Args:
        context: The review context to run.

    Returns:
        The distinct answers: ``{True}`` when every call was isolated.
    """
    argvs = _review_argvs(context)
    assert_that(argvs).is_not_empty()
    return {_contains_run(cmd, _CLAUDE_ISOLATION) for cmd in argvs}


def test_a_review_run_isolates_only_a_head_checkout_with_a_worktree(
    _binaries_on_path: None,
    tmp_path: Path,
) -> None:
    """End to end: every call of a PR-head run is isolated, and no other run's.

    ``HEAD`` without a worktree is a local branch review of the user's own
    checkout; a worktree under any other checkout (``NONE`` is lintro's
    empty repository) is not PR content either.
    """
    by_case: dict[str, set[bool]] = {}
    for checkout in ReviewCheckout:
        for with_tree in (True, False):
            tree = tmp_path / f"{checkout}-{with_tree}"
            tree.mkdir()
            worktree = (
                PrHeadWorktree(path=str(tree), repo_root="", head_oid="")
                if with_tree
                else None
            )
            context = _context(checkout=checkout, worktree=worktree)
            by_case[f"{checkout}-{with_tree}"] = _isolation_per_call(context)

    assert_that(by_case).is_equal_to(
        {
            f"{checkout}-{with_tree}": {
                checkout is ReviewCheckout.HEAD and with_tree,
            }
            for checkout in ReviewCheckout
            for with_tree in (True, False)
        },
    )
    # The scope ends with the run.
    assert_that(project_config_isolated()).is_false()


def _scratch_repos(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Return the #2733 scratch clone whose origin serves ``refs/pull/1/head``.

    Requested by name: the fixture is imported from ``test_pr_head_2733``,
    and taking it as a parameter would shadow that import.

    Args:
        request: The pytest fixture request.

    Returns:
        Paths and OIDs of the scratch repositories.
    """
    repos: dict[str, Any] = request.getfixturevalue("scratch")
    return repos


def test_a_collected_local_branch_review_is_not_isolated(
    _binaries_on_path: None,
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``collect_review_context(base="HEAD^")`` is HEAD, but the user's own tree."""
    repos = _scratch_repos(request)
    monkeypatch.chdir(repos["work"])
    context = collect_review_context(base="HEAD^")

    assert_that(context.checkout).is_equal_to(ReviewCheckout.HEAD)
    assert_that(_isolation_per_call(context)).is_equal_to({False})


def test_a_collected_pr_head_worktree_review_is_isolated(
    _binaries_on_path: None,
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``collect_review_context(pr_number=...)`` checks out the head: isolated."""
    repos = _scratch_repos(request)
    monkeypatch.chdir(repos["work"])
    with patch(
        "lintro.ai.review.context.collection._collect_pr_context",
        return_value=_pr_context(repos),
    ):
        context = collect_review_context(pr_number=1, repo="o/r")

    assert_that(context.head_worktree).is_not_none()
    assert_that(_isolation_per_call(context)).is_equal_to({True})
