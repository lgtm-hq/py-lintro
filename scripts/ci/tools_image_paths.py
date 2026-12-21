#!/usr/bin/env python3
"""Classify pull-request paths for the lintro-tools candidate and promote flows.

The candidate workflow and the main-push promotion must agree on what a
consumer-only pull request is. Both import the definition from here, so a
pull request that promotion skips can never receive a candidate digest pin.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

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


def slurped_pages(payload: object) -> list[dict[str, Any]]:
    """Flatten a ``gh api --paginate --slurp`` response.

    Args:
        payload: Decoded response: a list of pages, each a list of objects.

    Raises:
        RuntimeError: If the response or one of its pages is not a list.

    Returns:
        Every object entry across all pages.
    """
    if not isinstance(payload, list):
        raise RuntimeError("GitHub returned a non-list paginated response")
    entries: list[dict[str, Any]] = []
    for page in payload:
        if not isinstance(page, list):
            raise RuntimeError("GitHub returned a malformed response page")
        entries.extend(item for item in page if isinstance(item, dict))
    return entries


def pull_request_files(
    *,
    repository: str,
    pr_number: int,
    gh_json: Callable[..., object],
) -> set[str]:
    """Return every path a pull request changes against its own base.

    GitHub computes this list from the merge base, so commits a rebase pulls
    in from ``main`` are not part of it.

    Args:
        repository: ``owner/name`` repository slug.
        pr_number: Pull-request number.
        gh_json: ``gh api`` runner returning the decoded JSON response.

    Raises:
        RuntimeError: If a page is malformed or an entry has no filename, so
            a partial list is never mistaken for the complete one.

    Returns:
        The changed paths across all result pages.
    """
    files = slurped_pages(
        gh_json(
            f"repos/{repository}/pulls/{pr_number}/files?per_page=100",
            "--paginate",
            "--slurp",
        ),
    )
    paths = {name for file in files if isinstance(name := file.get("filename"), str)}
    if len(paths) != len(files):
        raise RuntimeError(f"PR #{pr_number} file list has unusable entries")
    return paths
