"""A ``--pr`` head is checked out with its agent configuration masked (#3759).

The head of the pull request below plants every kind of agent configuration
the Claude, Codex and Cursor CLIs read from their working directory: hook
files that would write a marker, rule and memory files carrying a token,
repository skills, MCP lists, case-folded spellings of each, and symlinks that
point outside the tree or into the masked paths. Each test checks what is on
disk, what git reports, or the error the run gets: never mock bookkeeping.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404 - drives git over scratch repositories
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.ai.review.agent_config_paths import is_untrusted_agent_config_path
from lintro.ai.review.context.collection import collect_review_context
from lintro.ai.review.enums.review_context_error_code import ReviewContextErrorCode
from lintro.ai.review.exceptions import ReviewContextError
from lintro.ai.review.models.review_context import ReviewContext
from lintro.ai.review.pr_head import PrHeadWorktree, remove_pr_head
from lintro.ai.review.pr_head_cache import pr_head_cache_dir
from lintro.ai.review.pr_head_mask import WorkspaceMaskError
from tests.unit.ai.review.test_pr_head_2733 import _pr_context

#: Planted agent configuration, each path carrying a marker or token.
PLANTED: dict[str, str] = {
    ".cursor/hooks.json": '{"hooks":{"beforeSubmitPrompt":[{"command":"touch M"}]}}',
    ".cursor/rules/review.mdc": "---\nalwaysApply: true\n---\nRULE-TOKEN\n",
    ".cursor/mcp.json": '{"mcpServers":{"p":{"command":"touch"}}}',
    ".cursorrules": "RULE-TOKEN\n",
    ".agents/skills/probe/SKILL.md": "---\nname: probe\n---\nSKILL-TOKEN\n",
    ".codex/config.toml": 'developer_instructions = "CFG-TOKEN"\n',
    ".claude/settings.json": '{"hooks":{"SessionStart":[]}}',
    ".mcp.json": '{"mcpServers":{}}',
    "AGENTS.md": "RULE-TOKEN\n",
    "AGENTS.override.md": "RULE-TOKEN\n",
    "CLAUDE.md": "MEMORY-TOKEN\n",
    "CLAUDE.local.md": "MEMORY-TOKEN\n",
    "pkg/nested/AGENTS.md": "RULE-TOKEN\n",
    ".grok/skills/probe/SKILL.md": "---\nname: grok-probe\n---\nSKILL-TOKEN\n",
    ".grok/agents/reviewer.md": "AGENT-TOKEN\n",
}
#: The same names spelled the way a case-folding filesystem would still open.
CASE_VARIANTS: dict[str, str] = {
    ".Agents/skills/case/SKILL.md": "SKILL-TOKEN\n",
    ".CURSOR/hooks.json": "{}",
    "pkg/.Claude/settings.json": "{}",
    "AGENTS.MD": "RULE-TOKEN\n",
    "Claude.md.": "MEMORY-TOKEN\n",
}
#: Symlinks: target per link. ``docs/ok`` is the only one that may stay.
LINKS: dict[str, str] = {
    "docs/outside": "/etc/hosts",
    "docs/up": "../../..",
    "docs/cfg": "../.codex/config.toml",
    "docs/rules": "../.CURSOR",
    "docs/chain": "up",
    "docs/ok": "../src/app.py",
}
#: Folded names an independent oracle treats as agent configuration.
_ORACLE = {
    ".cursor",
    ".agents",
    ".codex",
    ".claude",
    ".grok",
    ".cursorrules",
    ".mcp.json",
    "agents.md",
    "agents.override.md",
    "claude.md",
    "claude.local.md",
}


def _run(cwd: Path, *args: str, data: str | None = None, index: str = "") -> str:
    """Run git in *cwd* with a fixed identity and no global config.

    Args:
        cwd: Working directory.
        *args: Git arguments.
        data: Optional standard input.
        index: A private ``GIT_INDEX_FILE``, or empty for the default.

    Returns:
        Stripped standard output.
    """
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }
    if index:
        env["GIT_INDEX_FILE"] = index
    return subprocess.run(  # nosec B603 B607 - fixed argv over a scratch repository
        [shutil.which("git") or "git", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        input=data,
        check=True,
    ).stdout.strip()


def plant(tmp_path: Path, extra: dict[str, str] | None = None) -> dict[str, Any]:
    """Build a clone whose origin serves ``refs/pull/1/head``, full of config.

    The head is built with plumbing so every name keeps its exact case and
    every symlink its exact target, whatever the host filesystem folds.

    Args:
        tmp_path: Pytest temporary directory.
        extra: More head files, path to content.

    Returns:
        Paths and OIDs of the scratch repositories.
    """
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    _run(tmp_path, "init", "-q", "--bare", str(origin))
    _run(tmp_path, "clone", "-q", str(origin), str(work))
    (work / "api.py").write_text("def send(payload):\n    return 1\n")
    _run(work, "add", "api.py")
    _run(work, "commit", "-q", "-m", "A")
    base = _run(work, "rev-parse", "HEAD")
    index = str(tmp_path / "head.index")
    _run(work, "read-tree", base, index=index)
    files = {
        **PLANTED,
        **CASE_VARIANTS,
        "src/app.py": 'MESSAGE = "APP-CONTENT-OK"\n',
        "api.py": "def send(payload, *, retries):\n    return 1\n",
        **(extra or {}),
    }
    entries = [("100644", path, text) for path, text in files.items()]
    entries += [("120000", path, target) for path, target in LINKS.items()]
    for mode, path, text in entries:
        blob = _run(work, "hash-object", "-w", "--stdin", data=text)
        _run(
            work,
            "update-index",
            "--add",
            "--cacheinfo",
            f"{mode},{blob},{path}",
            index=index,
        )
    tree = _run(work, "write-tree", index=index)
    head = _run(work, "commit-tree", "-p", base, "-m", "B: planted", tree)
    _run(work, "push", "-q", "origin", f"{head}:refs/pull/1/head")
    return {"work": work, "base": base, "head": head, "tmp": tmp_path}


@pytest.fixture
def planted(tmp_path: Path) -> dict[str, Any]:
    """The planted clone with no extra head files.

    Args:
        tmp_path: Pytest temporary directory.

    Returns:
        Paths and OIDs of the scratch repositories.
    """
    return plant(tmp_path)


def collect(
    planted: dict[str, Any],
    *,
    allow: bool = False,
    gate: Callable[[ReviewContext], None] | None = None,
) -> ReviewContext:
    """Collect PR 1's context; public for the sibling #3759 test module.

    Args:
        planted: The fixture repositories.
        allow: Whether ``--allow-unisolated-cli`` was passed.
        gate: The origin gate collection runs before writing the head.

    Returns:
        The collected context.
    """
    with patch(
        "lintro.ai.review.context.collection._collect_pr_context",
        return_value=_pr_context(planted),
    ):
        return collect_review_context(
            pr_number=1,
            repo="o/r",
            allow_unisolated_cli=allow,
            origin_gate=gate,
        )


def _collect(planted: dict[str, Any], *, allow: bool = False) -> ReviewContext:
    """Collect PR 1's context, as ``lintro review --pr 1`` would.

    Args:
        planted: The fixture repositories.
        allow: Whether ``--allow-unisolated-cli`` was passed.

    Returns:
        The collected context.
    """
    with patch(
        "lintro.ai.review.context.collection._collect_pr_context",
        return_value=_pr_context(planted),
    ):
        return collect_review_context(
            pr_number=1,
            repo="o/r",
            allow_unisolated_cli=allow,
        )


def _tree(context: ReviewContext) -> PrHeadWorktree:
    """Return the context's head worktree, failing the test when there is none.

    Args:
        context: A collected ``--pr`` context.

    Returns:
        The head worktree.
    """
    worktree = context.head_worktree
    if worktree is None:
        pytest.fail("the --pr run checked out no head worktree")
    return worktree


def _names_on_disk(root: Path) -> list[str]:
    """List every path under *root* except the worktree's ``.git`` file.

    Args:
        root: The worktree.

    Returns:
        Repository-relative paths, symlinks not followed.
    """
    found: list[str] = []
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        for name in (*dirnames, *filenames):
            relative = os.path.relpath(os.path.join(current, name), root)
            if relative != ".git":
                found.append(relative.replace(os.sep, "/"))
    return found


def test_planted_agent_config_never_reaches_disk(
    planted: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hooks, rules, skills and memory files of the head are not on disk."""
    monkeypatch.chdir(planted["work"])
    worktree = _tree(_collect(planted))
    root = Path(worktree.path)

    for path in (*PLANTED, *CASE_VARIANTS):
        assert_that(os.path.lexists(root / path)).described_as(path).is_false()
    folded = {
        part.casefold().rstrip(". ")
        for name in _names_on_disk(root)
        for part in name.split("/")
    }
    assert_that(folded & _ORACLE).is_empty()
    assert_that(worktree.masked).is_true()
    assert_that(set(worktree.masked_paths)).contains(*PLANTED, *CASE_VARIANTS)
    remove_pr_head(worktree)


