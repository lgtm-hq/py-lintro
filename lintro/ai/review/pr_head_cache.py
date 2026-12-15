"""Where PR head worktrees live: outside every working tree (#2733, #3759).

The head worktree is the agent CLI's working directory, and the Cursor CLI
looks for rules and instruction files in that directory *and every ancestor*
up to the filesystem root. A worktree nested in the clone (``.git/...``) has
the clone's own working tree as an ancestor, and a clone checked out on the
pull request's branch would hand the agent the very files the mask keeps out
of the head. So the worktrees live in the user's private cache directory,
one subdirectory per repository:

``<user cache>/lintro/pr-heads/<sha256(git common dir)[:16]>/``

``<user cache>`` is ``$LINTRO_PR_HEAD_CACHE_DIR`` when set, else
``~/Library/Caches`` (macOS), ``%LOCALAPPDATA%`` (Windows), or
``$XDG_CACHE_HOME`` / ``~/.cache``. Its ancestors are the user's home and
the filesystem root, never a shared temporary directory. The three
components lintro adds are created private (``0700``), may not be symlinks,
must be owned by the user, and the result may not lie inside any working
tree of the repository; otherwise no cache is used and the run has no tree.
"""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

from loguru import logger

from lintro.ai.review.context.git_ops import _run_git
from lintro.ai.review.exceptions import ReviewContextError

__all__ = ["CACHE_DIR_ENV", "pr_head_cache_dir", "private_scratch_dir"]

#: Environment variable overriding the user cache directory.
CACHE_DIR_ENV = "LINTRO_PR_HEAD_CACHE_DIR"

_KEY_LEN = 16


def _user_cache_base() -> Path:
    """Return the user's cache directory for this platform.

    Returns:
        The base directory; it may not exist yet.
    """
    override = os.environ.get(CACHE_DIR_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    platform = str(sys.platform)  # a plain string: every branch type-checks
    if platform == "darwin":
        return Path.home() / "Library" / "Caches"
    if platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "").strip()
        return Path(local) if local else Path.home() / "AppData" / "Local"
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    return Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".cache"


def _git_lines(repo_root: str, *args: str) -> list[str]:
    """Run a read-only git command and return its output lines.

    Args:
        repo_root: The repository.
        *args: Git arguments.

    Returns:
        The lines, or an empty list when git fails.
    """
    result = _run_git(args=["-C", repo_root, *args], check=False)
    return result.stdout.splitlines() if result.returncode == 0 else []


def _inside_a_working_tree(path: Path, repo_root: str) -> bool:
    """Tell whether *path* lies in any working tree of the repository.

    Args:
        path: The resolved cache directory.
        repo_root: The repository.

    Returns:
        True when *path* is at or under a working tree's root, or when the
        working trees cannot be listed.
    """
    lines = _git_lines(repo_root, "worktree", "list", "--porcelain")
    trees = [
        line.removeprefix("worktree ") for line in lines if line.startswith("worktree ")
    ]
    if not trees:
        return True
    roots = {Path(os.path.realpath(tree)) for tree in (*trees, repo_root)}
    return any(path == root or root in path.parents for root in roots)


def pr_head_cache_dir(repo_root: str) -> Path | None:
    """Resolve, and create, the worktree cache directory for *repo_root*.

    Args:
        repo_root: The repository the cache belongs to.

    Returns:
        The private per-repository cache directory; ``None`` when the git
        directory cannot be resolved, a lintro-owned component is a symlink
        or not the user's, or the directory would lie in a working tree.
    """
    try:
        common = _git_lines(
            repo_root,
            "rev-parse",
            "--path-format=absolute",
            "--git-common-dir",
        )
        if not common:
            return None
        digest = hashlib.sha256(os.path.realpath(common[0]).encode()).hexdigest()
        base = _user_cache_base()
        base.mkdir(parents=True, exist_ok=True)
        current = base
        for part in ("lintro", "pr-heads", digest[:_KEY_LEN]):
            current = current / part
            if current.is_symlink():
                logger.warning(
                    "{} is a symlink; refusing to use it for PR head worktrees.",
                    current,
                )
                return None
            current.mkdir(mode=0o700, exist_ok=True)
            if hasattr(os, "getuid") and current.stat().st_uid != os.getuid():
                logger.warning(
                    "{} is not yours; refusing it for PR head worktrees.",
                    current,
                )
                return None
        resolved = Path(os.path.realpath(current))
        if _inside_a_working_tree(resolved, repo_root):
            logger.warning(
                "The PR head cache {} is inside a working tree of the repository; "
                "the review runs without a tree.",
                resolved,
            )
            return None
    except (ReviewContextError, OSError) as exc:
        # An unwritable cache is no reason to fail the review: the run
        # degrades to no tree like any other checkout failure.
        logger.warning("Cannot use the PR head cache ({}); no tree for the run.", exc)
        return None
    return resolved


def private_scratch_dir() -> Path | None:
    """Return ``<user cache>/lintro/no-tree``, created private, for empty workspaces.

    Returns:
        The directory, or ``None`` when it cannot be created safely; the
        caller then falls back to the system temporary directory.
    """
    try:
        current = _user_cache_base()
        current.mkdir(parents=True, exist_ok=True)
        for part in ("lintro", "no-tree"):
            current = current / part
            if current.is_symlink():
                return None
            current.mkdir(mode=0o700, exist_ok=True)
            if hasattr(os, "getuid") and current.stat().st_uid != os.getuid():
                return None
    except OSError:
        return None
    return current
