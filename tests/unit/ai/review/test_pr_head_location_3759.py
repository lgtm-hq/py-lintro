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

from lintro.ai.review import pr_head_cache
from lintro.ai.review.agent_config_paths import fold_path_component
from lintro.ai.review.context import collection
from lintro.ai.review.enums.review_checkout import ReviewCheckout
from lintro.ai.review.enums.review_context_error_code import ReviewContextErrorCode
from lintro.ai.review.exceptions import ReviewContextError
from lintro.ai.review.pr_head import remove_pr_head
from lintro.ai.review.pr_head_cache import pr_head_cache_dir, private_scratch_dir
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


def _plant_parent(work: Path) -> set[Path]:
    """Put agent configuration in the clone's own working tree.

    Args:
        work: The clone, standing in for one checked out on the PR branch.

    Returns:
        The top-level entries an ancestor walk could find.
    """
    for rel in PARENT_PLANTS:
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text("PARENT-TOKEN\n")
    return {(work / rel.split("/")[0]).resolve() for rel in PARENT_PLANTS}


@pytest.mark.parametrize("no_tree", [False, True], ids=["head", "no-tree"])
def test_an_in_clone_cache_base_is_never_where_the_agent_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    no_tree: bool,
) -> None:
    """``LINTRO_PR_HEAD_CACHE_DIR`` inside the clone: lintro uses the platform cache.

    The no-tree case is the empty workspace a Cursor run gets when the head
    cannot be checked out; it must not sit under the planted parent either.
    """
    planted = plant(tmp_path)
    work: Path = planted["work"]
    parent = _plant_parent(work)
    monkeypatch.setenv("LINTRO_PR_HEAD_CACHE_DIR", str(work / ".cache"))
    platform = tmp_path / "home" / ".cache"
    monkeypatch.setattr(pr_head_cache, "_platform_cache_base", lambda: platform)
    monkeypatch.chdir(work)
    if no_tree:
        monkeypatch.setattr(collection, "checkout_pr_head", lambda **_kwargs: None)

    context = collect(planted)
    worktree = _tree(context)
    root = Path(worktree.path).resolve()

    expected = ReviewCheckout.NONE if no_tree else ReviewCheckout.HEAD
    assert_that(context.checkout).is_equal_to(expected)
    assert_that(work.resolve() in root.parents).is_false()
    assert_that(_reachable_config(root) & parent).is_empty()
    assert_that((work / ".cache" / "lintro").exists()).is_false()
    remove_pr_head(worktree)


def test_with_every_cache_base_in_the_clone_a_no_tree_run_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No safe place for the workspace: refuse, never fall back to the clone or /tmp."""
    planted = plant(tmp_path)
    work: Path = planted["work"]
    _plant_parent(work)
    monkeypatch.setenv("LINTRO_PR_HEAD_CACHE_DIR", str(work / ".cache"))
    in_clone = work / "home" / ".cache"
    monkeypatch.setattr(pr_head_cache, "_platform_cache_base", lambda: in_clone)
    monkeypatch.chdir(work)
    monkeypatch.setattr(collection, "checkout_pr_head", lambda **_kwargs: None)

    with pytest.raises(ReviewContextError) as caught:
        collect(planted)

    assert_that(caught.value.code).is_equal_to(
        ReviewContextErrorCode.PR_WORKSPACE_UNSAFE,
    )
    assert_that(str(caught.value)).contains(
        "LINTRO_PR_HEAD_CACHE_DIR",
        "outside the clone",
    )
    assert_that((work / ".cache" / "lintro").exists()).is_false()
    assert_that((work / "home").exists()).is_false()


def _single_base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make the override and the platform cache the same one base.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The base, created with the default mode.
    """
    base = tmp_path / "home" / ".cache"
    base.mkdir(parents=True)
    base.chmod(0o755)
    monkeypatch.setattr(pr_head_cache, "_platform_cache_base", lambda: base)
    monkeypatch.setenv("LINTRO_PR_HEAD_CACHE_DIR", str(base))
    return base


_POSIX_ONLY = pytest.mark.skipif(
    not hasattr(os, "getuid") or os.geteuid() == 0,
    reason="POSIX owner and mode checks, not as root",
)


def _planted_open_cache(base: Path) -> set[Path]:
    """Leave a world-writable ``<base>/lintro`` holding planted agent config.

    Args:
        base: The cache base.

    Returns:
        The planted entries an ancestor walk could find.
    """
    lintro = base / "lintro"
    (lintro / ".cursor" / "rules").mkdir(parents=True)
    (lintro / "AGENTS.md").write_text("PLANTED-TOKEN\n")
    (lintro / ".cursor" / "rules" / "p.mdc").write_text("PLANTED-TOKEN\n")
    lintro.chmod(0o777)
    return {(lintro / "AGENTS.md").resolve(), (lintro / ".cursor").resolve()}


