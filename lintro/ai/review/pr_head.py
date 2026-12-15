"""A working tree at the pull request's head for the agent to read (#2733).

On ``--pr`` the CLI transport's agent reads a temporary worktree at the
verified pull request head, rather than the ambient checkout. The shared
head fetch also supplies the local diff fallback when GitHub refuses a diff
for size. It fetches ``refs/pull/<n>/head`` into a private ref and requires
it to match the head SHA reported by GitHub. The worktree becomes
``repo_root`` for provider calls and is removed when the run ends. When a
worktree is unavailable, the agent runs without tools
(:attr:`ReviewCheckout.NONE`), never against the ambient tree. The tree is
checked out with the head's agent configuration masked
(:mod:`lintro.ai.review.pr_head_mask`, #3759); when that fails the run is
refused unless the user passed ``--allow-unisolated-cli``. The worktree
lives in the user's private cache, outside every working tree of the
repository (:mod:`lintro.ai.review.pr_head_cache`), so no agent CLI that
looks up its ancestors for config reaches the clone.

Ownership of the tree, from creation to removal, is split three ways:
:class:`~lintro.ai.review.pr_head_guard.RemoveOnError` covers everything
before the run — collection's filters and validation, what ``prepare_review``
does after collection, and each adapter's whole window between
``prepare_review`` and ``execute_review`` (one scope each in the CLI command
and the MCP toolkit, not an enumeration of exits — the rule is that the scope
opens at the first statement after preparation); the run's own ``finally``
in ``run_review_async`` covers execution; and the ``atexit`` registry here is
the backstop for whatever neither reached. A SIGKILL escapes all three and is
swept by the next run.
"""

from __future__ import annotations

import atexit
import contextlib
import os
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import IO, TYPE_CHECKING, NoReturn

from loguru import logger

from lintro.ai.enums import AITransport
from lintro.ai.review.context.git_ops import _run_git, fetch_pr_head
from lintro.ai.review.enums.coverage_degradation_reason import (
    CoverageDegradationReason,
)
from lintro.ai.review.enums.review_context_error_code import ReviewContextErrorCode
from lintro.ai.review.exceptions import ReviewContextError
from lintro.ai.review.models.coverage_degradation import (
    CARRIED_CHUNK_INDEX,
    CoverageDegradation,
)
from lintro.ai.review.pr_head_cache import CACHE_DIR_ENV, private_scratch_dir
from lintro.ai.review.pr_head_cache import pr_head_cache_dir as _cache_dir
from lintro.ai.review.pr_head_lock import open_lock, release_lock, try_lock
from lintro.ai.review.pr_head_mask import (
    SAFE_GIT_CONFIG,
    WorkspaceMaskError,
    mask_worktree,
    unmask_worktree,
)

if TYPE_CHECKING:
    from lintro.ai.config import AIConfig
    from lintro.ai.review.run_planning import ReviewRunPlan

__all__ = [
    "PrHeadWorktree",
    "checkout_pr_head",
    "fetch_pr_head",
    "no_tree_degradations",
    "prune_stale_pr_worktrees",
    "remove_pr_head",
]

_OID_PREFIX_LEN = 12


def _is_owned_name(name: str) -> bool:
    """Tell whether a cache entry name is one :func:`checkout_pr_head` writes.

    Args:
        name: The directory name, expected as ``<pr>-<oid12>-<pid>``.

    Returns:
        True for a name of that shape; anything else is not ours to remove.
    """
    parts = name.split("-")
    if len(parts) != 3:
        return False
    number, oid, pid = parts
    return (
        number.isdigit()
        and len(oid) == _OID_PREFIX_LEN
        and all(char in "0123456789abcdef" for char in oid)
        and pid.isdigit()
    )


