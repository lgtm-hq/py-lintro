"""Files are compared by real path and shown under the names people used."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.parsers.base_issue import BaseIssue
from lintro.utils.issue_paths import (
    file_identity,
    remembering_real_paths,
    respell_findings,
    selected_path,
)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Create a project with a file, a link to it and a linked folder.

    Args:
        tmp_path: Directory for the project.

    Returns:
        The project root, without links in its own path.
    """
    root = tmp_path.resolve() / "project"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "a.py").write_text("", encoding="utf-8")
    (root / "link.py").symlink_to(root / "pkg" / "a.py")
    (root / "alias").symlink_to(root / "pkg", target_is_directory=True)
    return root


def _names(findings: list[BaseIssue]) -> list[str]:
    """List the file names of findings.

    Args:
        findings: Findings to read.

    Returns:
        Their file names, in order.
    """
    return [finding.file for finding in findings]


@pytest.mark.parametrize("name", ["pkg/a.py", "link.py", "alias/a.py"])
def test_every_name_of_a_file_has_one_identity(project: Path, name: str) -> None:
    """A link, a linked folder and the plain path are the same file.

    Args:
        project: The sample project.
        name: One of the file's names.
    """
    assert_that(file_identity(name, project)).is_equal_to(str(project / "pkg/a.py"))


def test_a_parent_step_leaves_the_linked_folder_from_its_target(project: Path) -> None:
    """``alias/../b.py`` is beside ``pkg``, the folder the link points to.

    Args:
        project: The sample project.
    """
    other = project.parent / "other"
    other.mkdir()
    (project / "out").symlink_to(other, target_is_directory=True)

    path = selected_path("out/../b.py", project)

    assert_that(path).is_equal_to(str(project.parent / "b.py"))


def test_a_finding_gets_back_the_name_the_first_report_used(project: Path) -> None:
    """A recheck from another folder names the target; people see the link.

    Args:
        project: The sample project.
    """
    findings = respell_findings(
        [BaseIssue(file="a.py", line=1)],
        cwd=str(project / "pkg"),
        known=[BaseIssue(file="link.py", line=1)],
        known_cwd=str(project),
    )

    assert_that(_names(findings)).is_equal_to(["link.py"])


def test_two_names_for_one_file_stay_two_findings(project: Path) -> None:
    """A file and its link were both checked, so both names are kept.

    Args:
        project: The sample project.
    """
    both = [BaseIssue(file="pkg/a.py", line=1), BaseIssue(file="link.py", line=1)]

    findings = respell_findings(
        both,
        cwd=str(project),
        known=both,
        known_cwd=str(project),
    )

    assert_that(_names(findings)).is_equal_to(["pkg/a.py", "link.py"])


def test_a_new_finding_from_another_folder_names_its_full_path(project: Path) -> None:
    """``new.py`` in ``pkg`` must not read as ``new.py`` in the project root.

    Args:
        project: The sample project.
    """
    findings = respell_findings(
        [BaseIssue(file="new.py", line=1)],
        cwd=str(project / "pkg"),
        known=[],
        known_cwd=str(project),
    )

    assert_that(_names(findings)).is_equal_to([str(project / "pkg/new.py")])


def test_each_path_is_resolved_once_inside_the_block_only(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Large reports repeat few files, and a later link change is still seen.

    Args:
        project: The sample project.
        monkeypatch: Counts how often a path is resolved.
    """
    calls: list[str] = []
    resolve = os.path.realpath

    def counting(path: str) -> str:
        """Record a resolved path.

        Args:
            path: Path to resolve.

        Returns:
            Its real path.
        """
        calls.append(path)
        return resolve(path)

    monkeypatch.setattr(os.path, "realpath", counting)
    with remembering_real_paths():
        for _ in range(3):
            file_identity("link.py", project)
    assert_that(calls).is_length(1)

    (project / "link.py").unlink()
    (project / "link.py").symlink_to(project / "pkg" / "b.py")

    assert_that(file_identity("link.py", project)).ends_with("b.py")
