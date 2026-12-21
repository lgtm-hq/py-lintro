"""Shared disclosure for a context selection that has no reviewable changes."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from lintro.ai.review.enums.file_skip_reason import FileSkipReason
from lintro.ai.review.exceptions import ReviewContextError
from lintro.ai.review.github_constants import STICKY_FOOTER_NEUTRAL, STICKY_MARKER
from lintro.ai.review.models.skipped_file import SkippedFile
from lintro.ai.review.sanitize import sanitize_comment_text

__all__ = [
    "MAX_LISTED_SKIPS",
    "NO_CHANGES_DETAIL",
    "has_no_changes_header",
    "is_no_changes_notice",
    "left_out_by_default",
    "no_changes_banner",
    "no_changes_notice",
    "no_changes_payload",
]

NO_CHANGES_DETAIL = "No reviewable changes, no review ran."

#: How many skipped files the sticky banner names before it counts the rest.
MAX_LISTED_SKIPS = 20

#: What opens the comment of a skipped round that has no board to stamp.
_NOTICE_HEADER = f"{STICKY_MARKER}\n## 🔎 Lintro Review — no review ran"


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


def _shown(text: str) -> str:
    """Make a skipped path or its reason safe to show in the comment.

    A path is whatever the pull request names its files. One spelling a
    hidden HTML comment could plant a review-state block for a later round
    to read back, and a line break in one could end the banner early. The
    comment delimiters are split by a zero-width space, which a code span
    still shows as written, and the text is kept on one line (#3785).

    Args:
        text: A skipped file's path or reason label.

    Returns:
        The text on one line, with no HTML comment delimiter left whole.
    """
    flat = " ".join(sanitize_comment_text(text, limit=300).splitlines())
    return flat.replace("<!--", "<\u200b!--").replace("-->", "--\u200b>")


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
            f"> - `{_shown(item.path)}` — {_shown(item.label)}"
            for item in skipped_files[:MAX_LISTED_SKIPS]
        )
        hidden = len(skipped_files) - MAX_LISTED_SKIPS
        if hidden > 0:
            lines.append(f"> - … and {hidden} more")
    return "\n".join(lines)


def no_changes_notice(*, skipped_files: Sequence[SkippedFile]) -> str:
    """Render the comment of a skipped round that has no board to stamp.

    A first round of only generated files has no earlier board to carry the
    banner, and saying nothing would leave the pull request with no sign
    that files went unread (#3785). The notice takes the sticky's marker, so
    the first real round rewrites it into the board.

    Args:
        skipped_files: Files left out before the selection came up empty.

    Returns:
        The comment body: a header, the skip banner and the neutral footer.
    """
    return "\n\n".join(
        [
            _NOTICE_HEADER,
            no_changes_banner(skipped_files=skipped_files, open_p1=0),
            STICKY_FOOTER_NEUTRAL,
        ],
    )


def has_no_changes_header(body: str) -> bool:
    """Tell whether a skipped round with no board wrote this comment.

    No review ran for such a comment, so no lintro ever stored review state
    in it: whatever its skipped paths spell is not state (#3785). The check
    reads the header alone, which no file in the pull request can shape,
    where :func:`is_no_changes_notice` also judges the layout below it.

    Args:
        body: Existing sticky body.

    Returns:
        Whether the comment opens with the skip notice's header.
    """
    return body.startswith(_NOTICE_HEADER)


def is_no_changes_notice(body: str) -> bool:
    """Recognize only the complete skip-notice layout, never a board.

    Args:
        body: Existing sticky body.

    Returns:
        Whether the comment is a notice :func:`no_changes_notice` rendered,
        with or without a delivery stamp after it. Any other layout is
        treated as a board, which a skipped round never replaces.
    """
    sections = body.split("\n\n")
    if len(sections) == 4 and sections[-1].startswith("<!-- "):
        sections.pop()  # The hidden delivery stamp of a result-file run.
    if len(sections) != 3 or sections[0] != _NOTICE_HEADER:
        return False
    banner = sections[1].split("\n")
    return (
        banner[0] == f"> {NO_CHANGES_DETAIL}"
        and all(line.startswith(">") for line in banner)
        and sections[2] == STICKY_FOOTER_NEUTRAL
    )
