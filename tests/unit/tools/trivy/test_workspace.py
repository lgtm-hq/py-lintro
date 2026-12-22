"""Trivy scans only what was asked for, and no input may hold a symlink."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.models.core.subprocess_result import SubprocessResult
from lintro.tools.trivy import definition as trivy_definition
from lintro.tools.trivy import workspace
from lintro.tools.trivy.definition import TrivyPlugin
from lintro.tools.trivy.workspace import (
    ScanScopeError,
    find_run_dir,
    plan_scan_roots,
    resolve_scan_roots,
)

from .conftest import FIXTURES, Launch, record_launch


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


@pytest.mark.parametrize("logical_dir", ["alias", "project", "unset"])
def test_absolute_path_through_an_aliased_checkout_is_refused(
    aliased: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    logical_dir: str,
) -> None:
    """``cd alias; lintro chk "$PWD/out"`` refuses at ``alias``, whatever PWD.

    Real chdir, and no ``cwd`` passed to the helper, as in the CLI. An
    absolute input is walked from ``/`` as typed, so ``alias`` itself is
    the refused link; ``$PWD`` is never read.

    Args:
        aliased: Project, alias and external directory.
        monkeypatch: Changes the working directory and ``$PWD``.
        logical_dir: What ``$PWD`` holds.
    """
    project, alias, _ = aliased
    monkeypatch.chdir(alias)
    if logical_dir == "unset":
        monkeypatch.delenv("PWD", raising=False)
    else:
        monkeypatch.setenv("PWD", str(alias if logical_dir == "alias" else project))

    with pytest.raises(ScanScopeError, match=f"symlink {alias} "):
        resolve_scan_roots([str(alias / "out")])


def test_symlinked_checkout_works_for_relative_inputs_only(
    aliased: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In a checkout reached through ``alias``, ``src`` is scanned.

    ``alias/src`` typed as an absolute path is refused with the message
    asking for the real path, even when ``$PWD`` is ``alias``.

    Args:
        aliased: Project, alias and external directory.
        monkeypatch: Changes the working directory and ``$PWD``.
    """
    project, alias, _ = aliased
    monkeypatch.chdir(alias)
    monkeypatch.setenv("PWD", str(alias))

    assert_that(resolve_scan_roots(["src", "./src/."])).is_equal_to(
        [project / "src"],
    )
    with pytest.raises(ScanScopeError, match="pass the real path instead"):
        resolve_scan_roots([str(alias / "src")])


@pytest.mark.parametrize(
    "logical_dir",
    ["{b}/pivot/..", "{b}/pivot", "{b}", "/", "relative/dir", "{b}/missing"],
)
def test_crafted_or_stale_pwd_has_no_effect(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    logical_dir: str,
) -> None:
    """Astra's Round 7 P1: ``PWD=$B/pivot/..`` never redirects ``$B/clean``.

    From ``B/project``, with ``B/pivot -> B/project/src`` and both
    ``B/clean`` and ``B/project/clean`` present, the absolute input
    ``B/clean`` is scanned whatever ``$PWD`` holds, and relative ``clean``
    is always ``B/project/clean``.

    Args:
        tmp_path: Temporary directory (``B``).
        monkeypatch: Changes the working directory and ``$PWD``.
        logical_dir: The crafted ``$PWD``, with ``{b}`` for ``B``.
    """
    b = tmp_path.resolve()
    project = b / "project"
    (project / ".git").mkdir(parents=True)
    (project / "src").mkdir()
    (project / "clean").mkdir()
    (b / "clean").mkdir()
    (b / "pivot").symlink_to(project / "src", target_is_directory=True)
    monkeypatch.chdir(project)
    monkeypatch.setenv("PWD", logical_dir.format(b=b))

    assert_that(resolve_scan_roots([str(b / "clean")])).is_equal_to([b / "clean"])
    assert_that(resolve_scan_roots(["clean"])).is_equal_to([project / "clean"])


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

    Relative and real absolute inputs work; the symlinked absolute spelling
    of the same directory is refused.

    Args:
        aliased: Project, alias and external directory.
    """
    project, alias, _ = aliased

    roots = resolve_scan_roots(["src", str(project / "src")], cwd=str(alias))

    assert_that(roots).is_equal_to([project / "src"])
    with pytest.raises(ScanScopeError, match=f"symlink {alias} "):
        resolve_scan_roots([str(alias / "src")], cwd=str(alias))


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

    with pytest.raises(ScanScopeError, match=f"-> {outside}"):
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


def test_symlink_chain_is_refused_wherever_it_leads(
    layout: tuple[Path, Path],
) -> None:
    """``a -> b -> outside`` and ``c -> d -> src`` are both refused.

    Args:
        layout: Project and outside directory.
    """
    project, outside = layout
    (project / "b").symlink_to(outside, target_is_directory=True)
    (project / "a").symlink_to(project / "b", target_is_directory=True)
    (project / "d").symlink_to(project / "src", target_is_directory=True)
    (project / "c").symlink_to(project / "d", target_is_directory=True)

    for given in ("a", "c"):
        with pytest.raises(ScanScopeError, match="goes through the symlink"):
            resolve_scan_roots([given], cwd=str(project))


@pytest.mark.parametrize(
    ("target", "message"),
    [("missing", "goes through the symlink"), (None, "does not exist")],
    ids=["dangling", "missing"],
)
def test_dangling_or_missing_input_is_refused(
    layout: tuple[Path, Path],
    target: str | None,
    message: str,
) -> None:
    """A dangling link or missing path is refused, not widened to its parent.

    A dangling link is refused as a symlink, before its target is looked at.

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


