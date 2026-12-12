"""Pytest configuration for commitlint plugin tests."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from unittest.mock import patch

import pytest

from lintro.tools.commitlint.definition import CommitlintPlugin
from tests.unit.tools.commitlint.stub_commitlint import (
    StubCommitlint,
    install_stub_commitlint,
    path_with,
)


@pytest.fixture
def commitlint_plugin() -> Generator[CommitlintPlugin, None, None]:
    """Provide a CommitlintPlugin instance with the version check mocked.

    Yields:
        CommitlintPlugin: A plugin instance whose version verification is
            bypassed so tests do not require the real binary.
    """
    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        yield CommitlintPlugin()


_PRESET = "export default { extends: ['@commitlint/config-conventional'] };\n"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Create a project directory with a commitlint config and no git repo.

    Args:
        tmp_path: Pytest temporary directory.

    Returns:
        The project directory.
    """
    root = tmp_path / "project"
    root.mkdir()
    (root / "commitlint.config.mjs").write_text(_PRESET, encoding="utf-8")
    return root


@pytest.fixture
def stub(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    no_local_node_install: None,
) -> StubCommitlint:
    """Put the stub ``commitlint`` alone on ``PATH``.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
        no_local_node_install: Keeps a checkout's node_modules out of reach.

    Returns:
        The installed stub.
    """
    installed = install_stub_commitlint(tmp_path / "bin")
    monkeypatch.setenv("PATH", path_with(installed.bin_dir))
    return installed
