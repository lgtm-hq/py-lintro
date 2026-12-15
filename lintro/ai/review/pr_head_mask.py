"""Check out a PR head with its agent configuration left off disk (#3759).

The agent CLI's working directory on ``lintro review --pr`` is a worktree of
the pull request's head (#2733). Codex and Cursor have no switch that stops
them reading some project configuration from there (Codex repository skills,
Cursor hooks and rules), so the head is materialised without it instead:

1. ``git worktree add --no-checkout`` creates the tree with nothing on disk,
   and every git call here runs with ``core.hooksPath=/dev/null``.
2. ``git read-tree HEAD`` fills the index; each entry that
   :func:`~lintro.ai.review.agent_config_paths.is_untrusted_agent_config_path`
   matches gets the skip-worktree bit, and ``git checkout-index -a`` writes
   everything else. Skip-worktree entries are neither written nor reported
   as deleted, so ``git status`` stays clean and ``git show HEAD:<path>``
   still reads them as data.
3. Every checked-out symlink whose target is absolute, leaves the tree, or
   lands on a masked path is removed and skip-worktree'd the same way.
4. The tree on disk is walked once more. Any entry that still folds to a
   masked name, or a symlink that still escapes, fails the mask.

The diff the review prompt carries comes from GitHub or git objects, never
this tree, so a pull request that changes a masked file is still reviewed.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

from loguru import logger

from lintro.ai.review.agent_config_paths import is_untrusted_agent_config_path
from lintro.ai.review.context.git_ops import _run_git
from lintro.ai.review.exceptions import ReviewContextError

__all__ = [
    "NO_HOOKS",
    "WorkspaceMaskError",
    "mask_worktree",
    "unmask_worktree",
]

#: Prefix for every git call that touches the head's tree: no hook a
#: repository configures runs, whatever ``core.hooksPath`` says.
NO_HOOKS: tuple[str, ...] = ("-c", "core.hooksPath=/dev/null")

_SYMLINK_MODE = "120000"
_BATCH = 200


class WorkspaceMaskError(Exception):
    """The head could not be checked out with its agent config masked."""


def _git(worktree: str, *args: str) -> str:
    """Run one git command in *worktree* with hooks disabled.

    Args:
        worktree: The worktree directory.
        *args: The git subcommand and its arguments.

    Returns:
        The command's standard output.

    Raises:
        WorkspaceMaskError: When git fails or cannot be run.
    """
    try:
        result = _run_git(args=["-C", worktree, *NO_HOOKS, *args], check=False)
    except ReviewContextError as exc:
        raise WorkspaceMaskError(str(exc)) from exc
    if result.returncode != 0:
        detail = result.stderr.strip()[:200] or "unknown git error"
        raise WorkspaceMaskError(f"git {args[0]} failed: {detail}")
    return result.stdout


def _index_entries(worktree: str) -> list[tuple[str, str]]:
    """Return ``(mode, path)`` for every index entry of the worktree.

    Args:
        worktree: The worktree directory.

    Returns:
        One pair per stage-0 entry, in index order.
    """
    entries: list[tuple[str, str]] = []
    for record in _git(worktree, "ls-files", "-z", "-s").split("\0"):
        if not record:
            continue
        meta, _, path = record.partition("\t")
        mode = meta.split(" ", 1)[0]
        entries.append((mode, path))
    return entries


def _skip_worktree(worktree: str, paths: Iterable[str]) -> None:
    """Set the skip-worktree bit on *paths* so git neither writes nor reports them.

    Args:
        worktree: The worktree directory.
        paths: Repository-relative index paths.
    """
    pending = list(paths)
    for start in range(0, len(pending), _BATCH):
        _git(
            worktree,
            "update-index",
            "--skip-worktree",
            "--",
            *pending[start : start + _BATCH],
        )


def _escapes(root: str, link: str) -> bool:
    """Tell whether the symlink at *link* points outside or into masked config.

    Both the link's own target, read lexically, and the fully resolved path
    are checked: a chain of in-tree links can end outside the tree.

    Args:
        root: The worktree's resolved absolute path.
        link: Absolute path of a symlink inside *root*.

    Returns:
        True when the target is absolute, leaves *root*, or lands on a path
        :func:`is_untrusted_agent_config_path` matches.
    """
    try:
        target = os.readlink(link)
    except OSError:
        return True
    if os.path.isabs(target) or target.startswith("\\"):
        return True
    lexical = os.path.normpath(os.path.join(os.path.dirname(link), target))
    for candidate in (lexical, os.path.realpath(link)):
        relative = os.path.relpath(candidate, root)
        if relative == os.pardir or relative.startswith(os.pardir + os.sep):
            return True
        if relative != os.curdir and is_untrusted_agent_config_path(
            relative.replace(os.sep, "/"),
        ):
            return True
    return False


def _audit_disk(root: str) -> list[str]:
    """Walk the materialised tree for anything the mask should have kept out.

    Args:
        root: The worktree's resolved absolute path.

    Returns:
        Repository-relative paths that fold to a masked name, or symlinks
        that escape; empty when the tree is clean.
    """
    offenders: list[str] = []
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        if current == root and ".git" in filenames:
            filenames.remove(".git")
        for name in (*dirnames, *filenames):
            absolute = os.path.join(current, name)
            relative = os.path.relpath(absolute, root).replace(os.sep, "/")
            if is_untrusted_agent_config_path(relative) or (
                os.path.islink(absolute) and _escapes(root, absolute)
            ):
                offenders.append(relative)
    return offenders


def mask_worktree(worktree: str) -> tuple[str, ...]:
    """Materialise a ``--no-checkout`` worktree with its agent config masked.

    Args:
        worktree: A worktree created with ``git worktree add --no-checkout``.

    Returns:
        The index paths left off disk: masked agent config and the symlinks
        removed for pointing outside the tree or at masked config.

    Raises:
        WorkspaceMaskError: When a git step fails or the final audit finds a
            masked path or an escaping symlink on disk.
    """
    root = os.path.realpath(worktree)
    _git(root, "read-tree", "HEAD")
    entries = _index_entries(root)
    masked = [path for _, path in entries if is_untrusted_agent_config_path(path)]
    _skip_worktree(root, masked)
    _git(root, "checkout-index", "-a")
    masked_set = set(masked)
    bad_links = [
        path
        for mode, path in entries
        if mode == _SYMLINK_MODE
        and path not in masked_set
        and os.path.islink(os.path.join(root, path))
        and _escapes(root, os.path.join(root, path))
    ]
    for path in bad_links:
        Path(root, path).unlink(missing_ok=True)
    _skip_worktree(root, bad_links)
    offenders = _audit_disk(root)
    if offenders:
        raise WorkspaceMaskError(
            f"masked paths still on disk: {', '.join(sorted(offenders)[:5])}",
        )
    status = _git(root, "status", "--porcelain", "--untracked-files=all")
    if status.strip():
        # Not a security failure: a case collision on a case-insensitive
        # filesystem can dirty the tree. The audit above is the guarantee.
        logger.warning("PR head worktree is not clean after masking:\n{}", status)
    return tuple(sorted({*masked, *bad_links}))


def unmask_worktree(worktree: str) -> None:
    """Check out every file of the head, agent config included.

    Used only when masking failed and the user passed
    ``--allow-unisolated-cli``: the review then runs on the full head.

    A git failure raises :class:`WorkspaceMaskError` from :func:`_git`.

    Args:
        worktree: The worktree directory.
    """
    root = os.path.realpath(worktree)
    _git(root, "read-tree", "HEAD")
    _git(root, "checkout-index", "-a", "-f")
