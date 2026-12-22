"""Pytest configuration for Trivy integration tests.

Every test runs offline: Trivy's cache points at an empty temporary
directory, and scans that need no vulnerability database (secret-only) or
that must fail without one are chosen through a staged ``trivy.yaml``, the
same pass-through a user configures. Only the database-backed tests reuse a
local database, and they skip when there is none.
"""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404 - probes the local trivy; shell=False
from pathlib import Path

import pytest


def _find_project_root() -> Path:
    """Find project root by looking for pyproject.toml.

    Returns:
        Path to the project root directory.

    Raises:
        RuntimeError: If pyproject.toml is not found in any parent directory.
    """
    for parent in Path(__file__).resolve().parents:
        if (parent / "pyproject.toml").exists():
            return parent
    raise RuntimeError("pyproject.toml not found in parent directories")


TRIVY_SAMPLES = _find_project_root() / "test_samples" / "tools" / "security" / "trivy"
VIOLATION_SAMPLE = TRIVY_SAMPLES / "trivy_violations.txt"
CLEAN_SAMPLE = TRIVY_SAMPLES / "trivy_clean.txt"

#: A GitHub token shape Trivy's builtin ``github-pat`` rule matches, built at
#: run time so no token-shaped literal sits in the repository.
FAKE_GITHUB_TOKEN = "ghp" + "_" + "abcdefghijklmnopqrstuvwxyzABCDEF0123"


@pytest.fixture
def offline_trivy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point Trivy at an empty cache and turn off its network checks.

    Args:
        tmp_path: Temporary directory.
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The empty cache directory.
    """
    cache = tmp_path / "trivy-cache"
    cache.mkdir()
    monkeypatch.setenv("TRIVY_CACHE_DIR", str(cache))
    monkeypatch.setenv("TRIVY_SKIP_VERSION_CHECK", "true")
    monkeypatch.setenv("TRIVY_DISABLE_TELEMETRY", "true")
    return cache


@pytest.fixture
def secret_project(tmp_path: Path) -> Path:
    """Stage a project whose trivy.yaml runs the secret scanner only.

    Args:
        tmp_path: Temporary directory.

    Returns:
        The project directory.
    """
    project = tmp_path / "project"
    project.mkdir()
    (project / "trivy.yaml").write_text("scan:\n  scanners:\n    - secret\n")
    (project / "settings.ini").write_text(
        f"[github]\ntoken = {FAKE_GITHUB_TOKEN}\n",
    )
    return project


@pytest.fixture
def vuln_project(tmp_path: Path) -> Path:
    """Stage a project with a vulnerable requirements.txt.

    Args:
        tmp_path: Temporary directory.

    Returns:
        The project directory.
    """
    project = tmp_path / "vulnerable"
    project.mkdir()
    shutil.copy(VIOLATION_SAMPLE, project / "requirements.txt")
    return project


def local_vulnerability_db() -> Path | None:
    """Return the cache directory of a local Trivy database, if one exists.

    Returns:
        The cache directory, or None when trivy has no database.
    """
    trivy = shutil.which("trivy")
    if trivy is None:
        return None
    try:
        proc = subprocess.run(  # nosec B603 - fixed argv, shell=False
            [trivy, "--version", "--format", "json"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        info = json.loads(proc.stdout)
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return None
    if not isinstance(info, dict) or not info.get("VulnerabilityDB"):
        return None
    cache = subprocess.run(  # nosec B603 - fixed argv, shell=False
        [trivy, "fs", "--help"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    ).stdout
    for line in cache.splitlines():
        if "--cache-dir" in line and '(default "' in line:
            return Path(line.split('(default "', 1)[1].split('"', 1)[0])
    return None