@pytest.mark.parametrize("form", ["absolute", "relative", "file"])
def test_symlink_within_the_project_is_refused_with_the_real_path(
    layout: tuple[Path, Path],
    form: str,
) -> None:
    """``alias -> src`` is refused, and the message names ``src`` to pass.

    Args:
        layout: Project and outside directory.
        form: How the input is written.
    """
    project, _ = layout
    (project / "src" / "a.py").write_text("x = 1\n")
    (project / "alias").symlink_to(project / "src", target_is_directory=True)
    given = {
        "absolute": str(project / "alias"),
        "relative": "alias",
        "file": "alias/a.py",
    }[form]

    with pytest.raises(ScanScopeError) as raised:
        resolve_scan_roots([given], cwd=str(project))

    assert_that(str(raised.value)).contains(
        f"goes through the symlink {project / 'alias'} (-> {project / 'src'})",
        "pass the real path instead",
    )


@pytest.mark.parametrize("form", ["absolute", "relative"])
def test_parent_segment_after_an_escaping_link_is_refused(
    layout: tuple[Path, Path],
    form: str,
) -> None:
    """Astra's Round 6 P1: ``out/..`` with ``out -> outside/child`` is refused.

    The OS would read ``out/..`` as ``outside``; a lexical reading would be
    the project. Neither is scanned: ``out`` is a symlink component.

    Args:
        layout: Project and outside directory.
        form: How the input is written.
    """
    project, outside = layout
    (outside / "child").mkdir()
    (project / "out").symlink_to(outside / "child", target_is_directory=True)
    given = str(project / "out" / "..") if form == "absolute" else "out/.."

    with pytest.raises(ScanScopeError, match=f"symlink {project / 'out'} "):
        resolve_scan_roots([given], cwd=str(project))


def test_parent_segments_without_links_are_collapsed(
    layout: tuple[Path, Path],
) -> None:
    """``./src/../docs`` scans ``docs``; ``src/..`` scans the project.

    Args:
        layout: Project and outside directory.
    """
    project, _ = layout
    (project / "docs").mkdir()

    assert_that(
        resolve_scan_roots(["./src/../docs"], cwd=str(project)),
    ).is_equal_to([project / "docs"])
    assert_that(resolve_scan_roots(["src/.."], cwd=str(project))).is_equal_to(
        [project],
    )


def test_parent_segment_climbing_out_names_an_outside_directory(
    layout: tuple[Path, Path],
) -> None:
    """``../outside`` is an explicit outside path and is scanned as given.

    Args:
        layout: Project and outside directory.
    """
    project, outside = layout

    roots = resolve_scan_roots(["../outside"], cwd=str(project))

    assert_that(roots).is_equal_to([outside])


def test_link_in_an_outside_path_is_refused(
    layout: tuple[Path, Path],
) -> None:
    """The rule holds outside the project too: ``/x/link`` is refused.

    Args:
        layout: Project and outside directory.
    """
    project, outside = layout
    (outside / "real").mkdir()
    (outside / "link").symlink_to(outside / "real", target_is_directory=True)

    with pytest.raises(ScanScopeError, match=f"symlink {outside / 'link'} "):
        resolve_scan_roots([str(outside / "link")], cwd=str(project))
    assert_that(
        resolve_scan_roots([str(outside / "real")], cwd=str(project)),
    ).is_equal_to([outside / "real"])


@pytest.mark.skipif(
    not (os.path.islink("/var") and os.lstat("/var").st_uid == 0),
    reason="/var is not a root-owned symlink here (macOS only)",
)
def test_system_var_link_is_resolved_once(tmp_path: Path) -> None:
    """On macOS ``/var/...`` reaches ``/private/var/...`` and is scanned.

    Args:
        tmp_path: Temporary directory under ``/private/var`` on macOS.
    """
    real = tmp_path.resolve()
    if not str(real).startswith("/private/var/"):
        pytest.skip("temporary directory is not under /private/var")
    (real / "docs").mkdir()
    spelled = str(real / "docs").removeprefix("/private")

    assert_that(resolve_scan_roots([spelled], cwd=str(real))).is_equal_to(
        [real / "docs"],
    )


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

    with patch.object(trivy_plugin, "_run_in_held_directory") as mocked:
        result = trivy_plugin.check(["src", str(alias / "out")], {})

    mocked.assert_not_called()
    assert_that(result.success).is_false()
    assert_that(result.output or "").contains("goes through the symlink")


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

    launches: list[Launch] = []
    with patch.object(
        trivy_plugin,
        "_run_in_held_directory",
        side_effect=record_launch(launches, lambda: proc),
    ) as mocked:
        result = trivy_plugin.check(["src", "docs"], {})

    assert_that(mocked.call_count).is_equal_to(2)
    # Both run in the project, where the ignore file is, as by hand.
    assert_that([launch.cmd[-1] for launch in launches]).is_equal_to(
        ["./docs", "./src"],
    )
    assert_that([launch.cwd for launch in launches]).is_equal_to(
        [str(project), str(project)],
    )
    for launch in launches:
        assert_that(launch.cmd).does_not_contain("--ignorefile")
        assert_that(launch.cmd).does_not_contain("--config")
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


