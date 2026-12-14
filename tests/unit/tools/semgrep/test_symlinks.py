"""A symlinked file in the target list no longer stops the Semgrep scan (#3654).

Semgrep 1.189.0 rejects a symbolic link named on its command line
(``Invalid scanning root: ... is a symbolic link``), exits 2 and scans nothing
else, so lintro drops file symlinks first and says so in a tool note.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.models.core.tool_result import ToolResult
from lintro.plugins.subprocess_executor import SubprocessResult
from lintro.tools.core.argv_batching import argv_cost
from lintro.tools.semgrep.definition import SemgrepPlugin
from lintro.tools.semgrep.symlinks import (
    SYMLINK_NOTE_SUMMARY,
    SymlinkFilter,
    drop_symlinked_files,
    symlink_note,
)
from lintro.utils.tool_metadata import tool_notes

# What Semgrep 1.189.0 printed for ``semgrep scan --json ... src/app.py
# src/link_to_app.py``: exit 2, no results, nothing scanned.
_SEMGREP_SYMLINK_REFUSAL = {
    "results": [],
    "errors": [
        {
            "code": 2,
            "level": "error",
            "type": "SemgrepError",
            "message": (
                "Invalid scanning root: src/link_to_app.py is a symbolic link.\n"
                "  Semgrep skips symbolic links to avoid scanning the same file "
                "twice."
            ),
        },
    ],
    "paths": {"scanned": []},
}


def _answer(files: list[str], cwd: str) -> SubprocessResult:
    """Answer one invocation as Semgrep 1.189.0 does.

    Args:
        files: Files the invocation was handed, relative to ``cwd``.
        cwd: Directory Semgrep runs from.

    Returns:
        Exit 2 with the refusal when any handed file is a symlink; otherwise
        exit 0 with one finding per file.
    """
    if any(os.path.islink(os.path.join(cwd, name)) for name in files):
        text = json.dumps(_SEMGREP_SYMLINK_REFUSAL)
        return SubprocessResult(2, text, "", text)
    report = {
        "results": [
            {
                "check_id": "test.rule",
                "path": name,
                "start": {"line": 1, "col": 1},
                "end": {"line": 1, "col": 5},
                "extra": {"message": "finding", "severity": "WARNING"},
            }
            for name in files
        ],
        "errors": [],
        "paths": {"scanned": list(files)},
    }
    text = json.dumps(report)
    return SubprocessResult(0, text, "", text)


def _scan(
    plugin: SemgrepPlugin,
    root: Path,
) -> tuple[ToolResult, list[list[str]]]:
    """Scan ``root`` against a Semgrep that refuses symlinks as it really does.

    Args:
        plugin: Plugin under test.
        root: Directory to scan; Semgrep runs from it.

    Returns:
        The result and the file arguments of every invocation.
    """
    prefix = plugin._build_check_command(files=[], cwd=str(root))
    handed: list[list[str]] = []

    def fake(cmd: list[str], **kwargs: object) -> SubprocessResult:
        """Record the handed files and answer them.

        Args:
            cmd: Command line lintro ran.
            **kwargs: Timeout and working directory; the cwd resolves paths.

        Returns:
            The scripted answer.
        """
        files = cmd[len(prefix) :]
        handed.append(files)
        cwd = str(kwargs.get("cwd") or root)
        return _answer(files, cwd)

    with patch.object(plugin, "_run_subprocess_result", side_effect=fake):
        result = plugin.check([str(root)], {})
    return result, handed


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Build a project with every kind of symlink discovery can meet.

    ``src/link_to_app.py`` links a listed file, ``src/link_out.py`` a file
    outside the project, ``src/dangling.py`` nothing, and ``linkdir`` the
    ``src`` directory.

    Args:
        tmp_path: Directory for the project and the outside file.

    Returns:
        The project root.
    """
    root = tmp_path / "project"
    src = root / "src"
    src.mkdir(parents=True)
    (root / "pyproject.toml").write_text("")
    (src / "app.py").write_text("eval('1')\n")
    (src / "other.py").write_text("eval('2')\n")
    outside = tmp_path / "outside.py"
    outside.write_text("eval('3')\n")
    (src / "link_to_app.py").symlink_to("app.py")
    (src / "link_out.py").symlink_to(outside)
    (src / "dangling.py").symlink_to("missing.py")
    (root / "linkdir").symlink_to("src", target_is_directory=True)
    return root


