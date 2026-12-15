"""Where and how the masked PR head is written (#3759, Round 2).

The Cursor CLI looks for rules and instruction files in its working
directory and every ancestor, so the head worktree must not live under a
clone that is itself checked out on the pull request. Writing the head must
not run any git helper the user's config names (filters, an fsmonitor), and
the final audit must fail on a directory it cannot read. Every test checks
the filesystem or a raised error.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

from lintro.ai.review.agent_config_paths import fold_path_component
from lintro.ai.review.pr_head import remove_pr_head
from lintro.ai.review.pr_head_cache import pr_head_cache_dir
from lintro.ai.review.pr_head_mask import WorkspaceMaskError, audit_disk
from tests.unit.ai.review.test_pr_head_mask_3759 import (
    _ORACLE,
    _run,
    _tree,
    collect,
    plant,
)

#: Agent configuration a clone checked out on the PR branch would hold.
PARENT_PLANTS = (
    "AGENTS.md",
    "CLAUDE.md",
    ".cursorrules",
    ".cursor/rules/parent.mdc",
    ".grok/skills/parent/SKILL.md",
)


def _reachable_config(start: Path) -> set[Path]:
    """List the agent configuration an ancestor walk from *start* would find.

    Mirrors a rules loader that checks every directory up to the root.

    Args:
        start: The agent's working directory.

    Returns:
        Every entry of *start* or an ancestor whose name folds to config.
    """
    found: set[Path] = set()
    for directory in (start, *start.parents):
        try:
            names = os.listdir(directory)
        except OSError:
            continue
        found.update(
            (directory / name).resolve()
            for name in names
            if fold_path_component(name) in _ORACLE
        )
    return found


def _script(path: Path, marker: Path, body: str = "cat") -> str:
    """Write an executable helper that leaves *marker* when it runs.

    Args:
        path: Where to write the script.
        marker: The file the script touches.
        body: The command it ends with.

    Returns:
        The script's path, for git config.
    """
    path.write_text(f"#!/bin/sh\ntouch '{marker}'\n{body}\n")
    path.chmod(0o755)
    return str(path)


def test_the_head_is_outside_a_parent_clone_that_holds_planted_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A clone on the PR branch plants config too; no ancestor walk reaches it."""
    planted = plant(tmp_path)
    work: Path = planted["work"]
    for rel in PARENT_PLANTS:
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text("PARENT-TOKEN\n")
    monkeypatch.chdir(work)

    worktree = _tree(collect(planted))
    root = Path(worktree.path).resolve()

    assert_that(work.resolve() in root.parents).is_false()
    reached = _reachable_config(root)
    planted_parent = {(work / rel.split("/")[0]).resolve() for rel in PARENT_PLANTS}
    assert_that(reached & planted_parent).is_empty()
    # The child is masked as well: nothing in the head itself is reachable.
    assert_that({path for path in reached if root in path.parents}).is_empty()
    remove_pr_head(worktree)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX helper scripts")
def test_writing_the_head_runs_no_configured_git_helper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Smudge, clean and process filters and an fsmonitor never run."""
    planted = plant(tmp_path, {".gitattributes": "* filter=probe\n"})
    work: Path = planted["work"]
    markers = tmp_path / "markers"
    markers.mkdir()
    helpers = tmp_path / "helpers"
    helpers.mkdir()
    for key, name in (
        ("filter.probe.smudge", "smudge"),
        ("filter.probe.clean", "clean"),
        ("core.fsmonitor", "fsmonitor"),
    ):
        _run(work, "config", key, _script(helpers / name, markers / name))
    process = _script(helpers / "process", markers / "process", body="exit 1")
    _run(work, "config", "filter.probe.process", process)
    monkeypatch.chdir(work)

    worktree = _tree(collect(planted))

    assert_that(sorted(os.listdir(markers))).is_empty()
    root = Path(worktree.path)
    assert_that((root / "src/app.py").read_text()).contains("APP-CONTENT-OK")
    assert_that((root / ".gitattributes").read_text()).contains("filter=probe")
    remove_pr_head(worktree)


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permissions, not as root",
)
def test_the_audit_fails_on_a_directory_it_cannot_read(tmp_path: Path) -> None:
    """An unreadable directory could hide config: the audit refuses it."""
    root = tmp_path / "head"
    hidden = root / "pkg" / "sealed"
    hidden.mkdir(parents=True)
    (hidden / "AGENTS.md").write_text("RULE-TOKEN\n")
    hidden.chmod(0)
    try:
        with pytest.raises(WorkspaceMaskError, match="cannot audit"):
            audit_disk(str(root.resolve()))
    finally:
        hidden.chmod(0o755)


def test_the_audit_reports_config_and_escaping_links(tmp_path: Path) -> None:
    """The last step names every masked name or escaping link it finds."""
    root = tmp_path / "head"
    (root / "pkg" / ".Grok").mkdir(parents=True)
    (root / "ok.txt").write_text("fine\n")
    (root / "out").symlink_to("/etc/hosts")
    (root / "fine").symlink_to("ok.txt")

    offenders = audit_disk(str(root.resolve()))

    assert_that(sorted(offenders)).is_equal_to(["out", "pkg/.Grok"])


def test_the_untrusted_head_is_not_written_before_a_cursor_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The origin gate sees an empty worktree; a refusal leaves no tree."""
    planted: dict[str, Any] = plant(tmp_path)
    monkeypatch.chdir(planted["work"])
    cache = pr_head_cache_dir(str(planted["work"]))
    if cache is None:
        pytest.fail("no cache directory")
    seen: list[list[str]] = []

    def _gate(_context: Any) -> None:
        trees = [tree for tree in cache.iterdir() if tree.is_dir()]
        seen.extend(sorted(n for n in os.listdir(t) if n != ".git") for t in trees)
        raise RuntimeError("refused by the gate")

    with pytest.raises(RuntimeError, match="refused by the gate"):
        collect(planted, gate=_gate)

    assert_that(seen).is_equal_to([[]])
    assert_that([tree for tree in cache.iterdir() if tree.is_dir()]).is_empty()