# --- Round 8: types come from the walk; a change during planning refuses ---


def _replace_after_walk(
    action: Callable[[], None],
) -> Callable[..., object]:
    """Return a ``walk_input`` that runs ``action`` once the walk is done.

    Args:
        action: What happens to the tree right after the walk.

    Returns:
        The wrapped walk.
    """
    real_walk = workspace.walk_input

    def _walk(*args: object, **kwargs: object) -> object:
        walked = real_walk(*args, **kwargs)  # type: ignore[arg-type]
        action()
        return walked

    return _walk


@pytest.mark.parametrize("change", ["file-link", "rename", "new-directory"])
def test_input_changed_after_the_walk_is_never_widened(
    trivy_plugin: TrivyPlugin,
    layout: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """Astra's Round 7 P1: ``src`` replaced after the walk scans nothing.

    ``src`` is renamed away right after its walk and, in turn, replaced by a
    symlink to an outside file, left missing, or replaced by a new
    directory. The run is incomplete, Trivy never starts, no ignore file is
    read, and the project (``src``'s parent) is never scanned.

    Args:
        trivy_plugin: Plugin under test.
        layout: Project and outside directory.
        monkeypatch: Changes the working directory.
        change: What replaces ``src``.
    """
    project, outside = layout
    (project / ".trivyignore").write_text("CVE-2019-14234\n")
    (outside / "settings.ini").write_text("x\n")
    src = project / "src"
    monkeypatch.chdir(project)

    def _swap() -> None:
        src.rename(project / "src-moved")
        if change == "file-link":
            src.symlink_to(outside / "settings.ini")
        elif change == "new-directory":
            src.mkdir()

    with (
        patch.object(workspace, "walk_input", side_effect=_replace_after_walk(_swap)),
        patch.object(trivy_plugin, "_run_in_held_directory") as mocked,
        patch.object(workspace, "_plan_policy") as read,
    ):
        result = trivy_plugin.check(["src"], {})

    mocked.assert_not_called()
    read.assert_not_called()
    assert_that(result.execution_failed).is_true()
    assert_that(result.output).contains(f"{src} changed while it was checked")


def test_final_regular_file_scans_its_directory(
    layout: tuple[Path, Path],
) -> None:
    """A regular file input scans the directory the walk found it in.

    Args:
        layout: Project and outside directory.
    """
    project, _ = layout
    (project / "src" / "a.py").write_text("x = 1\n")

    (root,) = plan_scan_roots(["src/a.py"], cwd=str(project))

    assert_that(root.real).is_equal_to(project / "src")
    assert_that(root.identity).is_equal_to(
        (os.lstat(project / "src").st_dev, os.lstat(project / "src").st_ino),
    )


@pytest.mark.parametrize("given", ["src/a.py/", "src/a.py/.", "src/a.py/../src"])
def test_file_used_as_a_directory_is_refused(
    layout: tuple[Path, Path],
    given: str,
) -> None:
    """A regular file followed by more of the input is refused.

    Args:
        layout: Project and outside directory.
        given: Input naming ``a.py`` as a directory.
    """
    project, _ = layout
    (project / "src" / "a.py").write_text("x = 1\n")

    with pytest.raises(ScanScopeError, match="which is not a directory"):
        resolve_scan_roots([given], cwd=str(project))


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes here")
def test_special_file_is_refused(layout: tuple[Path, Path]) -> None:
    """A named pipe is neither a directory nor a regular file: refused.

    Args:
        layout: Project and outside directory.
    """
    project, _ = layout
    os.mkfifo(project / "src" / "pipe")

    with pytest.raises(ScanScopeError, match="neither a directory nor a regular"):
        resolve_scan_roots(["src/pipe"], cwd=str(project))


def test_refused_run_starts_no_trivy_process(
    layout: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Astra's Round 7 P3: a refused input starts not even ``trivy --version``.

    Args:
        layout: Project and outside directory.
        monkeypatch: Changes the working directory.
    """
    project, outside = layout
    (project / "out").symlink_to(outside, target_is_directory=True)
    monkeypatch.chdir(project)
    plugin = TrivyPlugin()

    with (
        patch.object(trivy_definition, "verify_tool_version") as version,
        patch.object(plugin, "_run_in_held_directory") as mocked,
    ):
        result = plugin.check(["src", "out/.."], {})

    version.assert_not_called()
    mocked.assert_not_called()
    assert_that(result.execution_failed).is_true()
