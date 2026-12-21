"""Decide which changed files a review reads before the diff is measured (#3785).

Two steps run on the collected context, in this order:

1. **Generated files and lockfiles are left out** (unless
   ``--include-generated`` / ``ai.review_include_generated``), so their bulk
   never counts against ``ai.cli_max_diff_bytes``.
2. **An oversized hand-authored diff is reviewed in part.** On the CLI
   transport a diff still over the ceiling used to refuse the whole review.
   It now keeps the highest-priority files that fit (security and CI first,
   then source, configuration, tests, and documentation and fixtures last)
   and defers the rest, unless ``ai.cli_strict_diff_ceiling`` is set or no
   file fits at all.

Neither step is silent. Every file left out carries a skip record with its
size, and a deferral is a coverage degradation: the deferred files stay
review-eligible, so the round's coverage is incomplete and its verdict is
withheld.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from lintro.ai.enums import AITransport
from lintro.ai.review.classifier import classify_changed_files
from lintro.ai.review.context.collection import read_file_at_head, restrict_context
from lintro.ai.review.context.diff_parse import (
    split_unified_diff_by_file,
    unified_diff_preamble,
)
from lintro.ai.review.context.git_ops import _run_git
from lintro.ai.review.enums.coverage_degradation_reason import (
    CoverageDegradationReason,
)
from lintro.ai.review.enums.diff_category import DiffCategory
from lintro.ai.review.enums.file_domain import FileDomain
from lintro.ai.review.enums.file_skip_reason import FileSkipReason
from lintro.ai.review.enums.review_context_error_code import ReviewContextErrorCode
from lintro.ai.review.exceptions import ReviewContextError
from lintro.ai.review.generated_files import (
    GITATTRIBUTES_PATH,
    detect_generated_files,
)
from lintro.ai.review.models.coverage_degradation import (
    SYNTHESIS_CHUNK_INDEX,
    CoverageDegradation,
)
from lintro.ai.review.models.skipped_file import SkippedFile

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from lintro.ai.config import AIConfig
    from lintro.ai.review.models.review_context import ReviewContext

__all__ = ["TUNING_GUIDANCE", "rank_changed_file", "scope_review_diff"]

#: What to change when the ceiling bites; one wording on every surface.
TUNING_GUIDANCE = (
    "raise ai.cli_max_diff_bytes, narrow with ai.exclude_paths or --path, or "
    "use --transport api"
)
_FIXTURE_SEGMENTS = frozenset(
    {"fixtures", "testdata", "snapshots", "__snapshots__", "golden", "test_samples"},
)


def rank_changed_file(
    *,
    path: str,
    domains: Iterable[FileDomain],
) -> tuple[int, DiffCategory]:
    """Rank one changed file for an oversized diff; lower is reviewed first.

    Args:
        path: Repository-relative path.
        domains: The classifier's domains for the path.

    Returns:
        ``(priority, category)``: security and CI files first, then source,
        configuration, tests, and bulk documentation and fixtures last.
    """
    tags = set(domains)
    if _FIXTURE_SEGMENTS.intersection(PurePosixPath(path.lower()).parts[:-1]):
        return 4, DiffCategory.TESTS
    if tags & {FileDomain.SECURITY, FileDomain.CI}:
        return 0, DiffCategory.CODE
    if tags & {FileDomain.TEST, FileDomain.E2E}:
        return 3, DiffCategory.TESTS
    if FileDomain.SOURCE not in tags and FileDomain.DOCS in tags:
        return 4, DiffCategory.DOCS
    if FileDomain.SOURCE not in tags and tags & {FileDomain.CONFIG, FileDomain.DEPS}:
        return 2, DiffCategory.CONFIG
    return 1, DiffCategory.CODE


def _size(text: str) -> int:
    """Return the UTF-8 byte length the diff ceiling measures."""
    return len(text.encode("utf-8", errors="surrogateescape"))


def _base_gitattributes(*, context: ReviewContext) -> str:
    """Read the root ``.gitattributes`` the change under review cannot edit.

    Args:
        context: The collected review context.

    Returns:
        The file at the base commit. Only a local run whose base commit
        cannot be resolved at all falls back to the working tree; a pull
        request never does, so its head cannot mark its own files generated.
    """
    base = context.base_ref
    if context.pr_metadata is not None:
        repo = context.pr_metadata.repo
        return (
            read_file_at_head(path=GITATTRIBUTES_PATH, head_ref=base, repo=repo) or ""
        )
    try:
        shown = _run_git(args=["show", f"{base}:{GITATTRIBUTES_PATH}"], check=False)
        if shown.returncode == 0:
            return shown.stdout
        resolved = _run_git(args=["cat-file", "-e", f"{base}^{{commit}}"], check=False)
    except ReviewContextError:
        return ""
    if resolved.returncode == 0:
        return ""  # The base exists and carries no attributes file.
    return read_file_at_head(path=GITATTRIBUTES_PATH, head_ref="WORKTREE") or ""


def _exclude_generated(*, context: ReviewContext) -> ReviewContext:
    """Drop generated files and lockfiles, recording each with its size."""
    diffs = split_unified_diff_by_file(unified_diff=context.unified_diff)
    found = detect_generated_files(
        changed_files=context.changed_files,
        diffs=diffs,
        gitattributes=_base_gitattributes(context=context),
        base_ref=context.base_ref,
    )
    if not found:
        return context
    records = {
        path: SkippedFile(
            path=path,
            reason=FileSkipReason.GENERATED,
            detail=f"{signal}, {_size(diffs.get(path, '')):,} bytes",
            diff_bytes=_size(diffs.get(path, "")),
        )
        for path, signal in found.items()
    }
    context = restrict_context(
        context=context,
        retained=[file for file in context.changed_files if file.path not in found],
        reason=FileSkipReason.GENERATED,
        records=records,
    )
    if not context.changed_files:
        raise ReviewContextError(
            "No changes left to review: every changed file is a generated file "
            "or a lockfile. Pass --include-generated to review them.",
            code=ReviewContextErrorCode.NO_CHANGES,
            skipped_files=tuple(context.skipped_files),
        )
    return context


def _by_category(sizes: Mapping[str, tuple[DiffCategory, int]]) -> str:
    """Render per-category byte totals, largest category first."""
    totals: Counter[DiffCategory] = Counter()
    for category, size in sizes.values():
        totals[category] += size
    return ", ".join(f"{name} {size:,}" for name, size in totals.most_common()) or "0"


def _fit_ceiling(
    *,
    context: ReviewContext,
    ceiling: int,
    strict: bool,
) -> ReviewContext:
    """Keep the highest-priority files that fit the ceiling; defer the rest.

    Args:
        context: The context after generated files were left out.
        ceiling: ``ai.cli_max_diff_bytes``.
        strict: ``ai.cli_strict_diff_ceiling``: refuse instead of deferring.

    Returns:
        The context unchanged when its diff fits, else one holding the files
        that fit, with the others recorded as deferred.

    Raises:
        ReviewContextError: ``DIFF_TOO_LARGE`` in strict mode, or when no
            single file fits the ceiling.
    """
    total = _size(context.unified_diff)
    if total <= ceiling:
        return context
    diffs = split_unified_diff_by_file(unified_diff=context.unified_diff)
    sizes: dict[str, tuple[DiffCategory, int]] = {}
    priority: dict[str, int] = {}
    for item in classify_changed_files(context.changed_files):
        priority[item.path], category = rank_changed_file(
            path=item.path,
            domains=item.domains,
        )
        sizes[item.path] = (category, _size(diffs.get(item.path, "")))
    preamble = unified_diff_preamble(unified_diff=context.unified_diff)
    remaining = ceiling - _size(preamble)
    kept: dict[str, tuple[DiffCategory, int]] = {}
    # Smallest first inside a priority, so one huge file cannot crowd out
    # its whole tier; a file that does not fit is passed over, not a stop.
    for path in sorted(sizes, key=lambda item: (priority[item], sizes[item][1], item)):
        if sizes[path][1] <= remaining:
            kept[path] = sizes[path]
            remaining -= sizes[path][1]
    deferred = {path: entry for path, entry in sizes.items() if path not in kept}
    generated = sum(
        item.diff_bytes
        for item in context.skipped_files
        if item.reason is FileSkipReason.GENERATED
    )
    if strict or not kept:
        why = "ai.cli_strict_diff_ceiling is set" if strict else "no single file fits"
        raise ReviewContextError(
            "Diff is too large for CLI-transport review "
            f"({total:,} bytes > {ceiling:,} byte ceiling; {why}). "
            f"Bytes by category: {_by_category(sizes)}; "
            f"generated bytes excluded: {generated:,}. "
            f"{TUNING_GUIDANCE[0].upper()}{TUNING_GUIDANCE[1:]}.",
            code=ReviewContextErrorCode.DIFF_TOO_LARGE,
        )
    detail = (
        f"{len(deferred)} of {len(sizes)} files deferred; "
        f"reviewed bytes: {_by_category(kept)}; "
        f"deferred bytes: {_by_category(deferred)}; "
        f"generated bytes excluded: {generated:,}"
    )
    records = {
        path: SkippedFile(
            path=path,
            reason=FileSkipReason.DIFF_BUDGET,
            detail=f"{category}, {size:,} bytes",
            diff_bytes=size,
        )
        for path, (category, size) in deferred.items()
    }
    restricted = restrict_context(
        context=context,
        retained=[file for file in context.changed_files if file.path in kept],
        reason=FileSkipReason.DIFF_BUDGET,
        records=records,
    )
    return replace(
        restricted,
        deferred_files=tuple(
            file for file in context.changed_files if file.path in deferred
        ),
        scope_degradations=(
            CoverageDegradation(
                reason=CoverageDegradationReason.DIFF_BUDGET_DEFERRED,
                chunk_index=SYNTHESIS_CHUNK_INDEX,
                split=False,
                limit=ceiling,
                detail=detail,
                paths=tuple(sorted(deferred)),
            ),
        ),
    )


def scope_review_diff(*, context: ReviewContext, ai_config: AIConfig) -> ReviewContext:
    """Leave out generated files, then fit the rest to the CLI diff ceiling.

    Args:
        context: The collected review context.
        ai_config: Effective AI configuration (``review_include_generated``,
            ``cli_max_diff_bytes``, ``cli_strict_diff_ceiling``, transport).

    Returns:
        The context the review reads, with a skip record for every file
        left out and a coverage degradation when files were deferred.
    """
    if not context.changed_files:
        return context  # Nothing to leave out, nothing to fit.
    if not ai_config.review_include_generated:
        context = _exclude_generated(context=context)
    if ai_config.transport != AITransport.CLI:
        return context
    return _fit_ceiling(
        context=context,
        ceiling=ai_config.cli_max_diff_bytes,
        strict=ai_config.cli_strict_diff_ceiling,
    )
