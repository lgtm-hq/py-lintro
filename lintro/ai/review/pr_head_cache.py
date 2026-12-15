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
``$XDG_CACHE_HOME`` / ``~/.cache``; an override inside the clone is
skipped in favour of the platform's. Its ancestors are the user's home and
the filesystem root, never a shared temporary directory. The three
components lintro adds are created private (``0700``), may not be symlinks,
must be owned by the user, and the result may not lie inside any working
tree of the repository; otherwise no cache is used and the run has no tree.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import stat
import sys
from pathlib import Path

from loguru import logger

from lintro.ai.review.context.git_ops import _run_git
from lintro.ai.review.exceptions import ReviewContextError

__all__ = ["CACHE_DIR_ENV", "pr_head_cache_dir", "private_dir", "private_scratch_dir"]

#: Environment variable overriding the user cache directory.
CACHE_DIR_ENV = "LINTRO_PR_HEAD_CACHE_DIR"

_KEY_LEN = 16
#: Owner and mode checks apply where the OS has numeric user ids.
_POSIX = hasattr(os, "getuid")
#: Where :func:`_unsafe_ancestor` stops walking up; ``None`` is the
#: filesystem root. Only the test suite moves it, since its temporary root
#: sits under a shared ``/tmp`` on Linux.
_ANCESTOR_ROOT: Path | None = None


def _platform_cache_base() -> Path:
    """Return the platform's per-user cache directory, ignoring any override.

    Returns:
        The base directory; it may not exist yet.
    """
    platform = str(sys.platform)  # a plain string: every branch type-checks
    if platform == "darwin":
        return Path.home() / "Library" / "Caches"
    if platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "").strip()
        return Path(local) if local else Path.home() / "AppData" / "Local"
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    return Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".cache"


def _cache_bases() -> list[Path]:
    """Return the bases to try, in order: the override, then the platform's.

    The shared temporary directory is never one of them: an agent CLI that
    reads its ancestors' rules would find whatever another local user put
    there.

    Returns:
        The candidate bases, without duplicates.
    """
    bases = [_platform_cache_base()]
    override = os.environ.get(CACHE_DIR_ENV, "").strip()
    if override:
        bases.insert(0, Path(override).expanduser())
    unique: list[Path] = []
    for base in bases:
        if base not in unique:
            unique.append(base)
    return unique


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


def _unsafe_ancestor(path: Path) -> Path | None:
    """Find an ancestor that would let others' files reach the agent CLI.

    The Cursor CLI reads rules and instruction files from its working
    directory and every ancestor, so every existing directory from *path*
    up to the root must be safe: not inside a git checkout (a ``.git``
    entry, of this repository or any other), and on POSIX owned by root or
    the user and not writable by group or others (``/tmp`` fails this).

    Args:
        path: The candidate directory; it need not exist yet.

    Returns:
        The first unsafe directory, or ``None`` when the chain is safe.
    """
    resolved = Path(os.path.realpath(path))
    for directory in (resolved, *resolved.parents):
        if directory.is_dir():
            if os.path.lexists(directory / ".git"):
                return directory
            if _POSIX:
                info = os.stat(directory)
                if info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022:
                    return directory
        if _ANCESTOR_ROOT is not None and directory == _ANCESTOR_ROOT:
            break
    return None


def _safe_base(base: Path) -> bool:
    """Tell whether *base* may hold lintro's private directories.

    The base is the user's (or the override's) directory, so lintro does not
    change its mode; on POSIX it must belong to the user and must not be
    writable by group or others, who could otherwise swap lintro's own
    directory under it for a symlink.

    Args:
        base: The cache base, created when missing.

    Returns:
        True when it is safe; False (logged) otherwise.
    """
    base.mkdir(parents=True, exist_ok=True)
    if not _POSIX:
        return True
    info = os.stat(base)
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        logger.warning(
            "{} is not yours or is writable by others; not using it for a "
            "review workspace.",
            base,
        )
        return False
    return True