@dataclass(frozen=True, slots=True)
class PrHeadWorktree:
    """A checked-out PR head the run may read.

    The path is unique to the run (the PR, the head and this process), and
    the run holds an exclusive lock on ``<path>.lock`` for its whole life:
    another run's startup sweep removes a worktree only after winning that
    lock, so a live run's tree is never pulled from under it.

    Attributes:
        path: Absolute path of the worktree; the run's ``repo_root``.
        repo_root: The repository the worktree belongs to (for removal).
        head_oid: The commit checked out, verified against the PR's head.
        lock: The held lock file, released on removal.
        masked: Whether the head's agent configuration was left off disk
            (#3759). False for the empty workspace and for a head checked
            out in full under ``--allow-unisolated-cli``.
        masked_paths: The index paths the mask left off disk.
    """

    path: str
    repo_root: str
    head_oid: str
    lock: IO[str] | None = field(default=None, compare=False, repr=False)
    masked: bool = False
    masked_paths: tuple[str, ...] = ()


def checkout_pr_head(
    *,
    pr_number: int,
    head_oid: str,
    head_fetched: bool = False,
    allow_unmasked: bool = False,
    gate: Callable[[], None] | None = None,
) -> PrHeadWorktree | None:
    """Fetch the PR head and check it out, masked, in a temporary worktree.

    Args:
        pr_number: The pull request number, for ``refs/pull/<n>/head``.
        head_oid: The head commit ``gh`` reported; the fetched ref must
            resolve to it, or the worktree is not created.
        head_fetched: Whether the diff fallback already verified the head fetch.
        allow_unmasked: ``--allow-unisolated-cli``: when masking fails, check
            the head out in full instead of refusing the run.
        gate: Called once the worktree exists, before any file of the
            head is written; an exception from it removes the worktree
            and propagates.

    Returns:
        The worktree, or ``None`` when the command does not run inside a
        git repository, the fetch is refused, or the fetched head is not
        the one ``gh`` reported. ``None`` means "no tree": the caller runs
        without tools rather than against the ambient tree. A head that was
        checked out but could not be masked raises ``ReviewContextError``
        (``PR_HEAD_UNMASKED``) from :func:`_mask_failed` unless
        *allow_unmasked* is on.

    Raises:
        BaseException: Whatever *gate* raised, after the worktree is removed.
    """
    try:
        root = _run_git(args=["rev-parse", "--show-toplevel"], check=False)
    except ReviewContextError:
        return None
    if root.returncode != 0 or not root.stdout.strip():
        return None
    repo_root = root.stdout.strip()
    prune_stale_pr_worktrees(repo_root=repo_root)
    try:
        if not head_fetched:
            fetch_pr_head(pr_number=pr_number, head_oid=head_oid)
        base = _cache_dir(repo_root)
        if base is None:
            return None
        path = base / f"{pr_number}-{head_oid[:_OID_PREFIX_LEN]}-{os.getpid()}"
        lock = open_lock(path)
        if lock is None:
            return None
        if not try_lock(lock):
            # Only this process can hold a lock at this pid-unique path; a
            # held one is a prior incarnation still winding down. Do not race.
            lock.close()
            logger.warning(
                "PR head worktree {} is locked; the review runs without a tree.",
                path,
            )
            return None
        lock.seek(0)
        lock.truncate()
        lock.write(f"{os.getpid()}\n")
        lock.flush()
        added = _run_git(
            args=[*SAFE_GIT_CONFIG, "worktree", "add", "--no-checkout", "--detach"]
            + [str(path), head_oid],
            check=False,
        )
        if added.returncode != 0:
            logger.warning(
                "Could not check out the PR head in a worktree ({}); the review "
                "runs without a tree.",
                added.stderr.strip()[:200],
            )
            release_lock(lock)
            with contextlib.suppress(OSError):
                Path(f"{path}.lock").unlink(missing_ok=True)
            return None
    except ReviewContextError as exc:
        logger.warning(
            "PR head checkout failed ({}); the review runs without a tree.",
            exc,
        )
        return None
    worktree = _owned(
        PrHeadWorktree(
            path=str(path),
            repo_root=repo_root,
            head_oid=head_oid,
            lock=lock,
        ),
    )
    if gate is not None:
        try:
            gate()
        except BaseException:
            remove_pr_head(worktree)
            raise
    try:
        masked_paths = mask_worktree(worktree.path)
    except (WorkspaceMaskError, OSError) as exc:
        return _mask_failed(worktree, reason=str(exc), allow_unmasked=allow_unmasked)
    logger.info(
        "Reviewing PR #{} against its head {} at {} ({} agent-config path(s) masked)",
        pr_number,
        head_oid[:12],
        path,
        len(masked_paths),
    )
    return _owned(replace(worktree, masked=True, masked_paths=masked_paths))