@_POSIX_ONLY
def test_a_planted_writable_cache_dir_is_avoided_on_every_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two successive runs use the next base; the planted files stay unreachable."""
    planted_base = tmp_path / "planted"
    planted_base.mkdir()
    planted = _planted_open_cache(planted_base)
    safe = tmp_path / "safe"
    monkeypatch.setenv("LINTRO_PR_HEAD_CACHE_DIR", str(planted_base))
    monkeypatch.setattr(pr_head_cache, "_platform_cache_base", lambda: safe)

    runs = [private_scratch_dir(None), private_scratch_dir(None)]

    for scratch in runs:
        if scratch is None:
            pytest.fail("no workspace although a safe base exists")
        assert_that(scratch.is_relative_to(safe.resolve())).is_true()
        assert_that(_reachable_config(scratch) & planted).is_empty()
    lintro = planted_base / "lintro"
    assert_that(oct(lintro.stat().st_mode & 0o777)).is_equal_to(oct(0o777))
    assert_that(sorted(os.listdir(lintro))).is_equal_to([".cursor", "AGENTS.md"])


@_POSIX_ONLY
def test_a_planted_writable_cache_dir_is_refused_when_it_is_the_only_base(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With nowhere else to go, both runs refuse; the directory is left as found."""
    base = _single_base(tmp_path, monkeypatch)
    _planted_open_cache(base)

    runs = [private_scratch_dir(None), private_scratch_dir(None)]

    assert_that(runs).is_equal_to([None, None])
    lintro = base / "lintro"
    assert_that(oct(lintro.stat().st_mode & 0o777)).is_equal_to(oct(0o777))
    assert_that(sorted(os.listdir(lintro))).is_equal_to([".cursor", "AGENTS.md"])


def _snapshot(root: Path) -> tuple[str, list[str]]:
    """Record a directory's mode and every path under it.

    Args:
        root: The directory.

    Returns:
        Its mode and its sorted relative paths.
    """
    paths = sorted(
        os.path.relpath(os.path.join(current, name), root)
        for current, dirs, files in os.walk(root)
        for name in (*dirs, *files)
    )
    return oct(root.stat().st_mode & 0o777), paths


@_POSIX_ONLY
def test_a_clone_at_the_cache_path_is_left_untouched(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The clone *is* ``<base>/lintro``: nothing is created or chmod-ed in it."""
    base = _single_base(tmp_path, monkeypatch)
    clone = base / "lintro"
    clone.mkdir()
    clone.chmod(0o755)
    _run(clone, "init", "-q")
    (clone / "AGENTS.md").write_text("PARENT-TOKEN\n")
    before = _snapshot(clone)

    scratch = private_scratch_dir(str(clone))
    cache = pr_head_cache_dir(str(clone))

    assert_that([scratch, cache]).is_equal_to([None, None])
    assert_that(_snapshot(clone)).is_equal_to(before)


@_POSIX_ONLY
def test_a_symlinked_cache_dir_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A symlink where lintro's directory belongs is never followed."""
    base = _single_base(tmp_path, monkeypatch)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    (base / "lintro").symlink_to(elsewhere, target_is_directory=True)

    assert_that(private_scratch_dir(None)).is_none()
    assert_that(list(elsewhere.iterdir())).is_empty()


@_POSIX_ONLY
def test_a_cache_base_others_can_write_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Others could swap lintro's directory under it: nothing is created there."""
    base = _single_base(tmp_path, monkeypatch)
    base.chmod(0o777)

    assert_that(private_scratch_dir(None)).is_none()
    assert_that((base / "lintro").exists()).is_false()
    assert_that(oct(base.stat().st_mode & 0o777)).is_equal_to(oct(0o777))


@_POSIX_ONLY
@pytest.mark.parametrize("sticky", [False, True], ids=["0777", "1777"])
def test_a_cache_under_a_shared_writable_ancestor_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sticky: bool,
) -> None:
    """Like ``/tmp``: others can plant ``AGENTS.md`` beside the cache."""
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o1777 if sticky else 0o777)
    base = shared / "mine" / "cache"
    monkeypatch.setenv("LINTRO_PR_HEAD_CACHE_DIR", str(base))
    monkeypatch.setattr(pr_head_cache, "_platform_cache_base", lambda: base)

    assert_that(private_scratch_dir(None)).is_none()
    assert_that((shared / "mine").exists()).is_false()


@_POSIX_ONLY
def test_a_cache_inside_another_checkout_is_avoided(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unrelated clone is still a checkout whose config the CLI would find."""
    other = tmp_path / "other-checkout"
    other.mkdir()
    _run(other, "init", "-q")
    (other / "AGENTS.md").write_text("OTHER-TOKEN\n")
    safe = tmp_path / "safe"
    monkeypatch.setenv("LINTRO_PR_HEAD_CACHE_DIR", str(other / "cache"))
    monkeypatch.setattr(pr_head_cache, "_platform_cache_base", lambda: safe)

    scratch = private_scratch_dir(None)

    if scratch is None:
        pytest.fail("no workspace although a safe base exists")
    assert_that(scratch.is_relative_to(safe.resolve())).is_true()
    assert_that(_reachable_config(scratch)).is_empty()
    assert_that((other / "cache").exists()).is_false()