def _own_dir(path: Path) -> bool:
    """Create or check one lintro-owned directory: a real directory of the user's.

    Checked with ``lstat``, so a symlink at the path is refused rather than
    followed. A directory this call creates is private (``0700``). An
    existing one is never changed: if someone else owns it, or group or
    others could write to it, anything could already be planted in it (an
    ``AGENTS.md`` that an agent CLI's ancestor lookup would read), so it is
    refused rather than tightened.

    Args:
        path: The directory.

    Returns:
        True when *path* is a directory of the user's that only the user
        can write.
    """
    with contextlib.suppress(FileExistsError):
        path.mkdir(mode=0o700)
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        logger.warning("{} is not a plain directory; refusing it.", path)
        return False
    if not _POSIX:
        return True
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o022:
        logger.warning(
            "{} is not yours or others can write to it, so it may hold planted "
            "files; refusing it for a review workspace. Remove it to let lintro "
            "recreate it privately.",
            path,
        )
        return False
    return True


def _make_private(base: Path, parts: tuple[str, ...]) -> Path | None:
    """Create ``base/<parts>`` with every lintro-owned component private.

    Args:
        base: The cache base.
        parts: The components lintro owns below it.

    Returns:
        The resolved directory, or ``None`` when the base is unsafe or a
        component is a symlink, not a directory, or not the user's.
    """
    if not _safe_base(base):
        return None
    current = base
    for part in parts:
        current = current / part
        if not _own_dir(current):
            return None
    return Path(os.path.realpath(current))


def private_dir(parts: tuple[str, ...], *, repo_root: str | None) -> Path | None:
    """Return a private directory outside every working tree of *repo_root*.

    The one helper behind both the head worktree cache and the no-tree
    workspace, so the two cannot drift apart (#3759). Each base from
    :func:`_cache_bases` is tried in turn; a base, or the directory under
    it, that lies inside a working tree of the repository is skipped before
    anything is created or changed there, and checked again once created.
    So is a base with an unsafe ancestor (:func:`_unsafe_ancestor`).

    Args:
        parts: The components lintro owns below the base.
        repo_root: The repository whose working trees must not contain the
            directory; ``None`` outside a repository.

    Returns:
        The directory, or ``None`` when no base gives a safe one.
    """
    for base in _cache_bases():
        try:
            # Checked before anything is created or changed: the base, and
            # the directory lintro would create under it, resolved as far as
            # they exist (the clone itself could sit at ``<base>/lintro``).
            candidates = (base, base.joinpath(*parts))
            if repo_root and any(
                _inside_a_working_tree(Path(os.path.realpath(path)), repo_root)
                for path in candidates
            ):
                logger.warning(
                    "The review cache under {} would be inside a working tree "
                    "of the repository; not using it.",
                    base,
                )
                continue
            unsafe = _unsafe_ancestor(base)
            if unsafe is not None:
                logger.warning(
                    "The review cache under {} has an unsafe ancestor {} (shared, "
                    "writable by others, or a git checkout); not using it.",
                    base,
                    unsafe,
                )
                continue
            current = _make_private(base, parts)
            if current is None or _unsafe_ancestor(current) is not None:
                continue
            if repo_root and _inside_a_working_tree(current, repo_root):
                logger.warning(
                    "The review cache {} is inside a working tree of the "
                    "repository; not using it.",
                    current,
                )
                continue
        except (ReviewContextError, OSError) as exc:
            logger.warning("Cannot use the review cache under {} ({}).", base, exc)
            continue
        return current
    return None


def pr_head_cache_dir(repo_root: str) -> Path | None:
    """Resolve, and create, the worktree cache directory for *repo_root*.

    Args:
        repo_root: The repository the cache belongs to.

    Returns:
        ``<base>/lintro/pr-heads/<repo key>``; ``None`` when the git
        directory cannot be resolved or no base gives a safe directory (the
        run then has no tree).
    """
    try:
        common = _git_lines(
            repo_root,
            "rev-parse",
            "--path-format=absolute",
            "--git-common-dir",
        )
    except ReviewContextError as exc:
        logger.warning("Cannot use the PR head cache ({}); no tree for the run.", exc)
        return None
    if not common:
        return None
    digest = hashlib.sha256(os.path.realpath(common[0]).encode()).hexdigest()
    return private_dir(("lintro", "pr-heads", digest[:_KEY_LEN]), repo_root=repo_root)


def private_scratch_dir(repo_root: str | None) -> Path | None:
    """Return ``<base>/lintro/no-tree`` for empty workspaces, outside the clone.

    Args:
        repo_root: The repository the review runs in, if any.

    Returns:
        The directory, or ``None`` when no base gives a safe one; the caller
        then refuses the run rather than use a shared temporary directory.
    """
    return private_dir(("lintro", "no-tree"), repo_root=repo_root)
