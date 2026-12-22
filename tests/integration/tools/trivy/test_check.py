"""Integration tests for TrivyPlugin against the real trivy binary."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from assertpy import assert_that

from tests.integration._tools import require_tool

from .conftest import CLEAN_SAMPLE, local_vulnerability_db

if TYPE_CHECKING:
    from lintro.plugins.base import BaseToolPlugin

pytestmark = require_tool("trivy")


def test_definition_matches_the_binary(
    get_plugin: Callable[[str], BaseToolPlugin],
) -> None:
    """The registered plugin is the opt-in trivy definition.

    Args:
        get_plugin: Fixture factory to get plugin instances.
    """
    plugin = get_plugin("trivy")

    assert_that(plugin.definition.name).is_equal_to("trivy")
    assert_that(plugin.definition.default_enabled).is_false()


@pytest.mark.usefixtures("offline_trivy")
def test_secret_scan_without_database_finds_secret(
    get_plugin: Callable[[str], BaseToolPlugin],
    secret_project: Path,
) -> None:
    """A secret-only trivy.yaml scans with no database and finds the token.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        secret_project: Staged project with a token and a secret-only config.
    """
    result = get_plugin("trivy").check([str(secret_project)], {})

    assert_that(result.execution_failed).is_false()
    assert_that(result.success).is_false()
    codes = {issue.rule_id for issue in result.issues}  # type: ignore[attr-defined]
    assert_that(codes).contains("github-pat")
    issue = result.issues[0]
    assert_that(issue.file).ends_with("settings.ini")
    assert_that(issue.line).is_equal_to(2)


@pytest.mark.usefixtures("offline_trivy")
def test_trivyignore_suppression_is_reported(
    get_plugin: Callable[[str], BaseToolPlugin],
    secret_project: Path,
) -> None:
    """A .trivyignore'd finding passes the check but is reported as suppressed.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        secret_project: Staged project with a token and a secret-only config.
    """
    (secret_project / ".trivyignore").write_text(
        "# Test fixture token, not a real credential.\ngithub-pat\nCVE-2000-0001\n",
    )

    result = get_plugin("trivy").check([str(secret_project)], {})

    assert_that(result.execution_failed).is_false()
    assert_that(result.success).is_true()
    rows = {row["id"]: row for row in result.metadata["suppressions"]}
    assert_that(rows["github-pat"]["status"]).is_equal_to("active")
    assert_that(rows["github-pat"]["source"]).is_equal_to(".trivyignore")
    assert_that(rows["github-pat"]["reason"]).contains("Test fixture token")
    assert_that(rows["CVE-2000-0001"]["status"]).is_equal_to("stale")


@pytest.mark.usefixtures("offline_trivy")
def test_missing_database_fails_closed(
    get_plugin: Callable[[str], BaseToolPlugin],
    vuln_project: Path,
) -> None:
    """With no database and updates off, the run is incomplete, never a pass.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        vuln_project: Staged project with a vulnerable requirements.txt.
    """
    (vuln_project / "trivy.yaml").write_text("db:\n  skip-update: true\n")

    result = get_plugin("trivy").check([str(vuln_project)], {})

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.issues_count).is_equal_to(0)
    assert_that(result.output).contains(
        "vulnerability database",
        "trivy fs --download-db-only",
    )


def _use_local_db(monkeypatch: pytest.MonkeyPatch) -> None:
    """Point Trivy at the local database without updating it, or skip.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    cache = local_vulnerability_db()
    if cache is None:
        pytest.skip("no local trivy vulnerability database (lintro never bundles one)")
    monkeypatch.setenv("TRIVY_CACHE_DIR", str(cache))
    monkeypatch.setenv("TRIVY_SKIP_DB_UPDATE", "true")
    monkeypatch.setenv("TRIVY_SKIP_VERSION_CHECK", "true")


def test_vulnerable_requirements_are_reported(
    get_plugin: Callable[[str], BaseToolPlugin],
    vuln_project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a local database, known-vulnerable pins are reported.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        vuln_project: Staged project with a vulnerable requirements.txt.
        monkeypatch: Pytest monkeypatch fixture.
    """
    _use_local_db(monkeypatch)
    (vuln_project / "trivy.yaml").write_text("scan:\n  scanners:\n    - vuln\n")

    result = get_plugin("trivy").check([str(vuln_project)], {})

    assert_that(result.execution_failed).is_false()
    assert_that(result.issues_count).is_greater_than(0)
    packages = {issue.package_name for issue in result.issues}  # type: ignore[attr-defined]
    assert_that(packages).contains("django")


def test_clean_requirements_pass(
    get_plugin: Callable[[str], BaseToolPlugin],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a local database, a clean requirements file passes.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        tmp_path: Temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    _use_local_db(monkeypatch)
    project = tmp_path / "clean"
    project.mkdir()
    shutil.copy(CLEAN_SAMPLE, project / "requirements.txt")
    (project / "trivy.yaml").write_text("scan:\n  scanners:\n    - vuln\n")

    result = get_plugin("trivy").check([str(project)], {})

    assert_that(result.execution_failed).is_false()
    assert_that(result.success).is_true()