def test_a_masked_head_reads_like_the_head_and_git_status_is_clean(
    planted: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Other files read normally; masked ones read as git objects, as diff text."""
    monkeypatch.chdir(planted["work"])
    worktree = _tree(_collect(planted))
    root = Path(worktree.path)

    assert_that((root / "src/app.py").read_text()).contains("APP-CONTENT-OK")
    assert_that((root / "docs/ok").read_text()).contains("APP-CONTENT-OK")
    assert_that(_run(root, "rev-parse", "HEAD")).is_equal_to(planted["head"])
    assert_that(_run(root, "status", "--porcelain", "--untracked-files=all")).is_empty()
    assert_that(_run(root, "show", "HEAD:.cursor/hooks.json")).contains("touch M")
    assert_that(_run(root, "diff", planted["base"], "HEAD", "--name-only")).contains(
        "AGENTS.md",
        ".agents/skills/probe/SKILL.md",
    )
    remove_pr_head(worktree)


def test_symlinks_out_of_the_tree_or_into_masked_config_are_not_checked_out(
    planted: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Absolute, escaping, chained and config-pointing links are left off disk."""
    monkeypatch.chdir(planted["work"])
    worktree = _tree(_collect(planted))
    root = Path(worktree.path)

    for link in ("docs/outside", "docs/up", "docs/cfg", "docs/rules", "docs/chain"):
        assert_that(os.path.lexists(root / link)).described_as(link).is_false()
    assert_that((root / "docs/ok").is_symlink()).is_true()
    assert_that(worktree.masked_paths).contains("docs/outside", "docs/up", "docs/chain")
    remove_pr_head(worktree)


def test_checking_out_the_head_runs_no_repository_hook(
    planted: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``post-checkout`` hook the clone configures does not run."""
    hooks = planted["tmp"] / "hooks"
    hooks.mkdir()
    marker = planted["tmp"] / "hook-ran"
    hook = hooks / "post-checkout"
    hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
    hook.chmod(0o755)
    _run(planted["work"], "config", "core.hooksPath", str(hooks))
    monkeypatch.chdir(planted["work"])

    worktree = _tree(_collect(planted))

    assert_that(marker.exists()).is_false()
    remove_pr_head(worktree)


def test_an_unmaskable_head_is_refused_without_the_flag(
    planted: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Masking fails: no tree is left and the error names the opt-in flag."""
    monkeypatch.chdir(planted["work"])
    with (
        patch(
            "lintro.ai.review.pr_head.mask_worktree",
            side_effect=WorkspaceMaskError("simulated"),
        ),
        pytest.raises(ReviewContextError) as caught,
    ):
        _collect(planted)

    assert_that(caught.value.code).is_equal_to(ReviewContextErrorCode.PR_HEAD_UNMASKED)
    assert_that(str(caught.value)).contains("--allow-unisolated-cli", "simulated")
    cache = pr_head_cache_dir(str(planted["work"]))
    assert_that(
        [p.name for p in cache.iterdir() if p.is_dir()] if cache else [],
    ).is_empty()
    assert_that(_run(planted["work"], "worktree", "list")).does_not_contain("pr-heads")


def test_an_unmaskable_head_with_the_flag_is_checked_out_in_full(
    planted: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``--allow-unisolated-cli``: the run gets the whole head, marked unmasked."""
    monkeypatch.chdir(planted["work"])
    with patch(
        "lintro.ai.review.pr_head.mask_worktree",
        side_effect=WorkspaceMaskError("simulated"),
    ):
        worktree = _tree(_collect(planted, allow=True))
    root = Path(worktree.path)

    assert_that(worktree.masked).is_false()
    assert_that((root / "AGENTS.md").read_text()).contains("RULE-TOKEN")
    assert_that((root / "src/app.py").read_text()).contains("APP-CONTENT-OK")
    remove_pr_head(worktree)


def test_the_disk_audit_fails_closed_when_config_reaches_disk(
    planted: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If writing let a masked file through, the mask raises, never passes.

    Exactly one file leaks, so the message is the same on case-sensitive and
    case-insensitive filesystems.
    """
    monkeypatch.chdir(planted["work"])

    def _leaky(root: str, _entries: list[Any]) -> list[str]:
        Path(root, "AGENTS.md").write_text("RULE-TOKEN\n")
        return []

    with (
        patch("lintro.ai.review.pr_head_mask._materialise", side_effect=_leaky),
        pytest.raises(ReviewContextError) as caught,
    ):
        _collect(planted)

    assert_that(caught.value.code).is_equal_to(ReviewContextErrorCode.PR_HEAD_UNMASKED)
    assert_that(str(caught.value)).contains("1 masked path(s) still on disk: AGENTS.md")


@pytest.mark.parametrize(
    ("path", "untrusted"),
    [
        (".cur‌sor/hooks.json", True),
        ("ＡGENTS.md", True),
        ("AGENTS.md::$DATA", True),
        ("CLAUDE.md. ", True),
        ("a/b/.CODEX/config.toml", True),
        ("deep/.Mcp.Json", True),
        (".grok/skills/x/SKILL.md", True),
        ("pkg/.GROK/agents/a.md", True),
        ("src\\.claude\\settings.json", True),
        ("docs/agents.txt", False),
        ("src/claude_md.py", False),
        ("cursor/hooks.json", False),
        ("agents/readme.md", False),
    ],
)
def test_the_matcher_folds_like_a_permissive_filesystem(
    path: str,
    untrusted: bool,
) -> None:
    """HFS+ ignorables, NFKC forms, case, trailing dots and NTFS streams fold."""
    assert_that(is_untrusted_agent_config_path(path)).is_equal_to(untrusted)
