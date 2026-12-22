"""A symlink never moves Trivy's scan or working directory out of the project."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.tools.trivy.definition import TrivyPlugin
from lintro.tools.trivy.workspace import find_run_dir, resolve_scan_root

from .conftest import FIXTURES, RunTrivy


@pytest.fixture
def layout(tmp_path: Path) -> tuple[Path, Path]:
    """Build a git project and an outside directory with its own Trivy policy.

    Args:
        tmp_path: Temporary directory.

    Returns:
        The project root and the outside directory, both resolved.
    """
    root = tmp_path.resolve()
    project = root / "project"
    (project / ".git").mkdir(parents=True)
    (project / "src").mkdir()
    outside = root / "outside"
    outside.mkdir()
    (outside / "trivy.yaml").write_text("scan:\n  scanners: [secret]\n")
    (outside / ".trivyignore").write_text("CVE-2019-14234\n")
    (outside / "secret.txt").write_text("x\n")
    return project, outside


def test_symlinked_dir_outside_the_project_stays_in_the_project(
    layout: tuple[Path, Path],
) -> None:
    """``link -> /outside`` scans the project, not the outside directory.

    Args:
        layout: Project and outside directory.
    """
    project, outside = layout
    (project / "link").symlink_to(outside, target_is_directory=True)

    scan_root = resolve_scan_root([str(project / "link")], cwd=str(project))

    assert_that(scan_root).is_equal_to(project)
    assert_that(find_run_dir(scan_root)).is_equal_to(project)


def test_relative_symlink_input_stays_in_the_project(
    layout: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A relative ``link`` given from the project root stays inside it.

    Args:
        layout: Project and outside directory.
        monkeypatch: Changes the working directory.
    """
    project, outside = layout
    (project / "link").symlink_to(outside, target_is_directory=True)
    monkeypatch.chdir(project)

    assert_that(resolve_scan_root(["link"])).is_equal_to(project)


def test_symlinked_file_outside_the_project_scans_its_directory(
    layout: tuple[Path, Path],
) -> None:
    """A symlinked file pointing outside scans the directory holding the link.

    Args:
        layout: Project and outside directory.
    """
    project, outside = layout
    link = project / "src" / "leak.txt"
    link.symlink_to(outside / "secret.txt")

    scan_root = resolve_scan_root([str(link)], cwd=str(project))

    assert_that(scan_root).is_equal_to(project / "src")


def test_symlink_does_not_pull_the_common_root_up(
    layout: tuple[Path, Path],
) -> None:
    """A symlink beside a real input never widens the scan past the project.

    Args:
        layout: Project and outside directory.
    """
    project, outside = layout
    (project / "src" / "link").symlink_to(outside, target_is_directory=True)

    scan_root = resolve_scan_root(
        [str(project / "src"), str(project / "src" / "link")],
        cwd=str(project),
    )

    assert_that(scan_root).is_equal_to(project / "src")


def test_symlink_within_the_project_is_followed(
    layout: tuple[Path, Path],
) -> None:
    """A symlink to another project directory scans its target.

    Args:
        layout: Project and outside directory.
    """
    project, _ = layout
    (project / "alias").symlink_to(project / "src", target_is_directory=True)

    scan_root = resolve_scan_root([str(project / "alias")], cwd=str(project))

    assert_that(scan_root).is_equal_to(project / "src")


def test_explicit_path_outside_the_project_is_scanned_as_given(
    layout: tuple[Path, Path],
) -> None:
    """A real directory named outside the project is the user's choice.

    Args:
        layout: Project and outside directory.
    """
    project, outside = layout

    scan_root = resolve_scan_root([str(outside)], cwd=str(project))

    assert_that(scan_root).is_equal_to(outside)


def test_run_dir_search_stops_at_the_project_root(tmp_path: Path) -> None:
    """A policy file above the git root is never Trivy's working directory.

    Args:
        tmp_path: Directory holding a stray policy above the project.
    """
    root = tmp_path.resolve()
    (root / "trivy.yaml").write_text("scan:\n  scanners: [vuln]\n")
    project = root / "project"
    (project / ".git").mkdir(parents=True)
    sub = project / "service"
    sub.mkdir()

    assert_that(find_run_dir(sub)).is_equal_to(sub)
    (project / ".trivyignore").write_text("CVE-2019-14234\n")
    assert_that(find_run_dir(sub)).is_equal_to(project)


def test_run_dir_without_a_project_root_is_the_scan_root(tmp_path: Path) -> None:
    """Outside any project only the scan root itself is considered.

    Args:
        tmp_path: Directory with no project marker.
    """
    root = tmp_path.resolve()
    (root / ".trivyignore").write_text("CVE-2019-14234\n")
    scan_root = root / "a" / "b"
    scan_root.mkdir(parents=True)

    assert_that(find_run_dir(scan_root)).is_equal_to(scan_root)


def test_check_never_scans_or_runs_outside_the_project(
    run_trivy: RunTrivy,
    layout: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End to end: ``lintro chk link`` keeps Trivy's target and cwd inside.

    Args:
        run_trivy: Runs the plugin with a canned process.
        layout: Project and outside directory.
        monkeypatch: Changes the working directory.
    """
    project, outside = layout
    (project / "link").symlink_to(outside, target_is_directory=True)
    monkeypatch.chdir(project)

    _, cmd, cwd = run_trivy(
        stdout=(FIXTURES / "empty_report.json").read_text(),
        paths=["link"],
    )

    assert_that(cmd[-1]).is_equal_to(str(project))
    assert_that(cwd).is_equal_to(str(project))
    assert_that(os.path.commonpath([cmd[-1], str(outside)])).is_not_equal_to(
        str(outside),
    )


def test_static_scan_root_delegates(layout: tuple[Path, Path]) -> None:
    """The plugin's scan-root helper uses the contained resolution.

    Args:
        layout: Project and outside directory.
    """
    project, _ = layout

    assert_that(TrivyPlugin._resolve_scan_root([str(project / "src")])).is_equal_to(
        project / "src",
    )