def _mask_failed(
    worktree: PrHeadWorktree,
    *,
    reason: str,
    allow_unmasked: bool,
) -> PrHeadWorktree:
    """Refuse an unmaskable head, or check it out in full when the user allows it.

    Args:
        worktree: The head worktree whose masking failed.
        reason: Why masking failed.
        allow_unmasked: Whether ``--allow-unisolated-cli`` was passed.

    Returns:
        The worktree, unmasked, when *allow_unmasked* is on.

    Raises:
        ReviewContextError: Otherwise, after removing the worktree.
    """
    if allow_unmasked:
        try:
            unmask_worktree(worktree.path)
        except (WorkspaceMaskError, OSError) as exc:
            reason = f"{reason}; full checkout also failed: {exc}"
        else:
            logger.warning(
                "Could not mask the PR head's agent configuration ({}); "
                "--allow-unisolated-cli: the agent CLI runs on the full head.",
                reason,
            )
            return worktree
    remove_pr_head(worktree)
    raise ReviewContextError(
        "Refusing to review: the pull request head could not be checked out "
        f"with its agent configuration masked ({reason}). An agent CLI run "
        "there could load hooks, rules or skills the pull request planted. "
        "Re-run with --allow-unisolated-cli to accept that risk.",
        code=ReviewContextErrorCode.PR_HEAD_UNMASKED,
    )


_LIVE: dict[str, PrHeadWorktree] = {}


def _remove_live_at_exit() -> None:
    """Remove every tree still registered when the interpreter exits."""
    for worktree in list(_LIVE.values()):
        remove_pr_head(worktree)


atexit.register(_remove_live_at_exit)


def _owned(worktree: PrHeadWorktree) -> PrHeadWorktree:
    """Register a tree for removal at its creation.

    The run removes the tree itself when it ends, but the tree exists from
    context collection on, before the run is entered: a provider that fails
    to construct or a command that exits early ("already converged") would
    otherwise leave it until a later sweep. One module-level registry backs
    one ``atexit`` hook, and :func:`remove_pr_head` drops the entry, so a
    long-lived process (the MCP server) accumulates nothing across runs.

    Args:
        worktree: The tree just created.

    Returns:
        The same tree.
    """
    _LIVE[worktree.path] = worktree
    return worktree


def empty_workspace() -> PrHeadWorktree:
    """Create an empty directory for a run that has no tree to offer.

    Every CLI transport runs its agent in ``repo_root``, and only some can
    have their tools switched off, so a run without a tree confines the
    agent to an empty directory rather than whatever ``cwd`` happens to be.
    It lives where the head worktrees do, outside every working tree of the
    repository (#3759): an agent CLI that reads its ancestors' rules must
    find none of the clone's. :func:`remove_pr_head` removes it like a head
    worktree. With no safe place for it, ``ReviewContextError``
    (``PR_WORKSPACE_UNSAFE``) is raised from :func:`_no_safe_workspace`.

    Returns:
        The workspace handle; ``repo_root`` and ``head_oid`` are empty.
    """
    try:
        top = _run_git(args=["rev-parse", "--show-toplevel"], check=False)
        repo_root = top.stdout.strip() if top.returncode == 0 else None
    except ReviewContextError:
        repo_root = None
    scratch = private_scratch_dir(repo_root)
    if scratch is None:
        _no_safe_workspace()
    path = tempfile.mkdtemp(prefix="lintro-review-no-tree-", dir=str(scratch))
    # An empty *repository*: the Codex CLI refuses to run outside one
    # ("Not inside a trusted directory"), and an empty history offers the
    # agent nothing more than an empty directory did.
    with contextlib.suppress(ReviewContextError):
        _run_git(args=["-C", path, "init", "-q"], check=False)
    return _owned(PrHeadWorktree(path=path, repo_root="", head_oid=""))


