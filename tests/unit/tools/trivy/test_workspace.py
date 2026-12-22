"""Trivy scans only what was asked for, and never leaves the project."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.models.core.subprocess_result import SubprocessResult
from lintro.tools.trivy.definition import TrivyPlugin
from lintro.tools.trivy.workspace import (
    ScanScopeError,
    find_run_dir,
    resolve_scan_roots,
)

from .conftest import FIXTURES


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


@pytest.fixture
def aliased(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Build Astra's layout: ``alias -> project`` and ``project/out -> ../external``.

    Args:
        tmp_path: Temporary directory.

    Returns:
        The real project, the alias to it and the external directory.
    """
    root = tmp_path.resolve()
    project = root / "project"
    (project / ".git").mkdir(parents=True)
    (project / "src").mkdir()
    external = root / "external"
    external.mkdir()
    (root / "alias").symlink_to(project, target_is_directory=True)
    (project / "out").symlink_to(Path("..") / "external", target_is_directory=True)
    return project, root / "alias", external


def test_absolute_path_through_an_aliased_checkout_is_refused(
    aliased: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``cd alias; lintro chk "$PWD/out"`` refuses rather than scan external.

    Real chdir, and no ``cwd`` passed to the helper, as in the CLI.

    Args:
        aliased: Project, alias and external directory.
        monkeypatch: Changes the working directory.
    """
    _, alias, _ = aliased
    monkeypatch.chdir(alias)

    with pytest.raises(ScanScopeError, match="leads outside the project"):
        resolve_scan_roots([str(alias / "out")])


def test_adding_src_never_widens_to_the_common_parent(
    aliased: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``src`` beside the escaping ``$PWD/out`` is still refused as a whole.

    Args:
        aliased: Project, alias and external directory.
        monkeypatch: Changes the working directory.
    """
    _, alias, _ = aliased
    monkeypatch.chdir(alias)

    with pytest.raises(ScanScopeError):
        resolve_scan_roots(["src", str(alias / "out")])


def test_symlink_to_filesystem_root_is_refused(
    aliased: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``out -> /`` never makes ``/`` the scan root.

    Args:
        aliased: Project, alias and external directory.
        monkeypatch: Changes the working directory.
    """
    project, alias, _ = aliased
    (project / "out").unlink()
    (project / "out").symlink_to("/", target_is_directory=True)
    monkeypatch.chdir(alias)

    for given in ("out", str(alias / "out"), str(project / "out")):
        with pytest.raises(ScanScopeError):
            resolve_scan_roots([given])


def test_project_reached_through_a_symlink_is_the_same_project(
    aliased: tuple[Path, Path, Path],
) -> None:
    """A cwd written through a symlink (like macOS ``/var``) keeps its project.

    Args:
        aliased: Project, alias and external directory.
    """
    project, alias, _ = aliased

    roots = resolve_scan_roots(
        ["src", str(alias / "src"), str(project / "src")],
        cwd=str(alias),
    )

    assert_that(roots).is_equal_to([project / "src"])


def test_relative_and_absolute_inputs_are_scanned_separately(
    layout: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``src`` and ``/abs/project/docs`` are two scans, not the project root.

    Args:
        layout: Project and outside directory.
        monkeypatch: Changes the working directory.
    """
    project, _ = layout
    (project / "docs").mkdir()
    (project / "src" / "pkg").mkdir()
    monkeypatch.chdir(project)

    roots = resolve_scan_roots(["src", str(project / "docs"), "src/pkg"])

    assert_that(roots).is_equal_to([project / "docs", project / "src"])


def test_files_in_one_directory_are_one_scan(layout: tuple[Path, Path]) -> None:
    """Two changed files in one directory scan that directory once.

    Args:
        layout: Project and outside directory.
    """
    project, _ = layout
    for name in ("a.py", "b.py"):
        (project / name).write_text("x = 1\n")
    (project / "src" / "c.py").write_text("x = 1\n")

    roots = resolve_scan_roots(["a.py", "b.py", "src/c.py"], cwd=str(project))

    assert_that(roots).is_equal_to([project])


@pytest.mark.parametrize("form", ["absolute", "relative"])
def test_symlinked_dir_outside_the_project_is_refused(
    layout: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    form: str,
) -> None:
    """``link -> /outside`` is refused, absolute or relative.

    Args:
        layout: Project and outside directory.
        monkeypatch: Changes the working directory.
        form: How the input is written.
    """
    project, outside = layout
    (project / "link").symlink_to(outside, target_is_directory=True)
    monkeypatch.chdir(project)
    given = str(project / "link") if form == "absolute" else "link"

    with pytest.raises(ScanScopeError, match=str(outside)):
        resolve_scan_roots([given])


def test_symlinked_file_outside_the_project_is_refused(
    layout: tuple[Path, Path],
) -> None:
    """A file link pointing outside is refused, not widened to its directory.

    Args:
        layout: Project and outside directory.
    """
    project, outside = layout
    link = project / "src" / "leak.txt"
    link.symlink_to(outside / "secret.txt")

    with pytest.raises(ScanScopeError):
        resolve_scan_roots([str(link)], cwd=str(project))


def test_symlink_chain_is_judged_by_its_final_target(
    layout: tuple[Path, Path],
) -> None:
    """``a -> b -> outside`` is refused; ``c -> d -> src`` scans ``src``.

    Args:
        layout: Project and outside directory.
    """
    project, outside = layout
    (project / "b").symlink_to(outside, target_is_directory=True)
    (project / "a").symlink_to(project / "b", target_is_directory=True)
    (project / "d").symlink_to(project / "src", target_is_directory=True)
    (project / "c").symlink_to(project / "d", target_is_directory=True)

    with pytest.raises(ScanScopeError):
        resolve_scan_roots(["a"], cwd=str(project))
    assert_that(resolve_scan_roots(["c"], cwd=str(project))).is_equal_to(
        [project / "src"],
    )


@pytest.mark.parametrize(
    ("target", "message"),
    [("missing", "dangling symlink"), (None, "does not exist")],
    ids=["dangling", "missing"],
)
def test_dangling_or_missing_input_is_refused(
    layout: tuple[Path, Path],
    target: str | None,
    message: str,
) -> None:
    """A dangling link or missing path is refused, not widened to its parent.

    Args:
        layout: Project and outside directory.
        target: Link target, or None for no link at all.
        message: Expected refusal text.
    """
    project, _ = layout
    if target is not None:
        (project / "src" / "gone").symlink_to(project / target)

    with pytest.raises(ScanScopeError, match=message):
        resolve_scan_roots(["src/gone"], cwd=str(project))


def test_symlink_within_the_project_is_followed(
    layout: tuple[Path, Path],
) -> None:
    """A symlink to another project directory scans its target.

    Args:
        layout: Project and outside directory.
    """
    project, _ = layout
    (project / "alias").symlink_to(project / "src", target_is_directory=True)

    roots = resolve_scan_roots([str(project / "alias")], cwd=str(project))

    assert_that(roots).is_equal_to([project / "src"])


def test_explicit_path_outside_the_project_is_scanned_as_given(
    layout: tuple[Path, Path],
) -> None:
    """A real directory named directly, not through the project, is scanned.

    Args:
        layout: Project and outside directory.
    """
    project, outside = layout

    roots = resolve_scan_roots([str(outside)], cwd=str(project))

    assert_that(roots).is_equal_to([outside])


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


def test_check_refuses_an_escaping_input_without_running_trivy(
    trivy_plugin: TrivyPlugin,
    aliased: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End to end: an escaping input is an incomplete run and Trivy never starts.

    Args:
        trivy_plugin: Plugin under test.
        aliased: Project, alias and external directory.
        monkeypatch: Changes the working directory.
    """
    _, alias, _ = aliased
    monkeypatch.chdir(alias)

    with patch.object(trivy_plugin, "_run_subprocess_result") as mocked:
        result = trivy_plugin.check(["src", str(alias / "out")], {})

    mocked.assert_not_called()
    assert_that(result.success).is_false()
    assert_that(result.output or "").contains("leads outside the project")


def test_check_scans_each_root_once_and_merges(
    trivy_plugin: TrivyPlugin,
    layout: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``src`` and ``docs`` are two Trivy runs, both beside the project policy.

    Args:
        trivy_plugin: Plugin under test.
        layout: Project and outside directory.
        monkeypatch: Changes the working directory.
    """
    project, _ = layout
    (project / "docs").mkdir()
    (project / ".trivyignore").write_text("CVE-2019-14234\n")
    monkeypatch.chdir(project)
    proc = SubprocessResult(
        returncode=0,
        stdout=(FIXTURES / "empty_report.json").read_text(),
        stderr="",
        output="",
    )

    with patch.object(
        trivy_plugin,
        "_run_subprocess_result",
        return_value=proc,
    ) as mocked:
        result = trivy_plugin.check(["src", "docs"], {})

    targets = [call.args[0][-1] for call in mocked.call_args_list]
    assert_that(targets).is_equal_to([str(project / "docs"), str(project / "src")])
    for call in mocked.call_args_list:
        assert_that(call.kwargs["cwd"]).is_equal_to(str(project))
    assert_that(result.success).is_true()


def test_static_scan_roots_delegates(layout: tuple[Path, Path]) -> None:
    """The plugin's scan-root helper uses the contained resolution.

    Args:
        layout: Project and outside directory.
    """
    project, _ = layout

    assert_that(TrivyPlugin._resolve_scan_roots([str(project / "src")])).is_equal_to(
        [project / "src"],
    )
