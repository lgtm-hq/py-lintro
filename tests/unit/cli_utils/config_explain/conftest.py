"""Fixtures for ``lintro config explain`` tests (#3677).

A real ``lintro check`` run is captured where its plugin spawns the tool,
``BaseToolPlugin._run_subprocess_result``: the argv recorded there is the one
the plugin's own builder produced for the run, not a reconstruction.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from lintro.config.config_loader import clear_config_cache
from lintro.models.core.subprocess_result import SubprocessResult
from lintro.plugins.base import BaseToolPlugin
from lintro.utils.config import clear_pyproject_cache
from tests.unit.cli_utils.config_explain._helpers import REPO_ROOT, Spawned

# Output each tool prints for a clean run, so the run reaches every command.
_CLEAN_OUTPUT = {
    "ruff": "[]",
    "semgrep": json.dumps({"results": [], "errors": [], "paths": {"scanned": []}}),
}


@pytest.fixture
def no_version_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let plugins run without the tool's version probe.

    Args:
        monkeypatch: Replaces the gate for the test.
    """
    monkeypatch.setattr(
        "lintro.plugins.execution_preparation.verify_tool_version",
        lambda *_args, **_kwargs: None,
    )


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> Spawned:
    """Record the commands plugins spawn instead of running them.

    Args:
        monkeypatch: Replaces the plugin subprocess entry point.

    Returns:
        The recorder.
    """
    recorder = Spawned()

    def _record(
        self: BaseToolPlugin,
        cmd: list[str],
        timeout: float | None = None,
        cwd: str | None = None,
        *_args: Any,
        **_kwargs: Any,
    ) -> SubprocessResult:
        del timeout
        name = self.definition.name
        recorder.calls.append((name, tuple(cmd), cwd))
        out = _CLEAN_OUTPUT.get(name, "")
        return SubprocessResult(returncode=0, stdout=out, stderr="", output=out)

    monkeypatch.setattr(BaseToolPlugin, "_run_subprocess_result", _record)
    return recorder


@pytest.fixture
def project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Callable[..., Path]]:
    """Return a writer for an isolated fixture project.

    Args:
        tmp_path: Temporary directory.
        monkeypatch: Isolates the working directory and environment.

    Yields:
        Callable[..., Path]: A writer taking ``files`` (relative path to
        text) that returns the project root, already the working directory.
    """
    root = (tmp_path / "project").resolve()
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.delenv("SEMGREP_RULES", raising=False)

    def _write(files: dict[str, str]) -> Path:
        for name, text in files.items():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        clear_config_cache()
        clear_pyproject_cache()
        return root

    yield _write
    clear_config_cache()
    clear_pyproject_cache()


@pytest.fixture
def in_repo(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Run from this repository's root, with its own configuration.

    Args:
        monkeypatch: Isolates the working directory and environment.

    Yields:
        Path: The repository root.
    """
    monkeypatch.chdir(REPO_ROOT)
    monkeypatch.delenv("SEMGREP_RULES", raising=False)
    clear_config_cache()
    clear_pyproject_cache()
    yield REPO_ROOT
    clear_config_cache()
    clear_pyproject_cache()
