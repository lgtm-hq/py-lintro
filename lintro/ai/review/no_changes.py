"""Shared disclosure for a context selection that has no reviewable changes."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from lintro.ai.review.enums.file_skip_reason import FileSkipReason
from lintro.ai.review.exceptions import ReviewContextError
from lintro.ai.review.models.skipped_file import SkippedFile
from lintro.ai.review.sanitize import sanitize_comment_text

__all__ = [
    "MAX_LISTED_SKIPS",
    "NO_CHANGES_DETAIL",
    "left_out_by_default",
    "no_changes_banner",
    "no_changes_payload",
]

NO_CHANGES_DETAIL = "No reviewable changes, no review ran."

#: How many skipped files the sticky banner names before it counts the rest.
MAX_LISTED_SKIPS = 20


def left_out_by_default(error: ReviewContextError) -> bool:
    """Tell whether the selection is empty because generated files were left out.

    The diff then has changes in it; lintro chose not to read them (#3785).
    Such a skip keeps the open-P1 gate of the rounds before it, since an
    earlier ``--include-generated`` round may have found a P1 in those files.

    Args:
        error: The empty context selection.

    Returns:
        True when a generated file or lockfile is among the skipped files.
    """
    return any(item.reason is FileSkipReason.GENERATED for item in error.skipped_files)


def no_changes_payload(
    error: ReviewContextError,
    *,
    open_p1: int = 0,
) -> dict[str, Any]:
    """Build an explicit skip envelope without claiming review coverage.

    Args:
        error: The empty context selection, retaining deliberate exclusions.
        open_p1: Open P1 records an earlier round left, when the skip keeps
            their gate; written as ``open_p1`` only when there are any.

    Returns:
        A JSON-compatible disclosure of the skipped review and files.
    """
    payload: dict[str, Any] = {
        "outcome": "no_changes",
        "review_ran": False,
        "detail": NO_CHANGES_DETAIL,
        "skipped_files": [
            {"path": item.path, "reason": item.reason.value, "detail": item.label}
            for item in error.skipped_files
        ],
    }
    if open_p1 > 0:
        payload["open_p1"] = open_p1
    return payload


def no_changes_banner(*, skipped_files: Sequence[SkippedFile], open_p1: int) -> str:
    """Render the sticky banner for a round that reviewed nothing.

    Args:
        skipped_files: Files left out before the selection came up empty.
        open_p1: Open P1 records the stored state still tracks.

    Returns:
        A block quote naming the skip, the open P1 count when there is one,
        and each skipped file with its reason.
    """
    lines = [f"> {NO_CHANGES_DETAIL}"]
    if open_p1 > 0:
        noun = "finding" if open_p1 == 1 else "findings"
        lines.append(
            f"> {open_p1} open P1 {noun} from an earlier round stay open: a "
            "skipped round resolves nothing.",
        )
    if skipped_files:
        lines.extend([">", "> Files left out of the review:"])
        lines.extend(
            f"> - `{sanitize_comment_text(item.path, limit=300)}` — "
            f"{sanitize_comment_text(item.label, limit=300)}"
            for item in skipped_files[:MAX_LISTED_SKIPS]
        )
        hidden = len(skipped_files) - MAX_LISTED_SKIPS
        if hidden > 0:
            lines.append(f"> - … and {hidden} more")
    return "\n".join(lines)