def test_mocked_semgrep_refuses_a_named_symlink(project: Path) -> None:
    """The scripted Semgrep fails the whole invocation, as 1.189.0 does.

    Args:
        project: Project with symlinks.
    """
    answer = _answer(["src/app.py", "src/link_to_app.py"], str(project))

    assert_that(answer.returncode).is_equal_to(2)
    assert_that(json.loads(answer.stdout)["results"]).is_empty()


def test_symlinked_file_does_not_stop_the_scan(
    semgrep_plugin: SemgrepPlugin,
    project: Path,
) -> None:
    """Regular files are scanned and their findings reported; links are not handed.

    Args:
        semgrep_plugin: Plugin under test.
        project: Project with file, outside, dangling and directory links.
    """
    result, handed = _scan(semgrep_plugin, project)

    assert_that(handed).is_length(1)
    assert_that(handed[0]).is_equal_to(["src/app.py", "src/other.py"])
    assert_that(result.execution_failed).is_false()
    assert_that(sorted(issue.file for issue in result.issues)).is_equal_to(
        ["src/app.py", "src/other.py"],
    )


def test_note_names_dropped_links_and_those_left_unchecked(
    semgrep_plugin: SemgrepPlugin,
    project: Path,
) -> None:
    """The note names every dropped link and the one whose target is not scanned.

    Args:
        semgrep_plugin: Plugin under test.
        project: Project with file, outside, dangling and directory links.
    """
    result, _ = _scan(semgrep_plugin, project)

    assert_that(tool_notes(result.metadata)).is_equal_to(
        [
            {
                "summary": SYMLINK_NOTE_SUMMARY,
                "message": (
                    "2 symlinked file(s) not passed to semgrep, which refuses a "
                    "symbolic link as a scan target: src/link_out.py, "
                    "src/link_to_app.py. Not checked anywhere in this run, "
                    "because the target is not scanned (1): src/link_out.py."
                ),
            },
        ],
    )


def test_scan_without_symlinks_carries_no_note(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
) -> None:
    """A tree without links runs exactly as before, with no note.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Project root.
    """
    (tmp_path / "pyproject.toml").write_text("")
    (tmp_path / "app.py").write_text("eval('1')\n")

    result, handed = _scan(semgrep_plugin, tmp_path)

    assert_that(handed).is_equal_to([["app.py"]])
    assert_that(tool_notes(result.metadata)).is_empty()
    assert_that(result.issues_count).is_equal_to(1)


def test_only_symlinks_runs_no_semgrep_and_gives_no_verdict(
    semgrep_plugin: SemgrepPlugin,
    project: Path,
) -> None:
    """A target list of links alone never becomes Semgrep's empty, whole-cwd scan.

    Args:
        semgrep_plugin: Plugin under test.
        project: Project with symlinks.
    """
    link = project / "src" / "link_to_app.py"
    with patch.object(semgrep_plugin, "_run_subprocess_result") as run:
        result = semgrep_plugin.check([str(link)], {})

    assert_that(run.called).is_false()
    assert_that(result.no_files).is_true()
    assert_that(result.issues_count).is_zero()
    assert_that([note["summary"] for note in tool_notes(result.metadata)]).is_equal_to(
        [SYMLINK_NOTE_SUMMARY],
    )


