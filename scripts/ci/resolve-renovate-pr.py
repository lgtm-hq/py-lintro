#!/usr/bin/env python3
"""Resolve the open Renovate PR for the current in-repository branch."""

from __future__ import annotations

import json
import os
import sys
import time

try:
    from github_api import gh_json as _gh_json
    from tools_image_paths import is_consumer_only, pull_request_file_list
except ModuleNotFoundError:
    from scripts.ci.github_api import gh_json as _gh_json
    from scripts.ci.tools_image_paths import (
        is_consumer_only,
        pull_request_file_list,
    )

DEFAULT_ATTEMPTS = 6
DEFAULT_DELAY_SECONDS = 10


def resolve_pr(
    *,
    repository: str,
    branch: str,
    attempts: int = DEFAULT_ATTEMPTS,
    delay_seconds: int = DEFAULT_DELAY_SECONDS,
) -> int:
    """Return the unique open PR number for *branch*.

    Args:
        repository: ``owner/name`` repository slug.
        branch: In-repository branch name.
        attempts: Maximum API polls when Renovate has not created the PR yet.
        delay_seconds: Seconds between zero-result API polls.

    Raises:
        RuntimeError: If the API fails or the branch has zero/multiple PRs.
        ValueError: If the retry configuration is invalid.

    Returns:
        The unique open pull-request number.
    """
    owner, _, _ = repository.partition("/")
    if not owner or not branch.startswith("renovate/"):
        raise RuntimeError(f"not an in-repository Renovate branch: {branch!r}")
    if attempts < 1:
        raise ValueError("attempts must be positive")
    if delay_seconds < 0:
        raise ValueError("delay_seconds must be non-negative")
    query = f"head={owner}:{branch}&base=main&state=open&per_page=100"
    for attempt in range(attempts):
        payload = _gh_json(f"repos/{repository}/pulls?{query}")
        if not isinstance(payload, list):
            raise RuntimeError("GitHub returned a non-list pull-request response")
        numbers: list[int] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            number = item.get("number")
            if isinstance(number, int):
                numbers.append(number)
        if len(numbers) == 1:
            return numbers[0]
        if len(numbers) > 1:
            # Multiple matches indicate a broken branch/PR invariant; retrying
            # cannot make that safe.
            raise RuntimeError(
                f"expected one open PR for {branch!r}, found {len(numbers)}",
            )
        if attempt + 1 < attempts:
            time.sleep(delay_seconds)
    raise RuntimeError(f"expected one open PR for {branch!r}, found 0")


def is_consumer_only_pr(*, repository: str, pr_number: int) -> bool:
    """Return whether the PR's own diff only changes consumer image pins.

    The push that triggers the candidate workflow can include ``main``'s own
    tool-version changes after a Renovate rebase. The PR's file list is
    computed against its merge base, so it shows what the PR itself changes.

    Any doubt means "build": an API error, an empty list, an unusable file
    record, or a list whose record count disagrees with the PR's
    ``changed_files`` count (a truncated lookup) never classifies a PR as
    consumer-only. The count is compared per file record, because a rename is
    one record that touches two paths.

    Args:
        repository: ``owner/name`` repository slug.
        pr_number: Open Renovate pull-request number.

    Returns:
        ``True`` only when the complete file list is consumer-only.
    """
    try:
        listing = pull_request_file_list(
            repository=repository,
            pr_number=pr_number,
            gh_json=_gh_json,
        )
        if not is_consumer_only(listing.paths):
            return False
        pr = _gh_json(f"repos/{repository}/pulls/{pr_number}")
    except (RuntimeError, ValueError) as exc:
        print(
            f"PR #{pr_number} file lookup failed; building a candidate: {exc}",
            file=sys.stderr,
        )
        return False
    changed_files = pr.get("changed_files") if isinstance(pr, dict) else None
    if type(changed_files) is not int or changed_files != listing.record_count:
        print(
            f"PR #{pr_number} file list is incomplete; building a candidate",
            file=sys.stderr,
        )
        return False
    return True


def main() -> int:
    """Resolve and export the candidate tag and consumer-only classification."""
    try:
        repository = os.environ["GITHUB_REPOSITORY"]
        branch = os.environ["GITHUB_REF_NAME"]
        sha = os.environ["GITHUB_SHA"]
        attempts = int(os.environ.get("RENOVATE_PR_ATTEMPTS", DEFAULT_ATTEMPTS))
        delay_seconds = int(
            os.environ.get("RENOVATE_PR_DELAY_SECONDS", DEFAULT_DELAY_SECONDS),
        )
        number = resolve_pr(
            repository=repository,
            branch=branch,
            attempts=attempts,
            delay_seconds=delay_seconds,
        )
    except (KeyError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    consumer_only = is_consumer_only_pr(repository=repository, pr_number=number)
    short_sha = sha[:12]
    tag = f"tools-candidate-pr{number}-{short_sha}"
    print(f"Resolved Renovate PR #{number}; candidate tag: {tag}")
    if consumer_only:
        print("PR only changes consumer image pins; skipping the candidate build")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as output_file:
            output_file.write(f"pr-number={number}\n")
            output_file.write(f"candidate-tag={tag}\n")
            output_file.write(
                f"consumer-only={'true' if consumer_only else 'false'}\n",
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
