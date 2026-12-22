"""Round 9 of #1159: Trivy scans the held directory, with real Trivy.

Each test renames or swaps a directory after lintro has opened the scan
directory and right before Trivy starts, the moment Astra's Round 8 repro
used. Trivy runs inside the held directory, so it scans what was checked and
reads the policy lintro read, whatever the names around it do.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from assertpy import assert_that

from tests.integration._tools import require_tool

from .conftest import FAKE_GITHUB_TOKEN

if TYPE_CHECKING:
    from lintro.models.core.tool_result import ToolResult
    from lintro.plugins.base import BaseToolPlugin

pytestmark = [require_tool("trivy"), pytest.mark.usefixtures("offline_trivy")]

SCANNERS_CONFIG = "scan:\n  scanners: [secret]\n"


@dataclass(frozen=True)
class Tree:
    """Astra's Round 8 layout under ``B``.

    Attributes:
        base: ``B``.
        parent: ``B/parent``, the ancestor that is swapped.
        clean: ``B/parent/clean``, the typed scan directory; its
            ``settings.ini`` holds a token.
        other: ``B/a``, the tree ``B/parent`` is swapped for; its
            ``clean/outside.ini`` holds a token.
    """

    base: Path
    parent: Path
    clean: Path
    other: Path


@pytest.fixture
def tree(tmp_path: Path) -> Tree:
    """Stage Astra's Round 8 repro.

    Args:
        tmp_path: Temporary directory.

    Returns:
        The staged tree.
    """
    base = tmp_path.resolve()
    clean = base / "parent" / "clean"
    other_clean = base / "a" / "clean"
    for directory in (clean, other_clean):
        directory.mkdir(parents=True)
        (directory / "trivy.yaml").write_text(SCANNERS_CONFIG)
        (directory / ".trivyignore").write_text("")
    (clean / "settings.ini").write_text(f"[github]\ntoken = {FAKE_GITHUB_TOKEN}\n")
    (other_clean / "outside.ini").write_text(f"token = {FAKE_GITHUB_TOKEN}\n")
    return Tree(base=base, parent=base / "parent", clean=clean, other=base / "a")


def _swap(directory: Path, replacement: Path) -> Path:
    """Move ``directory`` aside and put a symlink to ``replacement`` there.

    Args:
        directory: Directory to replace.
        replacement: Symlink target.

    Returns:
        Where the original directory now is.
    """
    moved = directory.with_name(f"{directory.name}-old")
    directory.rename(moved)
    directory.symlink_to(replacement, target_is_directory=True)
    return moved


def _restore(directory: Path, moved: Path) -> None:
    """Undo :func:`_swap`.

    Args:
        directory: The symlink :func:`_swap` left.
        moved: Where the original directory was moved.
    """
    directory.unlink()
    moved.rename(directory)


def _check_with(
    plugin: BaseToolPlugin,
    paths: list[str],
    *,
    before: Callable[[], Any],
    after: Callable[[Any], None] | None = None,
) -> ToolResult:
    """Run real Trivy, changing the tree right before it starts.

    Args:
        plugin: The Trivy plugin.
        paths: Inputs.
        before: Runs right before Trivy starts; its result goes to ``after``.
        after: Runs right after Trivy exits.

    Returns:
        The check result.
    """
    real_run = getattr(plugin, "_run_in_held_directory")  # noqa: B009 - Trivy only

    def _run(cmd: list[str], **kwargs: Any) -> Any:
        state = before()
        try:
            return real_run(cmd, **kwargs)
        finally:
            if after is not None:
                after(state)

    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(plugin, "_run_in_held_directory", _run)
        return plugin.check(paths, {})


def _files(result: ToolResult) -> list[str]:
    """Return the reported file of every finding.

    Args:
        result: Check result.

    Returns:
        The files, in report order.
    """
    return [str(issue.file) for issue in result.issues]


@pytest.mark.parametrize("other_has_token", [False, True])
def test_ancestor_swapped_and_restored_scans_the_held_directory(
    get_plugin: Callable[[str], BaseToolPlugin],
    tree: Tree,
    other_has_token: bool,
) -> None:
    """Astra's Round 8 P1: ``B/parent`` swapped for ``B/a``, then restored.

    Expected: the original tree's one finding, under the typed path, and
    never the other tree's. Before Round 9 the run passed with no finding,
    or reported ``B/parent/clean/outside.ini``, which never existed.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        tree: Astra's layout.
        other_has_token: Whether ``B/a/clean`` holds a token of its own.
    """
    if not other_has_token:
        (tree.other / "clean" / "outside.ini").unlink()

    result = _check_with(
        get_plugin("trivy"),
        [str(tree.clean)],
        before=lambda: _swap(tree.parent, tree.other),
        after=lambda moved: _restore(tree.parent, moved),
    )

    assert_that(result.execution_failed).is_false()
    assert_that(result.success).is_false()
    assert_that(_files(result)).is_equal_to([str(tree.clean / "settings.ini")])


def test_ancestor_swapped_and_left_scans_the_held_directory(
    get_plugin: Callable[[str], BaseToolPlugin],
    tree: Tree,
) -> None:
    """``B/parent`` swapped for ``B/a`` and never restored.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        tree: Astra's layout.
    """
    result = _check_with(
        get_plugin("trivy"),
        [str(tree.clean)],
        before=lambda: _swap(tree.parent, tree.other),
    )

    assert_that(result.execution_failed).is_false()
    assert_that(_files(result)).is_equal_to([str(tree.clean / "settings.ini")])
    assert_that(" ".join(_files(result))).does_not_contain("outside.ini")


def test_scan_directory_renamed_mid_run_is_still_scanned(
    get_plugin: Callable[[str], BaseToolPlugin],
    tree: Tree,
) -> None:
    """``B/parent/clean`` itself renamed once held: Trivy still scans it.

    Findings keep the path the user typed.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        tree: Astra's layout.
    """
    moved = tree.parent / "renamed"

    result = _check_with(
        get_plugin("trivy"),
        [str(tree.clean)],
        before=lambda: tree.clean.rename(moved),
    )

    assert_that(result.execution_failed).is_false()
    assert_that(_files(result)).is_equal_to([str(tree.clean / "settings.ini")])


@pytest.mark.parametrize("swapped_ignore", ["suppresses", "empty"])
def test_policy_directory_swapped_mid_run_keeps_the_policy_read(
    get_plugin: Callable[[str], BaseToolPlugin],
    tmp_path: Path,
    swapped_ignore: str,
) -> None:
    """The ancestor holding ``trivy.yaml`` and ``.trivyignore`` is swapped.

    ``B/project`` (a git root with the policy) holds ``service``, which is
    scanned. Right before Trivy starts, ``B/project`` is swapped for a tree
    whose ignore file says the opposite. Trivy applies the policy lintro
    read: the token is reported when the original policy keeps it and
    suppressed when the original policy suppresses it.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        tmp_path: Temporary directory (``B``).
        swapped_ignore: What the swapped-in tree's ignore file does.
    """
    base = tmp_path.resolve()
    project = base / "project"
    service = project / "service"
    service.mkdir(parents=True)
    (project / ".git").mkdir()
    (service / "settings.ini").write_text(f"[github]\ntoken = {FAKE_GITHUB_TOKEN}\n")
    other = base / "other"
    (other / "service").mkdir(parents=True)
    (other / ".git").mkdir()
    suppress, keep = "github-pat\n", ""
    original, swapped = (
        (keep, suppress) if swapped_ignore == "suppresses" else (suppress, keep)
    )
    for directory, ignore in ((project, original), (other, swapped)):
        (directory / "trivy.yaml").write_text(SCANNERS_CONFIG)
        (directory / ".trivyignore").write_text(ignore)

    result = _check_with(
        get_plugin("trivy"),
        [str(service)],
        before=lambda: _swap(project, other),
        after=lambda moved: _restore(project, moved),
    )

    assert_that(result.execution_failed).is_false()
    rows = result.metadata.get("suppressions", [])
    if swapped_ignore == "suppresses":
        assert_that(_files(result)).is_equal_to([str(service / "settings.ini")])
        assert_that(rows).is_empty()
    else:
        assert_that(result.issues).is_empty()
        assert_that([(r["id"], r["status"], r["source"]) for r in rows]).is_equal_to(
            [("github-pat", "active", ".trivyignore")],
        )


def test_held_directory_is_not_inherited_beyond_trivy(
    get_plugin: Callable[[str], BaseToolPlugin],
    tree: Tree,
) -> None:
    """The held descriptors are closed once the scan ends.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        tree: Astra's layout.
    """
    before = set(os.listdir("/dev/fd"))

    get_plugin("trivy").check([str(tree.clean)], {})

    assert_that(set(os.listdir("/dev/fd")) - before).is_empty()
