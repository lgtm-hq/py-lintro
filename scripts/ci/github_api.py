#!/usr/bin/env python3
"""Run authenticated GitHub CLI API requests for CI helper scripts."""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - fixed gh executable and flags


def gh_json(*args: str, timeout: float | None = None) -> object:
    """Run a fixed ``gh api`` command and decode its JSON response.

    Args:
        *args: Arguments passed through to ``gh api``.
        timeout: Seconds after which the call is killed; unlimited by default.

    Raises:
        RuntimeError: If the GitHub CLI exits unsuccessfully or times out.

    Returns:
        The decoded GitHub API response.
    """
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN", "")
    try:
        result = subprocess.run(  # nosec B603, B607 - gh argv, shell=False
            ["gh", "api", *args],
            check=False,
            capture_output=True,
            text=True,
            env={**os.environ, "GH_TOKEN": token},
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"gh api timed out after {timeout}s") from exc
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "gh api failed")
    if not result.stdout.strip():
        return None
    return json.loads(result.stdout)


def complete_history(pages: object, *, field: str) -> bool:
    """Check that the Actions listing accounts for every run or job exactly once.

    Args:
        pages: All response pages, including a single page for an empty result.
        field: Collection name in each response.

    Returns:
        Whether the pages agree on a total and contain that many distinct IDs.
    """
    if not isinstance(pages, list) or not pages or not isinstance(pages[0], dict):
        return False
    total = pages[0].get("total_count")
    seen: set[int] = set()
    for page in pages:
        if not isinstance(page, dict) or type(page.get("total_count")) is not int:
            return False
        rows = page.get(field)
        if page["total_count"] != total or not isinstance(rows, list):
            return False
        if not rows and len(pages) > 1:
            return False
        for row in rows:
            identity = row.get("id") if isinstance(row, dict) else None
            if type(identity) is not int or identity < 1 or identity in seen:
                return False
            seen.add(identity)
    return len(seen) == total
