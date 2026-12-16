"""Fixtures: a running fake GitHub API and a runner-like sandbox."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.unit.review_action.harness import (
    FakeGitHub,
    Sandbox,
    make_sandbox,
    serve,
    sha,
)


@pytest.fixture
def api() -> Iterator[FakeGitHub]:
    """Serve a fake API holding pull request 7 at a known head.

    Yields:
        FakeGitHub: The API state.
    """
    yield from serve(FakeGitHub(head_sha=sha("head")))


@pytest.fixture
def box(tmp_path: Path, api: FakeGitHub) -> Sandbox:
    """Lay out an action repository, empty workspace and fake tools.

    Args:
        tmp_path: Per-test directory.
        api: Running fake API.

    Returns:
        The sandbox.
    """
    return make_sandbox(tmp_path, api)