def _no_safe_workspace() -> NoReturn:
    """Refuse a run that has nowhere private, outside the clone, to work.

    Raises:
        ReviewContextError: Always.
    """
    raise ReviewContextError(
        "Refusing to review: there is no private directory outside the "
        "repository's working trees for the agent's workspace (the cache base "
        f"is inside the clone or unusable). Set {CACHE_DIR_ENV} to a directory "
        "outside the clone.",
        code=ReviewContextErrorCode.PR_WORKSPACE_UNSAFE,
    )


def remove_pr_head(worktree: PrHeadWorktree | None) -> None:
    """Remove a head worktree or empty workspace; a no-op for ``None``.

    Safe to call more than once and on every exit path: a worktree already
    gone is not an error, and a failure to remove is logged, not raised,
    since the review's result is already in hand. A symlink at the path is
    never followed into.

    Args:
        worktree: The worktree to remove.
    """
    if worktree is None:
        return
    _LIVE.pop(worktree.path, None)
    if worktree.repo_root:
        try:
            _run_git(
                args=[
                    "-C",
                    worktree.repo_root,
                    "worktree",
                    "remove",
                    "--force",
                    worktree.path,
                ],
                check=False,
            )
        except ReviewContextError as exc:
            logger.debug("git worktree remove failed: {}", exc)
    if Path(worktree.path).is_symlink():
        logger.warning("{} is a symlink; not removing it.", worktree.path)
    else:
        shutil.rmtree(worktree.path, ignore_errors=True)
    release_lock(worktree.lock)
    with contextlib.suppress(OSError):
        Path(f"{worktree.path}.lock").unlink(missing_ok=True)


def prune_stale_pr_worktrees(*, repo_root: str) -> None:
    """Drop head worktrees a killed run left behind.

    A SIGKILL cannot run the cleanup, so every run starts by pruning what
    an earlier one could not remove: git's own record first, then any
    directory under the cache path whose lock nobody holds. A directory
    whose lock is held belongs to a live run and is left alone.

    Args:
        repo_root: The repository whose cache directory to sweep.
    """
    base = _cache_dir(repo_root)
    if base is None:
        return
    with contextlib.suppress(ReviewContextError):
        _run_git(args=["-C", repo_root, "worktree", "prune"], check=False)
    try:
        entries = list(base.iterdir())
    except OSError as exc:
        # A sweep that cannot read the cache is skipped, never a failure of
        # the checkout that asked for it.
        logger.warning("Cannot sweep the PR head cache ({}); skipping.", exc)
        return
    for stale in entries:
        # Only what this module wrote, and never through a symlink.
        if stale.is_symlink() or not stale.is_dir():
            continue
        if not _is_owned_name(stale.name):
            continue
        probe = open_lock(stale)
        if probe is None:
            continue
        if not try_lock(probe):
            probe.close()
            continue  # a live run owns it
        remove_pr_head(
            PrHeadWorktree(
                path=str(stale),
                repo_root=repo_root,
                head_oid="",
                lock=probe,
            ),
        )


def no_tree_degradations(
    *,
    plan: ReviewRunPlan,
    ai_config: AIConfig,
) -> tuple[CoverageDegradation, ...]:
    """Return the run-level row recording that the agent had no tree.

    Args:
        plan: The resolved run plan (``tools_disabled``).
        ai_config: Effective AI configuration; only the CLI transport has an
            agent that could have read a tree.

    Returns:
        One ``NO_TREE_FOR_AGENT`` narrative row when tools were off for the
        run on the CLI transport, else nothing.
    """
    if not plan.tools_disabled or ai_config.transport is not AITransport.CLI:
        return ()
    return (
        CoverageDegradation(
            reason=CoverageDegradationReason.NO_TREE_FOR_AGENT,
            chunk_index=CARRIED_CHUNK_INDEX,
            split=False,
        ),
    )
