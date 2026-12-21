"""Review context collection orchestration."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from urllib.parse import quote

from lintro.ai.integrations import expected_head
from lintro.ai.review.agent_config_paths import agent_config_changes
from lintro.ai.review.context.diff_parse import (
    parse_changed_files,
    split_unified_diff_by_file,
    unified_diff_preamble,
)
from lintro.ai.review.context.git_ops import (
    _ensure_git_repo,
    _git_diff_triple_snapshot,
    _run_gh,
    _run_git,
)
from lintro.ai.review.context.pr_diff_fallback import build_local_pr_diff
from lintro.ai.review.context.pr_metadata import (
    _parse_changed_files_from_diff,
    _parse_pr_view_json,
)
from lintro.ai.review.enums.changed_file_status import ChangedFileStatus
from lintro.ai.review.enums.file_skip_reason import FileSkipReason
from lintro.ai.review.enums.review_checkout import ReviewCheckout
from lintro.ai.review.enums.review_context_error_code import ReviewContextErrorCode
from lintro.ai.review.exceptions import (
    REVIEW_HEAD_ATTR,
    ReviewContextError,
    known_review_head,
)
from lintro.ai.review.glob_utils import path_matches_any_glob
from lintro.ai.review.models.changed_file import ChangedFile
from lintro.ai.review.models.pr_metadata import PRMetadata
from lintro.ai.review.models.review_context import ReviewContext
from lintro.ai.review.models.skipped_file import SkippedFile
from lintro.ai.review.pr_head import checkout_pr_head, empty_workspace
from lintro.ai.review.pr_head_guard import RemoveOnError

_WORKFLOW_PATH_PREFIX = ".github/workflows/"


def collect_review_context(
    *,
    base: str | None = None,
    uncommitted: bool = False,
    pr_number: int | None = None,
    repo: str | None = None,
    paths: list[str] | None = None,
    exclude_globs: list[str] | None = None,
    allow_unisolated_cli: bool = False,
    origin_gate: Callable[[ReviewContext], None] | None = None,
) -> ReviewContext:
    """Collect git diff context for review.

    Args:
        base: Base branch for ``merge-base`` three-dot diffs. When omitted,
            resolves the repository default branch via ``git symbolic-ref``.
        uncommitted: When True, collect staged and unstaged diffs against HEAD for
            tracked files. Untracked (never-added) files are excluded and logged.
        pr_number: Pull request number to review via ``gh``.
        repo: Optional ``owner/name`` repository for ``--pr`` mode.
        paths: Optional path prefixes to filter changed files and diff hunks.
        exclude_globs: Optional ``ai.exclude_paths`` globs. Matching files are
            dropped from the review and recorded as skipped with that reason,
            so a configured exclusion never reads as coverage.
        allow_unisolated_cli: ``--allow-unisolated-cli`` (#3759): on ``--pr``,
            check the head out in full when its agent configuration cannot be
            masked, instead of refusing the review.
        origin_gate: Called on ``--pr`` with the collected context once
            the head worktree exists but before any of its files are
            written (#3759); raising refuses the review with nothing
            of the head on disk.

    Returns:
        Parsed review context with unified diff and changed file metadata.

    Raises:
        ReviewContextError: When git/gh prerequisites fail or the diff is empty.
    """
    _validate_review_mode(
        base=base,
        uncommitted=uncommitted,
        pr_number=pr_number,
        repo=repo,
    )
    if pr_number is None:
        _ensure_git_repo()
        repo_root = _run_git(args=["rev-parse", "--show-toplevel"]).stdout.strip()
    else:
        repo_root = ""

    if pr_number is not None:
        context = _collect_pr_context(
            pr_number=pr_number,
            repo=repo,
        )
        with known_review_head(context.head_ref):
            validate_review_context_diff(context=context)
        # Captured from the full file list, before any path filter (#3759).
        context = replace(
            context,
            agent_config_changes=agent_config_changes(context.changed_files),
        )
        gated = context
        # The agent reads the PR's head, never the ambient tree (#2733): the
        # one decision is a verified head worktree or no tree at all. The
        # ambient checkout is never the fallback, whatever commit it is at
        # — a matching commit says nothing about uncommitted edits. A HEAD
        # checkout is an untrusted cwd (#2925): the run marks it so the
        # agent CLIs ignore the head's project configuration, and the head
        # is checked out with that configuration left off disk (#3759).
        with known_review_head(context.head_ref):
            worktree = checkout_pr_head(
                pr_number=pr_number,
                head_oid=context.head_ref,
                head_fetched=context.diff_source == "local-git",
                allow_unmasked=allow_unisolated_cli,
                gate=(lambda: origin_gate(gated)) if origin_gate else None,
            )
            checkout = ReviewCheckout.HEAD
            if worktree is None:
                worktree = empty_workspace()
                checkout = ReviewCheckout.NONE
            repo_root = worktree.path
            context = replace(context, checkout=checkout, head_worktree=worktree)
    elif uncommitted:
        context = _collect_uncommitted_context()
    else:
        resolved_base = base if base is not None else resolve_default_base_branch()
        context = _collect_branch_context(base=resolved_base)

    # The tree exists from here on (#2733): whatever raises before the run
    # owns it — a filter, the validation, an interrupt — removes it.
    with known_review_head(context.head_ref), RemoveOnError(context.head_worktree):
        context = _finish_context(
            context=context,
            paths=paths,
            exclude_globs=exclude_globs,
        )
        if not context.changed_files and not context.unified_diff.strip():
            raise ReviewContextError(
                "No changes found for review. Verify the diff range or path filters.",
                code=ReviewContextErrorCode.NO_CHANGES,
                skipped_files=tuple(context.skipped_files),
            )
        validate_review_context_diff(context=context)
    return replace(context, repo_root=repo_root)


def _finish_context(
    *,
    context: ReviewContext,
    paths: list[str] | None,
    exclude_globs: list[str] | None,
) -> ReviewContext:
    """Apply the path filters and read the post-images.

    Args:
        context: The collected context.
        paths: Optional path prefixes to keep.
        exclude_globs: Optional globs to drop.

    Returns:
        The filtered context with its post-image files.
    """
    if paths:
        context = _filter_context_by_paths(context=context, paths=paths)
    if exclude_globs:
        context = _filter_context_by_excludes(
            context=context,
            exclude_globs=exclude_globs,
        )

    return _populate_post_image_files(context=context)


def validate_review_context_diff(*, context: ReviewContext) -> None:
    """Ensure changed files align with parseable unified diff sections.

    Args:
        context: Collected review context.

    Raises:
        ReviewContextError: When changed files and diff content are inconsistent.
    """
    try:
        _validate_context_diff(context=context)
    except ReviewContextError as exc:
        if context.diff_source != "local-git":
            raise
        raise ReviewContextError(
            "GitHub refused the pull request diff for size. "
            f"The local diff failed validation: {exc}. "
            "Retry with current pull request metadata and a checkout whose git diff "
            "can read both verified commits.",
            code=ReviewContextErrorCode.PR_LOCAL_DIFF_FAILED,
        ) from exc


def _validate_context_diff(*, context: ReviewContext) -> None:
    """Check that changed-file metadata matches the unified diff sections."""
    if not context.changed_files:
        if context.unified_diff.strip():
            per_file_diffs = split_unified_diff_by_file(
                unified_diff=context.unified_diff,
            )
            if not per_file_diffs:
                raise ReviewContextError(
                    "Unified diff contains changes but no parseable file sections.",
                    code=ReviewContextErrorCode.NO_PARSEABLE_DIFF,
                )
            paths = ", ".join(per_file_diffs)
            raise ReviewContextError(
                "Unified diff contains file sections "
                f"({paths}) but no changed file metadata.",
                code=ReviewContextErrorCode.DIFF_DESYNC,
            )
        return

    if not context.unified_diff.strip():
        paths = ", ".join(changed_file.path for changed_file in context.changed_files)
        raise ReviewContextError(
            f"Changed files listed ({paths}) but unified diff is empty.",
            code=ReviewContextErrorCode.DIFF_DESYNC,
        )

    per_file_diffs = split_unified_diff_by_file(unified_diff=context.unified_diff)
    if not per_file_diffs:
        paths = ", ".join(changed_file.path for changed_file in context.changed_files)
        raise ReviewContextError(
            f"No parseable diff sections found for changed files: {paths}.",
            code=ReviewContextErrorCode.NO_PARSEABLE_DIFF,
        )

    missing = [
        changed_file.path
        for changed_file in context.changed_files
        if changed_file.path not in per_file_diffs
    ]
    if missing:
        raise ReviewContextError(
            f"Changed files missing diff sections: {', '.join(missing)}.",
            code=ReviewContextErrorCode.DIFF_DESYNC,
        )

    changed_paths = {changed_file.path for changed_file in context.changed_files}
    extra = [path for path in per_file_diffs if path not in changed_paths]
    if extra:
        raise ReviewContextError(
            f"Diff sections missing changed-file metadata: {', '.join(extra)}.",
            code=ReviewContextErrorCode.DIFF_DESYNC,
        )


def resolve_default_base_branch() -> str:
    """Resolve the repository default branch name.

    Returns:
        Default branch name detected from origin/HEAD or common local branches.

    Raises:
        ReviewContextError: When no default branch can be determined.
    """
    result = _run_git(
        args=["symbolic-ref", "refs/remotes/origin/HEAD"],
        check=False,
    )
    if result.returncode == 0:
        ref = result.stdout.strip()
        if ref.startswith("refs/remotes/"):
            return ref.removeprefix("refs/remotes/")

    for candidate in ("main", "master", "develop"):
        for ref in (candidate, f"origin/{candidate}"):
            verify = _run_git(args=["rev-parse", "--verify", ref], check=False)
            if verify.returncode == 0:
                return ref

    raise ReviewContextError(
        "Could not determine default branch. Pass --base explicitly.",
        code=ReviewContextErrorCode.DEFAULT_BRANCH_UNKNOWN,
    )


def _validate_review_mode(
    *,
    base: str | None,
    uncommitted: bool,
    pr_number: int | None,
    repo: str | None,
) -> None:
    """Reject incompatible review context collection modes.

    Args:
        base: Optional explicit base branch for branch mode.
        uncommitted: Whether uncommitted mode was requested.
        pr_number: Optional pull request number for PR mode.
        repo: Optional ``owner/name`` repository for PR mode.

    Raises:
        ReviewContextError: When more than one collection mode is requested.
    """
    if uncommitted and base is not None:
        raise ReviewContextError(
            "Cannot combine uncommitted=True with an explicit base branch.",
            code=ReviewContextErrorCode.INVALID_REVIEW_MODE,
        )
    if pr_number is None:
        if repo is not None:
            raise ReviewContextError(
                "Cannot provide repo without pr_number.",
                code=ReviewContextErrorCode.INVALID_REVIEW_MODE,
            )
        return
    if uncommitted:
        raise ReviewContextError(
            "Cannot combine pr_number with uncommitted=True.",
            code=ReviewContextErrorCode.INVALID_REVIEW_MODE,
        )
    if base is not None:
        raise ReviewContextError(
            "Cannot combine pr_number with an explicit base branch.",
            code=ReviewContextErrorCode.INVALID_REVIEW_MODE,
        )


def _collect_branch_context(*, base: str) -> ReviewContext:
    """Collect diff context for ``merge-base(base, HEAD)...HEAD``.

    Args:
        base: Base branch name for merge-base resolution.

    Returns:
        Review context for commits on the current branch.

    Raises:
        ReviewContextError: When merge-base resolution fails.
    """
    merge_base = _run_git(args=["merge-base", base, "HEAD"]).stdout.strip()
    if not merge_base:
        raise ReviewContextError(
            f"Could not resolve merge-base between {base!r} and HEAD.",
            code=ReviewContextErrorCode.MERGE_BASE_FAILED,
        )

    head_ref = _run_git(args=["rev-parse", "HEAD"]).stdout.strip()
    diff_range = f"{merge_base}...{head_ref}"
    unified_diff, name_status, numstat = _git_diff_triple_snapshot(
        diff_args=[diff_range],
    )
    changed_files = parse_changed_files(
        name_status=name_status,
        numstat=numstat,
    )

    return ReviewContext(
        base_ref=merge_base,
        head_ref=head_ref,
        changed_files=changed_files,
        unified_diff=unified_diff,
        pr_metadata=None,
        # The range ends at HEAD, which is what is checked out.
        checkout=ReviewCheckout.HEAD,
    )


def _collect_uncommitted_context() -> ReviewContext:
    """Collect staged and unstaged diffs against HEAD for tracked files.

    Untracked files are not included in ``git diff HEAD`` output. When present,
    a warning is logged so callers know the review scope is incomplete.

    Returns:
        Review context for the working tree and index.
    """
    untracked = _run_git(
        args=["ls-files", "--others", "--exclude-standard"],
    ).stdout.strip()
    if untracked:
        from loguru import logger

        untracked_lines = untracked.splitlines()
        sample = ", ".join(untracked_lines[:5])
        suffix = "..." if len(untracked_lines) > 5 else ""
        logger.warning(
            "Uncommitted review excludes {} untracked file(s): {}{}. "
            "Stage or commit new files to include them.",
            len(untracked_lines),
            sample,
            suffix,
        )

    head_ref = _run_git(args=["rev-parse", "HEAD"]).stdout.strip()
    unified_diff, name_status, numstat = _git_diff_triple_snapshot(
        diff_args=[head_ref],
    )
    changed_files = parse_changed_files(
        name_status=name_status,
        numstat=numstat,
    )

    return ReviewContext(
        base_ref=head_ref,
        head_ref="WORKTREE",
        changed_files=changed_files,
        unified_diff=unified_diff,
        pr_metadata=None,
        checkout=ReviewCheckout.WORKTREE,
    )


def _collect_pr_context(
    *,
    pr_number: int,
    repo: str | None,
) -> ReviewContext:
    """Collect diff context for a pull request via ``gh``.

    Args:
        pr_number: Pull request number.
        repo: Optional ``owner/name`` repository override.

    Returns:
        Review context including PR metadata.

    Raises:
        ReviewContextError: When gh metadata or diff retrieval fails.
    """
    diff_args = ["pr", "diff", str(pr_number)]
    view_args = [
        "pr",
        "view",
        str(pr_number),
        "--json",
        "title,body,number,baseRefOid,headRefOid,headRepository,headRepositoryOwner,changedFiles",
    ]
    if repo is not None:
        diff_args.extend(["--repo", repo])
        view_args.extend(["--repo", repo])

    pr_metadata: PRMetadata | None
    base_ref: str
    head_ref: str
    try:
        view_payload = _run_gh(args=view_args).stdout
        pr_metadata, base_ref, head_ref = _parse_pr_view_json(
            payload=view_payload,
            repo_override=repo,
        )
    except ReviewContextError as exc:
        with known_review_head(getattr(exc, REVIEW_HEAD_ATTR, "")):
            raise ReviewContextError(
                f"Failed to load pull request metadata for #{pr_number}: {exc}",
                code=exc.code,
            ) from exc

    bound_head = expected_head.expected()
    if bound_head is not None and head_ref != bound_head:
        with known_review_head(head_ref):
            raise ReviewContextError(
                f"Pull request #{pr_number} head is {head_ref[:12]}, not the"
                f" expected {bound_head[:12]}; a newer run reviews the new head.",
                code=ReviewContextErrorCode.PR_HEAD_MOVED,
            )
    if bound_head is not None and repo is not None:
        # Bound to the verified commits, not the mutable PR number (#3663):
        # the same three-dot range ``gh pr diff`` renders.
        diff_args = [
            "api",
            "-H",
            "Accept: application/vnd.github.diff",
            f"repos/{repo}/compare/{base_ref}...{head_ref}",
        ]

    with known_review_head(head_ref):
        try:
            unified_diff = _run_gh(args=diff_args).stdout
        except ReviewContextError as exc:
            if exc.code is not ReviewContextErrorCode.GH_DIFF_SIZE_REFUSED:
                raise
            return build_local_pr_diff(
                metadata=pr_metadata,
                base=base_ref,
                head=head_ref,
                refusal=exc,
            )
        changed_files = _parse_changed_files_from_diff(unified_diff=unified_diff)
        if pr_metadata.changed_files and not changed_files:
            raise ReviewContextError(
                "GitHub reports changed files but the raw PR diff has "
                "no parseable file sections.",
                code=ReviewContextErrorCode.DIFF_DESYNC,
            )

        return ReviewContext(
            base_ref=base_ref,
            head_ref=head_ref,
            changed_files=changed_files,
            unified_diff=unified_diff,
            pr_metadata=pr_metadata,
            checkout=_probe_pr_checkout(base_ref=base_ref, head_ref=head_ref),
            diff_source="github",
        )


def _probe_pr_checkout(*, base_ref: str, head_ref: str) -> ReviewCheckout:
    """Work out which end of a PR range the local checkout holds, if any.

    PR mode needs no local repository (the diff comes from ``gh``), so this
    is best effort: the dogfood workflow checks out the base ref, a
    developer running ``--pr`` locally may have either end or something
    else entirely, and a missing repository is simply unknown.

    Args:
        base_ref: The PR's base commit OID.
        head_ref: The PR's head commit OID.

    Returns:
        The checkout kind, ``UNKNOWN`` when it cannot be determined.
    """
    try:
        result = _run_git(args=["rev-parse", "HEAD"], check=False)
    except (OSError, ReviewContextError):
        return ReviewCheckout.UNKNOWN
    if result.returncode != 0:
        return ReviewCheckout.UNKNOWN
    current = result.stdout.strip()
    if current and current == base_ref:
        return ReviewCheckout.BASE
    if current and current == head_ref:
        return ReviewCheckout.HEAD
    return ReviewCheckout.UNKNOWN


def _populate_post_image_files(*, context: ReviewContext) -> ReviewContext:
    """Read full workflow file contents at head for changed workflow paths."""
    workflow_paths = [
        changed_file.path
        for changed_file in context.changed_files
        if changed_file.path.startswith(_WORKFLOW_PATH_PREFIX)
        and changed_file.status is not ChangedFileStatus.DELETED
    ]
    if not workflow_paths:
        return context

    post_image_files: dict[str, str] = {}
    head_repo: str | None = None
    if context.pr_metadata is not None:
        head_repo = context.pr_metadata.head_repo or context.pr_metadata.repo
    for path in workflow_paths:
        content = read_file_at_head(
            path=path,
            head_ref=context.head_ref,
            repo=head_repo,
        )
        if content is not None:
            post_image_files[path] = content

    if not post_image_files:
        return context

    return replace(context, post_image_files=post_image_files)


def make_head_file_reader(
    *,
    context: ReviewContext,
) -> Callable[[str], str | None]:
    """Build a memoized reader for repository files at the review head.

    Patch validation (#2101) needs the same never-execute-the-PR-tree access
    the context layer already uses for workflow post-images: read the blob at
    the head ref, falling back to the GitHub contents API in ``--pr`` mode.
    Handing callers a plain callable keeps the validator pure and lets tests
    substitute a dictionary lookup instead of a git or ``gh`` process.

    Args:
        context: Collected review context naming the head ref and, in ``--pr``
            mode, the head repository to fetch from.

    Returns:
        A callable mapping a repository-relative path to the file's contents at
        head, or ``None`` when the path is unreadable there. Results — misses
        included — are cached for the callable's lifetime, so a file shared by
        several findings costs one subprocess.
    """
    repo: str | None = None
    if context.pr_metadata is not None:
        repo = context.pr_metadata.head_repo or context.pr_metadata.repo
    cache: dict[str, str | None] = {}

    def _read(path: str) -> str | None:
        """Return the file's content at head, memoized per path.

        Args:
            path: Repository-relative path to read.

        Returns:
            File content at head, or ``None`` when it is unreadable.
        """
        if path in cache:
            return cache[path]
        content = read_file_at_head(
            path=path,
            head_ref=context.head_ref,
            repo=repo,
        )
        cache[path] = content
        return content

    return _read


def read_file_at_head(
    *,
    path: str,
    head_ref: str,
    repo: str | None = None,
) -> str | None:
    """Return a repository file's content at the head revision.

    This read goes to git objects, not to a checkout: the content comes from
    the local git object store when it is present, and from the GitHub
    contents API otherwise. On ``--pr`` the agent separately reads the PR head
    as data in a temporary worktree (#2733). Lintro runs nothing from it, the
    head's agent configuration is masked out of it (#3759), and the Claude
    and Codex CLIs also run there with project configuration disabled
    (#2925); see "Agent CLI isolation" in docs/ai-features.md.

    Args:
        path: Repository-relative path to read.
        head_ref: Head ref to read at, or ``WORKTREE`` for the working tree.
        repo: ``owner/name`` slug used for the API fallback in ``--pr`` mode.

    Returns:
        The file content, or ``None`` when the path is unreadable at head.
    """
    if head_ref == "WORKTREE":
        try:
            repo_root = Path(
                _run_git(args=["rev-parse", "--show-toplevel"]).stdout.strip(),
            ).resolve()
            # ``path`` can be model-authored (finding paths feed patch
            # validation, #2101): confine the read to the repository so an
            # absolute path or a ``..`` hop cannot reach host files.
            file_path = (repo_root / path).resolve()
            if not file_path.is_relative_to(repo_root):
                return None
            if not file_path.is_file():
                return None
            return file_path.read_text(encoding="utf-8", errors="surrogateescape")
        except (OSError, ReviewContextError):
            return None

    content: str | None = None
    try:
        result = _run_git(args=["show", f"{head_ref}:{path}"], check=False)
        if result.returncode == 0:
            # A zero exit means the path exists at head; preserve empty stdout
            # as a real empty file rather than falling back to stale diff hunks.
            content = result.stdout
    except ReviewContextError:
        content = None

    if content is not None:
        return content
    if repo is not None:
        return _read_file_at_head_via_gh(
            path=path,
            head_ref=head_ref,
            repo=repo,
        )
    return None


def _read_file_at_head_via_gh(
    *,
    path: str,
    head_ref: str,
    repo: str,
) -> str | None:
    """Fetch file content from GitHub when local git objects are missing.

    Args:
        path: Repository-relative path to read.
        head_ref: Head ref to read at.
        repo: ``owner/name`` slug to fetch from.

    Returns:
        The raw file content, or ``None`` when the API call failed.
    """
    try:
        encoded_path = quote(path, safe="/")
        encoded_ref = quote(head_ref, safe="")
        result = _run_gh(
            args=[
                "api",
                f"repos/{repo}/contents/{encoded_path}?ref={encoded_ref}",
                "-H",
                "Accept: application/vnd.github.raw",
            ],
        )
    except ReviewContextError:
        return None
    return result.stdout


def _filter_context_by_paths(
    *,
    context: ReviewContext,
    paths: list[str],
) -> ReviewContext:
    """Filter changed files and diff hunks to the requested path prefixes.

    Args:
        context: Source review context.
        paths: Path prefixes to retain.

    Returns:
        Filtered review context.
    """
    normalized_paths = [_normalize_path_prefix(path=path) for path in paths]
    retained = [
        changed_file
        for changed_file in context.changed_files
        if _changed_file_matches_any_prefix(
            changed_file=changed_file,
            prefixes=normalized_paths,
        )
    ]
    return restrict_context(
        context=context,
        retained=retained,
        reason=FileSkipReason.PATH_FILTER,
    )


def _filter_context_by_excludes(
    *,
    context: ReviewContext,
    exclude_globs: list[str],
) -> ReviewContext:
    """Drop changed files matching the configured exclusion globs.

    ``ai.exclude_paths`` is how a repository says "never send this to a model"
    — generated code, vendored trees, docs. Dropping those files silently would
    make the review's file list claim coverage it never had, so each exclusion
    is recorded with its own reason and surfaces in the skipped list.

    A rename is excluded when *either* of its paths matches: the diff of a file
    moved out of an excluded tree still carries the excluded content, and an
    exclusion that a rename can defeat is not an exclusion.

    Args:
        context: Source review context.
        exclude_globs: Glob patterns from ``ai.exclude_paths``.

    Returns:
        The context without the excluded files, carrying a skip record for each.
    """
    patterns = tuple(exclude_globs)
    retained = [
        changed_file
        for changed_file in context.changed_files
        if not any(
            path_matches_any_glob(path=candidate, patterns=patterns)
            for candidate in (changed_file.path, changed_file.previous_path)
            if candidate is not None
        )
    ]
    if len(retained) == len(context.changed_files):
        return context
    return restrict_context(
        context=context,
        retained=retained,
        reason=FileSkipReason.CONFIG_EXCLUDED,
    )


def restrict_context(
    *,
    context: ReviewContext,
    retained: list[ChangedFile],
    reason: FileSkipReason,
    records: Mapping[str, SkippedFile] | None = None,
) -> ReviewContext:
    """Rebuild a context around a retained subset of its changed files.

    Args:
        context: Source review context.
        retained: Changed files the caller decided to keep.
        reason: Why the dropped files were dropped, recorded per file.
        records: Skip records to use for dropped paths in place of the bare
            reason, for a caller that knows more (size, category; #3785).

    Returns:
        A context whose diff, post-image files and changed-file list cover only
        the retained paths, with a skip record for every dropped one.
    """
    per_file_diffs = split_unified_diff_by_file(unified_diff=context.unified_diff)
    retained_paths = {changed_file.path for changed_file in retained}
    retained_diff_parts = [
        diff_text
        for path, diff_text in per_file_diffs.items()
        if path in retained_paths
    ]
    preamble = (
        unified_diff_preamble(unified_diff=context.unified_diff)
        if retained_diff_parts
        else ""
    )
    unified_diff = preamble + "".join(retained_diff_parts)
    retained_post_image = {
        path: content
        for path, content in context.post_image_files.items()
        if path in retained_paths
    }
    # Record the exclusions rather than letting them vanish: a filter is the
    # difference between "the review saw nothing wrong here" and "the review
    # never looked", and only the per-file reason distinguishes them.
    skipped = [
        *context.skipped_files,
        *(
            (records or {}).get(changed_file.path)
            or SkippedFile(path=changed_file.path, reason=reason)
            for changed_file in context.changed_files
            if changed_file.path not in retained_paths
        ),
    ]
    return replace(
        context,
        changed_files=retained,
        unified_diff=unified_diff,
        post_image_files=retained_post_image,
        skipped_files=skipped,
    )


def _changed_file_matches_any_prefix(
    *,
    changed_file: ChangedFile,
    prefixes: list[str],
) -> bool:
    """Return True when a changed file's current or previous path matches."""
    candidate_paths = [changed_file.path]
    if changed_file.previous_path is not None:
        candidate_paths.append(changed_file.previous_path)
    return any(
        _path_matches_any_prefix(path=path, prefixes=prefixes)
        for path in candidate_paths
    )


def _normalize_path_prefix(*, path: str) -> str:
    """Normalize a user path prefix for matching.

    Args:
        path: Raw user-supplied path prefix.

    Returns:
        Normalized POSIX-style prefix without leading ``./`` or trailing slashes.
    """
    normalized = path.replace("\\", "/")
    if normalized in {".", "./", "/"}:
        return ""
    while True:
        previous = normalized
        while normalized.startswith("/"):
            normalized = normalized.lstrip("/")
        while normalized.startswith("./"):
            normalized = normalized[2:]
        if normalized == previous:
            break
    if normalized in {".", ""}:
        return ""
    while normalized.endswith("/") and len(normalized) > 1:
        normalized = normalized[:-1]
    return normalized


def _path_matches_any_prefix(*, path: str, prefixes: list[str]) -> bool:
    """Return True when ``path`` equals or is under any prefix.

    Args:
        path: Repository-relative file path.
        prefixes: Normalized path prefixes.

    Returns:
        True when the path matches any prefix.
    """
    normalized_path = path.replace("\\", "/")
    for prefix in prefixes:
        if (
            prefix == ""
            or normalized_path == prefix
            or normalized_path.startswith(
                f"{prefix}/",
            )
        ):
            return True
    return False
