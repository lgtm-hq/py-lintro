"""Integration tests for TrivyPlugin against the real trivy binary."""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404 - runs lintro's own CLI; shell=False
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from assertpy import assert_that

from lintro.tools.trivy import workspace
from tests.integration._tools import require_tool

from .conftest import CLEAN_SAMPLE, FAKE_GITHUB_TOKEN, local_vulnerability_db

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


@pytest.mark.usefixtures("offline_trivy")
@pytest.mark.parametrize("logical_dir", ["ordinary", "crafted"])
def test_crafted_pwd_does_not_redirect_an_absolute_input(
    tmp_path: Path,
    logical_dir: str,
) -> None:
    """Astra's Round 7 P1 repro through the real CLI and real Trivy.

    From ``B/project``, ``env PWD="$B/pivot/.." lintro chk --tools trivy
    "$B/clean"`` (with ``B/pivot -> B/project/src``) reports the same one
    finding in ``B/clean`` as an ordinary ``PWD``, never the empty
    ``B/project/clean``.

    Args:
        tmp_path: Temporary directory (``B``).
        logical_dir: Which ``PWD`` the command runs with.
    """
    b = tmp_path.resolve()
    project = b / "project"
    for directory in (project / "src", project / "clean", b / "clean"):
        directory.mkdir(parents=True)
    (b / "pivot").symlink_to(project / "src", target_is_directory=True)
    for directory in (project, b / "clean"):
        (directory / "trivy.yaml").write_text("scan:\n  scanners: [secret]\n")
    (b / "clean" / "settings.ini").write_text(
        f"[github]\ntoken = {FAKE_GITHUB_TOKEN}\n",
    )
    env = {
        **os.environ,
        "PWD": str(project if logical_dir == "ordinary" else b / "pivot"),
    }
    if logical_dir == "crafted":
        env["PWD"] += f"{os.sep}.."

    proc = subprocess.run(  # nosec B603 - fixed argv, shell=False
        [
            sys.executable,
            "-m",
            "lintro",
            "chk",
            "--tools",
            "trivy",
            str(b / "clean"),
            "--output-format",
            "json",
        ],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )

    report = json.loads(proc.stdout[proc.stdout.index("{") :])
    (result,) = report["results"]
    assert_that(proc.returncode).is_not_equal_to(0)
    assert_that(result["issues_count"]).is_equal_to(1)
    assert_that(result["issues"][0]["file"]).is_equal_to(
        str(b / "clean" / "settings.ini"),
    )


@pytest.mark.usefixtures("offline_trivy")
def test_input_replaced_after_the_walk_is_not_scanned(
    get_plugin: Callable[[str], BaseToolPlugin],
    secret_project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Astra's Round 7 wrapped rename, with real Trivy: nothing is scanned.

    ``src`` is renamed and replaced by a symlink to an outside file right
    after its walk. The run is incomplete with no finding, though the
    project around ``src`` holds a token.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        secret_project: Staged project with a token and a secret-only config.
        monkeypatch: Changes the working directory.
    """
    (secret_project / ".git").mkdir()
    src = secret_project / "src"
    src.mkdir()
    outside = secret_project.parent / "outside.ini"
    outside.write_text(f"token = {FAKE_GITHUB_TOKEN}\n")
    monkeypatch.chdir(secret_project)
    real_walk = workspace._walk_input

    def _walk(*args: Any, **kwargs: Any) -> Any:
        walked = real_walk(*args, **kwargs)
        src.rename(secret_project / "src-moved")
        src.symlink_to(outside)
        return walked

    monkeypatch.setattr(workspace, "_walk_input", _walk)

    result = get_plugin("trivy").check(["src"], {})

    assert_that(result.execution_failed).is_true()
    assert_that(result.issues).is_empty()
    assert_that(result.output).contains("changed while it was checked")
