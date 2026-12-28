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
