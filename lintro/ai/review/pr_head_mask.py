"""Check out a PR head with its agent configuration left off disk (#3759).

The agent CLI's working directory on ``lintro review --pr`` is a worktree of
the pull request's head (#2733). Codex and Cursor have no switch that stops
them reading some project configuration from there (Codex repository skills,
Cursor hooks and rules), so the head is materialised without it instead:

1. ``git worktree add --no-checkout`` creates the tree with nothing on disk.
   Every git call here runs with :data:`SAFE_GIT_CONFIG`: no repository
   hook and no filesystem-monitor command.
2. ``git read-tree HEAD`` fills the index. Each entry that
   :func:`~lintro.ai.review.agent_config_paths.is_untrusted_agent_config_path`
   matches gets the skip-worktree bit and is never written.
3. Every other blob is written from the raw object store
   (:mod:`lintro.ai.review.pr_head_blobs`), never through ``checkout-index``,
   so no smudge, clean or process filter the user's git config names runs.
   Regular files first, then symlinks: a symlink whose target is absolute,
   leaves the tree, or lands on a masked path (lexically or once resolved)
   is not created, and is skip-worktree'd too.
4. Last, the tree on disk is walked. Any entry that folds to a masked name,
   any symlink that escapes, or any directory the walk cannot read fails
   the mask. Nothing runs after this audit.

Skip-worktree entries are neither written nor reported as deleted, so
``git status`` stays clean, and ``git show HEAD:<path>`` still reads them as
data. The diff the review prompt carries comes from GitHub or git objects,
never this tree, so a pull request that changes a masked file is still
reviewed.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterable

from lintro.ai.review.agent_config_paths import is_untrusted_agent_config_path
from lintro.ai.review.context.git_ops import _run_git
from lintro.ai.review.exceptions import ReviewContextError
from lintro.ai.review.pr_head_blobs import (
    SAFE_GIT_CONFIG,
    IndexEntry,
    iter_blobs,
    write_file,
)

__all__ = [
    "SAFE_GIT_CONFIG",
    "WorkspaceMaskError",
    "mask_worktree",
    "unmask_worktree",
]

_FILE_MODES = frozenset({"100644", "100755"})
_SYMLINK_MODE = "120000"
_GITLINK_MODE = "160000"
_BATCH = 200


class WorkspaceMaskError(Exception):
    """The head could not be checked out with its agent config masked."""


def _git(worktree: str, *args: str) -> str:
    """Run one git command in *worktree* with hooks and helpers disabled.

    Args:
        worktree: The worktree directory.
        *args: The git subcommand and its arguments.

    Returns:
        The command's standard output.

    Raises:
        WorkspaceMaskError: When git fails or cannot be run.
    """
    try:
        result = _run_git(args=["-C", worktree, *SAFE_GIT_CONFIG, *args], check=False)
    except ReviewContextError as exc:
        raise WorkspaceMaskError(str(exc)) from exc
    if result.returncode != 0:
        detail = result.stderr.strip()[:200] or "unknown git error"
        raise WorkspaceMaskError(f"git {args[0]} failed: {detail}")
    return result.stdout


def _index_entries(worktree: str) -> list[IndexEntry]:
    """Return ``(mode, oid, path)`` for every stage-0 index entry.

    Args:
        worktree: The worktree directory.

    Returns:
        The entries, in index order.
    """
    entries: list[IndexEntry] = []
    for record in _git(worktree, "ls-files", "-z", "-s").split("\0"):
        if not record:
            continue
        meta, _, path = record.partition("\t")
        mode, oid, _stage = meta.split(" ", 2)
        entries.append((mode, oid, path))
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


def _lands_badly(root: str, candidate: str) -> bool:
    """Tell whether an absolute path is outside *root* or on masked config.

    Args:
        root: The worktree's resolved absolute path.
        candidate: An absolute, normalised path.

    Returns:
        True when *candidate* leaves *root* or names masked config.
    """
    relative = os.path.relpath(candidate, root)
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        return True
    return relative != os.curdir and is_untrusted_agent_config_path(
        relative.replace(os.sep, "/"),
    )


def _escapes(root: str, link: str, target: str | None = None) -> bool:
    """Tell whether the symlink at *link* points outside or into masked config.

    Args:
        root: The worktree's resolved absolute path.
        link: Absolute path of the symlink inside *root*.
        target: The link's target; read from disk when omitted. Before the
            link exists only the lexical check is possible.

    Returns:
        True when the target is absolute, leaves *root*, or lands on a path
        :func:`is_untrusted_agent_config_path` matches.
    """
    if target is None:
        try:
            target = os.readlink(link)
        except OSError:
            return True
    if os.path.isabs(target) or target.startswith("\\"):
        return True
    lexical = os.path.normpath(os.path.join(os.path.dirname(link), target))
    if _lands_badly(root, lexical):
        return True
    return os.path.lexists(link) and _lands_badly(root, os.path.realpath(link))


def _walk_error(error: OSError) -> None:
    """Fail the audit on a directory the walk cannot read.

    Args:
        error: The error ``os.walk`` reported.

    Raises:
        WorkspaceMaskError: Always.
    """
    raise WorkspaceMaskError(f"cannot audit {error.filename}: {error.strerror}")


def audit_disk(root: str) -> list[str]:
    """Walk the materialised tree for anything the mask should have kept out.

    Args:
        root: The worktree's resolved absolute path.

    Returns:
        Repository-relative paths that fold to a masked name, or symlinks
        that escape; empty when the tree is clean. An unreadable directory
        raises :class:`WorkspaceMaskError` from :func:`_walk_error`.
    """
    offenders: list[str] = []
    for current, dirnames, filenames in os.walk(
        root,
        followlinks=False,
        onerror=_walk_error,
    ):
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


def _materialise(root: str, entries: list[IndexEntry]) -> list[str]:
    """Write *entries* to disk from raw objects; return the ones left off.

    Args:
        root: The worktree's resolved absolute path.
        entries: The entries to write.

    Returns:
        Paths not written: escaping symlinks and case-folded collisions.
    """
    files = [entry for entry in entries if entry[0] in _FILE_MODES]
    links = [entry for entry in entries if entry[0] == _SYMLINK_MODE]
    left_off: list[str] = []
    for (mode, _, path), blob in zip(
        files,
        iter_blobs(root, [oid for _, oid, _ in files]),
        strict=True,
    ):
        if not write_file(root, path, mode=mode, content=blob):
            left_off.append(path)
    for mode, _, path in entries:
        if mode == _GITLINK_MODE:
            os.makedirs(os.path.join(root, *path.split("/")), exist_ok=True)
    created: list[str] = []
    for (_, _, path), blob in zip(
        links,
        iter_blobs(root, [oid for _, oid, _ in links]),
        strict=True,
    ):
        link = os.path.join(root, *path.split("/"))
        target = os.fsdecode(blob)
        if _escapes(root, link, target):
            left_off.append(path)
            continue
        try:
            os.makedirs(os.path.dirname(link), exist_ok=True)
            os.symlink(target, link)
        except OSError:
            left_off.append(path)
            continue
        created.append(path)
    # A chain of links that each look fine can still resolve outside, or end
    # at a link that was refused; repeat until nothing more is removed.
    changed = True
    while changed:
        changed = False
        refused = set(left_off)
        for path in list(created):
            link = os.path.join(root, *path.split("/"))
            target = os.path.normpath(
                os.path.join(os.path.dirname(link), os.readlink(link)),
            )
            onto = os.path.relpath(target, root).replace(os.sep, "/")
            if _escapes(root, link) or onto in refused:
                os.unlink(link)
                created.remove(path)
                left_off.append(path)
                changed = True
    return left_off


def mask_worktree(worktree: str) -> tuple[str, ...]:
    """Materialise a ``--no-checkout`` worktree with its agent config masked.

    Args:
        worktree: A worktree created with ``git worktree add --no-checkout``.

    Returns:
        The index paths left off disk: masked agent config, symlinks that
        point outside the tree or at masked config, and case-folded
        collisions.

    Raises:
        WorkspaceMaskError: When a git step fails or the final audit finds a
            masked path, an escaping symlink or an unreadable directory.
    """
    root = os.path.realpath(worktree)
    _git(root, "read-tree", "HEAD")
    entries = _index_entries(root)
    masked = {path for _, _, path in entries if is_untrusted_agent_config_path(path)}
    left_off = _materialise(root, [e for e in entries if e[2] not in masked])
    skipped = sorted({*masked, *left_off})
    _skip_worktree(root, skipped)
    offenders = audit_disk(root)
    if offenders:
        shown = ", ".join(sorted(offenders)[:5])
        more = len(offenders) - 5
        raise WorkspaceMaskError(
            f"{len(offenders)} masked path(s) still on disk: {shown}"
            + (f" and {more} more" if more > 0 else ""),
        )
    return tuple(skipped)


def unmask_worktree(worktree: str) -> None:
    """Write every file of the head, agent config included.

    Used only when masking failed and the user passed
    ``--allow-unisolated-cli``. Whatever a failed mask left on disk is
    cleared first; files are still written from raw objects, so no git
    filter runs, and symlinks that leave the tree are still left off. A git
    failure raises :class:`WorkspaceMaskError` from :func:`_git`.

    Args:
        worktree: The worktree directory.
    """
    root = os.path.realpath(worktree)
    for name in os.listdir(root):
        if name == ".git":
            continue
        path = os.path.join(root, name)
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        else:
            os.unlink(path)
    _git(root, "read-tree", "HEAD")
    left_off = _materialise(root, _index_entries(root))
    _skip_worktree(root, left_off)
