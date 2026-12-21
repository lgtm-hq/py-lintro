"""Review diff context container."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from lintro.ai.review.enums.review_checkout import ReviewCheckout

if TYPE_CHECKING:
    from lintro.ai.review.pr_head import PrHeadWorktree
from lintro.ai.review.models.changed_file import ChangedFile
from lintro.ai.review.models.coverage_degradation import CoverageDegradation
from lintro.ai.review.models.pr_metadata import PRMetadata
from lintro.ai.review.models.skipped_file import SkippedFile


@dataclass
class ReviewContext:
    """Collected diff context for an AI review run.

    Attributes:
        base_ref: Base commit OID or sentinel (``WORKTREE``) for the diff range.
            In PR mode, local-git reports the merge base; github reports the
            base branch tip from the metadata.
        head_ref: Head commit OID for the diff range.
        changed_files: Parsed changed file entries.
        unified_diff: Full unified diff text for the selected range.
        pr_metadata: Optional PR metadata when reviewing a pull request.
        post_image_files: Full post-change contents for changed workflow files
            keyed by repository-relative path.
        repo_root: Absolute path to the git repository root. On ``--pr`` it
            is the PR head's temporary worktree (#2733).
        head_worktree: The temporary worktree checked out at the PR head
            (#2733), removed when the run ends; ``None`` off ``--pr`` or when
            no tree is available (``checkout`` is then ``NONE``).
        skipped_files: Changed files dropped during context collection, each
            carrying why it was dropped. Reported on the per-review comment so
            a narrowed review scope is visible rather than implied (#1910).
        checkout: Which side of the range the working tree holds, so the
            git-native prompt can say what a disk read means (#2685).
        diff_source: Source of the diff (github, local-git, or git).
        agent_config_changes: Agent configuration files the pull request
            adds or changes (#3759), captured from its full file list
            before any path filter. Empty off ``--pr``.
        deferred_files: Hand-authored changed files left out because the
            diff was over ``ai.cli_max_diff_bytes`` (#3785). They are out of
            ``changed_files`` and the diff but stay review-eligible, so the
            round's coverage is incomplete until they are reviewed.
        scope_degradations: Coverage degradations the diff-scope step
            recorded for this run (the deferral above).
    """

    base_ref: str
    head_ref: str
    changed_files: list[ChangedFile]
    unified_diff: str
    pr_metadata: PRMetadata | None = None
    post_image_files: dict[str, str] = field(default_factory=dict)
    repo_root: str = ""
    head_worktree: PrHeadWorktree | None = None
    skipped_files: list[SkippedFile] = field(default_factory=list)
    checkout: ReviewCheckout = ReviewCheckout.UNKNOWN
    diff_source: str = "git"
    agent_config_changes: tuple[str, ...] = ()
    deferred_files: tuple[ChangedFile, ...] = ()
    scope_degradations: tuple[CoverageDegradation, ...] = ()
