"""Fixtures: a fake GitHub API and a runner-like layout without a checkout."""

from __future__ import annotations

import json
import os
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.unit.review_action.harness import (
    REPO_ROOT,
    REPOSITORY,
    FakeGitHub,
    Sandbox,
    serve,
    sha,
)


@pytest.fixture
def api() -> Iterator[FakeGitHub]:
    """Serve a fake API holding pull request 7.

    Yields:
        FakeGitHub: The API state.
    """
    yield from serve(FakeGitHub(head_sha=sha("head")))


@pytest.fixture
def box(tmp_path: Path, api: FakeGitHub) -> Sandbox:
    """Lay out the downloaded action, an empty workspace and a job environment.

    ``PATH`` holds this environment's lintro and Ruff, and no Docker.

    Args:
        tmp_path: Per-test directory.
        api: Running fake API.

    Returns:
        The sandbox.
    """
    sandbox = Sandbox(root=tmp_path, api=api)
    shutil.copytree(
        REPO_ROOT / "actions",
        sandbox.action_repo / "actions",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    for path in (sandbox.workspace, sandbox.runner_temp, tmp_path / "bin"):
        path.mkdir()
    scripts = Path(sys.executable).parent
    for name in ("lintro", "ruff"):
        (tmp_path / "bin" / name).symlink_to(scripts / name)
    (tmp_path / "bin" / "python3").symlink_to(sys.executable)
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"number": 7}}), encoding="utf-8")
    sandbox.env = {
        "PATH": f"{tmp_path / 'bin'}{os.pathsep}/usr/bin{os.pathsep}/bin",
        "HOME": str(tmp_path),
        "RUNNER_TEMP": str(sandbox.runner_temp),
        "GITHUB_WORKSPACE": str(sandbox.workspace),
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_EVENT_PATH": str(event),
        "GITHUB_RUN_ID": "4242",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_SHA": sha("head"),
        "GITHUB_API_URL": api.url,
        "GITHUB_GRAPHQL_URL": f"{api.url}/graphql",
    }
    return sandbox
