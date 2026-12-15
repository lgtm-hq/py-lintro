"""Single secret-redaction choke point for every review prompt path.

Extracted from :mod:`lintro.ai.review.orchestrator` so the built-in checklist
passes and the custom review agent passes (issue #1245) share one
implementation instead of each growing their own.
"""

from __future__ import annotations

from collections.abc import Iterable

from loguru import logger

from lintro.ai.review.context.diff_parse import split_unified_diff_by_file
from lintro.ai.review.models.scrubbed_file import ScrubbedFile
from lintro.ai.secrets import count_redactions, is_config_path

__all__ = ["merge_scrubbed_files", "redact_prompt_text", "scrubbed_files"]


def redact_prompt_text(
    *,
    text: str,
    source: str,
    path: str | None = None,
) -> str:
    """Redact detected secrets from prompt text before provider dispatch.

    Every diff, PR metadata blob, or maintainer-authored agent body destined
    for an external AI provider passes through here so credentials never leave
    the machine. Only credential values are replaced; the key and separator
    of an assignment stay (#3485). A diff's file headers mark its config
    files (``.ini``, ``.cfg``, ``.conf``, ``.env``, ``.properties``) by
    themselves; *path* does the same for a single file's content.

    Args:
        text: Raw text destined for an AI provider prompt.
        source: Human-readable label for the text origin, used in log lines.
        path: The file *text* holds, when it is one file's content, so a
            config file's spaced ``key = value`` lines are scrubbed.

    Returns:
        The text with any detected secrets replaced by ``[REDACTED]``.
    """
    redacted, count = count_redactions(text, config=is_config_path(path))
    if count:
        logger.warning(
            "Redacted {count} potential secret(s) from review {source} "
            "before sending to the AI provider.",
            count=count,
            source=source,
        )
    return redacted


def scrubbed_files(
    *,
    diffs: Iterable[str],
    paths: Iterable[str] | None = None,
) -> tuple[ScrubbedFile, ...]:
    """Count, per file, the values scrubbed from the diff text a review sent.

    Args:
        diffs: The unified diff texts the review embedded in its prompts.
        paths: When given, only these files are reported (the ones the run
            actually reviewed).

    Returns:
        One entry per file with at least one redaction, sorted by path.
    """
    wanted = set(paths) if paths is not None else None
    totals: dict[str, int] = {}
    for diff in diffs:
        # CRLF is normalised first, as the diff gate does: the file-header
        # parser rejects a CR before the newline and would find no file.
        normalized = diff.replace("\r\n", "\n")
        for path, section in split_unified_diff_by_file(
            unified_diff=normalized,
        ).items():
            if wanted is not None and path not in wanted:
                continue
            count = count_redactions(section)[1]
            if count:
                totals[path] = totals.get(path, 0) + count
    return tuple(
        ScrubbedFile(path=path, redactions=count)
        for path, count in sorted(totals.items())
    )


def merge_scrubbed_files(
    *groups: tuple[ScrubbedFile, ...],
) -> tuple[ScrubbedFile, ...]:
    """Merge per-pass scrubbing records into one entry per file.

    A file several passes embedded (the built-in chunk and a custom agent)
    is reported once, with the highest count any one prompt carried: each
    prompt scrubbed the same diff text, so the counts are not added.

    Args:
        *groups: Scrubbing records from each pass.

    Returns:
        One entry per file, sorted by path.
    """
    merged: dict[str, int] = {}
    for group in groups:
        for item in group:
            merged[item.path] = max(merged.get(item.path, 0), item.redactions)
    return tuple(
        ScrubbedFile(path=path, redactions=count)
        for path, count in sorted(merged.items())
    )
