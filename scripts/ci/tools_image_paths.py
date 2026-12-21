#!/usr/bin/env python3
"""Classify pull-request paths for the lintro-tools candidate and promote flows.

The candidate workflow and the main-push promotion must agree on what a
consumer-only pull request is. Both import the definition from here, so a
pull request that promotion skips can never receive a candidate digest pin.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any, NamedTuple

# Dockerfiles that only consume the tools image through a digest pin.
CONSUMER_PATHS = frozenset({"Dockerfile", "docker/ai-tools.Dockerfile"})


def is_consumer_only(paths: Iterable[str]) -> bool:
    """Return whether a pull request only changes downstream consumer pins.

    Args:
        paths: Paths the pull request changes against its own base.

    Returns:
        ``True`` only for a non-empty set of paths within ``CONSUMER_PATHS``.
        An empty set is unknown rather than consumer-only.
    """
    changed = set(paths)
    return bool(changed) and changed.issubset(CONSUMER_PATHS)


class PullRequestFileList(NamedTuple):
    """Paths a pull request changes, with the number of file records.

    Attributes:
        paths: Every path the pull request touches, including rename sources.
        record_count: Number of file records GitHub returned. A rename is one
            record with two paths, so this is what ``changed_files`` counts.
    """

    paths: set[str]
    record_count: int


def slurped_pages(payload: object, *, strict: bool = False) -> list[dict[str, Any]]:
    """Flatten a ``gh api --paginate --slurp`` response.

    Args:
        payload: Decoded response: a list of pages, each a list of objects.
        strict: Reject a page entry that is not an object instead of leaving
            it out.

    Raises:
        RuntimeError: If the response or one of its pages is not a list, or,
            when *strict*, if a page holds a non-object entry.

    Returns:
        Every object entry across all pages.
    """
    if not isinstance(payload, list):
        raise RuntimeError("GitHub returned a non-list paginated response")
    entries: list[dict[str, Any]] = []
    for page in payload:
        if not isinstance(page, list):
            raise RuntimeError("GitHub returned a malformed response page")
        for item in page:
            if isinstance(item, dict):
                entries.append(item)
            elif strict:
                raise RuntimeError("GitHub returned a non-object page entry")
    return entries


def _record_paths(*, record: dict[str, Any], pr_number: int) -> set[str]:
    """Return the paths one pull-request file record touches.

    Args:
        record: File record from the pull-request files endpoint.
        pr_number: Pull-request number, for the error message.

    Raises:
        RuntimeError: If the filename is unusable, or if a renamed record (or
            any record carrying ``previous_filename``) has no usable source
            name. A rename removes its source path, so an unknown source
            leaves the change set unknown.

    Returns:
        The record's path, plus its previous path when it was renamed.
    """
    filename = record.get("filename")
    if not isinstance(filename, str) or not filename:
        raise RuntimeError(f"PR #{pr_number} file list has unusable entries")
    paths = {filename}
    if record.get("status") == "renamed" or "previous_filename" in record:
        previous = record.get("previous_filename")
        if not isinstance(previous, str) or not previous:
            raise RuntimeError(
                f"PR #{pr_number} file list has a rename without a source path",
            )
        paths.add(previous)
    return paths


def pull_request_file_list(
    *,
    repository: str,
    pr_number: int,
    gh_json: Callable[..., object],
) -> PullRequestFileList:
    """Return every path a pull request changes, with its file-record count.

    GitHub computes this list from the merge base, so commits a rebase pulls
    in from ``main`` are not part of it. A renamed file contributes both its
    new and its previous path, because the rename removes the previous one.

    Args:
        repository: ``owner/name`` repository slug.
        pr_number: Pull-request number.
        gh_json: ``gh api`` runner returning the decoded JSON response.

    Raises:
        RuntimeError: If a page is malformed, an entry is not an object or
            has no filename, a rename has no source path, or two records
            name the same destination filename, so a partial list is never
            mistaken for the complete one.

    Returns:
        The changed paths across all result pages and the number of records
        they came from. Compare the record count, not the number of paths,
        with the pull request's ``changed_files``.
    """
    records = slurped_pages(
        gh_json(
            f"repos/{repository}/pulls/{pr_number}/files?per_page=100",
            "--paginate",
            "--slurp",
        ),
        strict=True,
    )
    paths: set[str] = set()
    seen_filenames: set[str] = set()
    for record in records:
        record_paths = _record_paths(record=record, pr_number=pr_number)
        # Validated as a non-empty string by _record_paths. Rename sources
        # stay out of this check: one may equal another record's destination.
        filename = record["filename"]
        if filename in seen_filenames:
            raise RuntimeError(
                f"PR #{pr_number} file list repeats the path {filename!r}",
            )
        seen_filenames.add(filename)
        paths |= record_paths
    return PullRequestFileList(paths=paths, record_count=len(records))


def pull_request_files(
    *,
    repository: str,
    pr_number: int,
    gh_json: Callable[..., object],
) -> set[str]:
    """Return every path a pull request changes against its own base.

    Args:
        repository: ``owner/name`` repository slug.
        pr_number: Pull-request number.
        gh_json: ``gh api`` runner returning the decoded JSON response.

    Raises:
        RuntimeError: If the file list is malformed; see
            ``pull_request_file_list``.

    Returns:
        The changed paths across all result pages, including rename sources.
    """
    return pull_request_file_list(
        repository=repository,
        pr_number=pr_number,
        gh_json=gh_json,
    ).paths