def test_symlink_in_a_multi_batch_scan_reaches_no_batch(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
) -> None:
    """With the list split into batches, the link is in none and none fails.

    Before the fix the link's batch exited 2, failing the scan and losing
    that batch's findings while the other batches still reported.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Project root.
    """
    (tmp_path / "pyproject.toml").write_text("")
    names = [f"f{index}.py" for index in range(6)]
    for name in names:
        (tmp_path / name).write_text("eval('x')\n")
    (tmp_path / "f2_link.py").symlink_to("f2.py")
    prefix = semgrep_plugin._build_check_command(files=[], cwd=str(tmp_path))
    budget = argv_cost(prefix) + 2 * argv_cost(["f0_link.py"])

    with patch(
        "lintro.tools.core.argv_batching.argv_byte_budget",
        return_value=budget,
    ):
        result, handed = _scan(semgrep_plugin, tmp_path)

    assert_that(len(handed)).is_greater_than(1)
    assert_that([name for batch in handed for name in batch]).is_equal_to(names)
    assert_that(result.execution_failed).is_false()
    assert_that(sorted(issue.file for issue in result.issues)).is_equal_to(names)
    assert_that(tool_notes(result.metadata)[0]["message"]).ends_with(
        "f2_link.py. Each one's target is scanned under its own path.",
    )


def test_filter_keeps_order_and_pairs_relative_paths(tmp_path: Path) -> None:
    """Kept files keep discovery order and their relative spelling.

    Args:
        tmp_path: Directory for the files.
    """
    for name in ("a.py", "c.py"):
        (tmp_path / name).write_text("")
    (tmp_path / "b.py").symlink_to("a.py")
    files = [str(tmp_path / name) for name in ("a.py", "b.py", "c.py")]

    filtered = drop_symlinked_files(files, ["./a.py", "./b.py", "./c.py"])

    assert_that(filtered).is_equal_to(
        SymlinkFilter(
            files=[files[0], files[2]],
            rel_files=["./a.py", "./c.py"],
            dropped=["./b.py"],
            unscanned=[],
        ),
    )


def test_chained_link_to_a_listed_file_counts_as_scanned(tmp_path: Path) -> None:
    """A link to a link that ends at a listed file is scanned through that file.

    Args:
        tmp_path: Directory for the files.
    """
    (tmp_path / "real.py").write_text("")
    (tmp_path / "hop.py").symlink_to("real.py")
    (tmp_path / "chain.py").symlink_to("hop.py")
    names = ["chain.py", "hop.py", "real.py"]

    filtered = drop_symlinked_files([str(tmp_path / n) for n in names], names)

    assert_that(filtered.dropped).is_equal_to(["chain.py", "hop.py"])
    assert_that(filtered.unscanned).is_empty()


def test_link_to_an_unlisted_target_inside_the_project_is_unscanned(
    tmp_path: Path,
) -> None:
    """A target discovery left out (here: not a Semgrep pattern) is not scanned.

    Args:
        tmp_path: Directory for the files.
    """
    (tmp_path / "notes.txt").write_text("")
    (tmp_path / "notes.py").symlink_to("notes.txt")

    filtered = drop_symlinked_files([str(tmp_path / "notes.py")], ["notes.py"])

    assert_that(filtered.files).is_empty()
    assert_that(filtered.unscanned).is_equal_to(["notes.py"])


def test_filter_rejects_unpaired_lists() -> None:
    """Absolute and relative lists must pair up index for index."""
    assert_that(drop_symlinked_files).raises(ValueError).when_called_with(
        ["/a.py"],
        [],
    ).contains("pair up")


@pytest.mark.parametrize(
    ("count", "suffix"),
    [(5, "l4.py."), (7, "l4.py and 2 more.")],
    ids=["at-cap", "over-cap"],
)
def test_note_names_at_most_five_links(count: int, suffix: str) -> None:
    """The note's list is capped so a tree of links cannot flood the summary.

    Args:
        count: Links dropped.
        suffix: How the list of dropped links ends.
    """
    links = [f"l{index}.py" for index in range(count)]
    note = symlink_note(
        SymlinkFilter(files=["x.py"], rel_files=["x.py"], dropped=links, unscanned=[]),
    )

    assert_that(note).is_not_none()
    first_sentence = note.message.split(". ")[0] + "." if note else ""
    assert_that(first_sentence).ends_with(suffix)
    assert_that(first_sentence).starts_with(f"{count} symlinked file(s)")


def test_no_dropped_link_gives_no_note() -> None:
    """Nothing dropped means nothing to say."""
    kept = SymlinkFilter(files=["a.py"], rel_files=["a.py"], dropped=[], unscanned=[])

    assert_that(symlink_note(kept)).is_none()
