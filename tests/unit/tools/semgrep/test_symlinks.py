"""A symlinked file in the target list no longer stops the Semgrep scan (#3654).

Semgrep rejects a symbolic link named on its command line
(``Invalid scanning root: ... is a symbolic link``), exits 2 and scans nothing
else, so lintro drops file symlinks first. After the scan it says what
happened to each dropped link's target, using only the ``paths.scanned`` of
clean invocations.
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - TimeoutExpired only; no real subprocesses
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.enums.action import Action
from lintro.models.core.tool_result import ToolResult
from lintro.plugins.subprocess_executor import SubprocessResult
from lintro.tools.core.argv_batching import argv_cost
from lintro.tools.semgrep.definition import SemgrepPlugin
from lintro.tools.semgrep.symlinks import (
    LinkCoverage,
    SymlinkFilter,
    classify_links,
    drop_symlinked_files,
    symlink_note,
)
from lintro.utils.json_output import serialize_tool_result
from lintro.utils.summary_tables import print_summary_table
from lintro.utils.tool_metadata import tool_notes

# What the pinned Semgrep printed for ``semgrep scan --json ... src/app.py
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
_REFUSAL = "because semgrep refuses a symbolic link as a scan target"
# Answers one invocation given its handed files and Semgrep's cwd.
Semgrep = Callable[[list[str], str], SubprocessResult]


def _report_text(report: dict[str, Any], returncode: int = 0) -> SubprocessResult:
    """Wrap a report as Semgrep's process result.

    Args:
        report: The JSON report.
        returncode: Exit status.

    Returns:
        The process result.
    """
    text = json.dumps(report)
    return SubprocessResult(returncode, text, "", text)


def _semgrep(scans: Callable[[str], bool] = lambda _name: True) -> Semgrep:
    """Build a Semgrep that behaves like the pinned release.

    Args:
        scans: Whether Semgrep has a rule for a handed file; a file without
            one is neither reported as scanned nor given a finding, as for a
            ``.js`` file under Python-only rules.

    Returns:
        A responder: exit 2 with the refusal when any handed file is a
        symlink, otherwise exit 0 with one finding per scanned file.
    """

    def answer(files: list[str], cwd: str) -> SubprocessResult:
        if any(os.path.islink(os.path.join(cwd, name)) for name in files):
            return _report_text(_SEMGREP_SYMLINK_REFUSAL, returncode=2)
        scanned = [name for name in files if scans(name)]
        return _report_text(
            {
                "results": [
                    {
                        "check_id": "test.rule",
                        "path": name,
                        "start": {"line": 1, "col": 1},
                        "end": {"line": 1, "col": 5},
                        "extra": {"message": "finding", "severity": "WARNING"},
                    }
                    for name in scanned
                ],
                "errors": [],
                "paths": {"scanned": scanned},
            },
        )

    return answer


def _scan(
    plugin: SemgrepPlugin,
    root: Path,
    semgrep: Semgrep | None = None,
    target: Path | None = None,
) -> tuple[ToolResult, list[list[str]]]:
    """Scan against a scripted Semgrep and record what each invocation got.

    Args:
        plugin: Plugin under test.
        root: Project root; Semgrep runs from it.
        semgrep: Responder; defaults to :func:`_semgrep`.
        target: Path to scan; defaults to ``root``.

    Returns:
        The result and the file arguments of every invocation.
    """
    answer = semgrep or _semgrep()
    prefix = plugin._build_check_command(files=[], cwd=str(root))
    handed: list[list[str]] = []

    def fake(cmd: list[str], **kwargs: object) -> SubprocessResult:
        """Record the handed files and answer them.

        Args:
            cmd: Command line lintro ran.
            **kwargs: Timeout and working directory.

        Returns:
            The scripted answer.
        """
        files = cmd[len(prefix) :]
        handed.append(files)
        return answer(files, str(kwargs.get("cwd") or root))

    with patch.object(plugin, "_run_subprocess_result", side_effect=fake):
        result = plugin.check([str(target or root)], {})
    return result, handed


def _link_notes(result: ToolResult) -> list[dict[str, str]]:
    """Return the result's notes other than the rule-source note.

    Args:
        result: Result under inspection.

    Returns:
        Each other note's summary and message.
    """
    return [
        note
        for note in tool_notes(result.metadata)
        if not note["summary"].startswith("rules: ")
    ]


def _note(result: ToolResult) -> dict[str, str]:
    """Return the result's only symlink note.

    Args:
        result: Result under inspection.

    Returns:
        The note's summary and message.
    """
    notes = _link_notes(result)
    assert_that(notes).is_length(1)
    return notes[0]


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


@pytest.fixture
def six_files(tmp_path: Path) -> Path:
    """Create six regular files and ``f4_link.py -> f4.py``.

    Args:
        tmp_path: Project root.

    Returns:
        The project root.
    """
    (tmp_path / "pyproject.toml").write_text("")
    for index in range(6):
        (tmp_path / f"f{index}.py").write_text("eval('x')\n")
    (tmp_path / "f4_link.py").symlink_to("f4.py")
    return tmp_path


@pytest.fixture
def two_per_batch(semgrep_plugin: SemgrepPlugin, six_files: Path) -> Iterator[None]:
    """Shrink the argv budget so a batch holds two files.

    Args:
        semgrep_plugin: Plugin whose command prefix sizes the budget.
        six_files: Project root.

    Yields:
        None: Control while the budget is patched.
    """
    prefix = semgrep_plugin._build_check_command(files=[], cwd=str(six_files))
    with patch(
        "lintro.tools.core.argv_batching.argv_byte_budget",
        return_value=argv_cost(prefix) + 2 * argv_cost(["f0_link.py"]),
    ):
        yield


def test_mocked_semgrep_refuses_a_named_symlink(project: Path) -> None:
    """The scripted Semgrep fails the whole invocation, as the pinned release does.

    Args:
        project: Project with symlinks.
    """
    answer = _semgrep()(["src/app.py", "src/link_to_app.py"], str(project))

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

    assert_that(handed).is_equal_to([["src/app.py", "src/other.py"]])
    assert_that(result.execution_failed).is_false()
    assert_that(sorted(issue.file for issue in result.issues)).is_equal_to(
        ["src/app.py", "src/other.py"],
    )


def test_note_names_scanned_and_uncovered_targets(
    semgrep_plugin: SemgrepPlugin,
    project: Path,
) -> None:
    """The note and the summary name every link and the one left unchecked.

    Args:
        semgrep_plugin: Plugin under test.
        project: Project with file, outside, dangling and directory links.
    """
    result, _ = _scan(semgrep_plugin, project)

    assert_that(_note(result)).is_equal_to(
        {
            "summary": (
                "symlinks not passed to semgrep: src/link_out.py, "
                "src/link_to_app.py; target not scanned: src/link_out.py"
            ),
            "message": (
                "2 symlinked file(s) not passed to semgrep, "
                f"{_REFUSAL}: src/link_out.py, src/link_to_app.py. Target "
                "scanned under its own path (1): src/link_to_app.py. Not "
                "checked anywhere in this run, because the target is not part "
                "of the scan (1): src/link_out.py."
            ),
        },
    )


def test_target_semgrep_did_not_scan_is_unconfirmed(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
) -> None:
    """A handed target missing from ``paths.scanned`` earns no coverage claim.

    With Python-only rules Semgrep is handed ``test.js`` but reports scanning
    only ``real.py``, so ``alias.js`` is unconfirmed while ``alias.py`` is
    covered.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Project root.
    """
    (tmp_path / "pyproject.toml").write_text("")
    (tmp_path / "real.py").write_text("eval('1')\n")
    (tmp_path / "test.js").write_text("eval('1');\n")
    (tmp_path / "alias.py").symlink_to("real.py")
    (tmp_path / "alias.js").symlink_to("test.js")

    result, handed = _scan(
        semgrep_plugin,
        tmp_path,
        _semgrep(scans=lambda name: name.endswith(".py")),
    )
    note = _note(result)

    assert_that(handed).is_equal_to([["real.py", "test.js"]])
    assert_that(note["summary"]).ends_with("; target scan unconfirmed: alias.js")
    assert_that(note["message"]).contains(
        "Target scanned under its own path (1): alias.py.",
        "no clean semgrep report lists it as scanned (no rule for its "
        "language, or its batch failed or did not run) (1): alias.js.",
    )
    assert_that(note["message"]).does_not_contain("Not checked anywhere")


def test_scan_without_symlinks_carries_no_note(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
) -> None:
    """A tree without links runs exactly as before, with no symlink note.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Project root.
    """
    (tmp_path / "pyproject.toml").write_text("")
    (tmp_path / "app.py").write_text("eval('1')\n")

    result, handed = _scan(semgrep_plugin, tmp_path)

    assert_that(handed).is_equal_to([["app.py"]])
    assert_that(_link_notes(result)).is_empty()
    assert_that(result.issues_count).is_equal_to(1)


def test_only_symlinks_is_a_skip_not_a_pass(
    semgrep_plugin: SemgrepPlugin,
    project: Path,
) -> None:
    """A run of links alone runs no Semgrep and renders and serializes as SKIP.

    Handing Semgrep an empty list would scan its whole working directory, and
    reporting a pass would claim a check that never ran.

    Args:
        semgrep_plugin: Plugin under test.
        project: Project with symlinks.
    """
    link = project / "src" / "link_to_app.py"
    result, handed = _scan(semgrep_plugin, project, target=link)
    lines: list[str] = []
    print_summary_table(
        lambda **payload: lines.append(str(payload.get("text", ""))),
        Action.CHECK,
        [result],
    )
    table = "\n".join(lines)
    wire = serialize_tool_result(result, action=Action.CHECK)
    reason = (
        "every discovered file is a symlink and semgrep refuses a symbolic "
        "link as a scan target; not scanned: src/link_to_app.py"
    )

    assert_that(handed).is_empty()
    assert_that(table).contains("SKIP", "src/link_to_app.py")
    assert_that(table).does_not_contain("PASS")
    assert_that(wire).contains_entry({"skipped": True}, {"skip_reason": reason})
    assert_that(wire["status"]).is_not_equal_to("ok")
    assert_that(_note(result)["summary"]).is_equal_to(
        "symlinks not passed to semgrep: src/link_to_app.py; "
        "target not scanned: src/link_to_app.py",
    )


@pytest.mark.usefixtures("two_per_batch")
def test_symlink_in_a_multi_batch_scan_reaches_no_batch(
    semgrep_plugin: SemgrepPlugin,
    six_files: Path,
) -> None:
    """With the list split into batches, the link is in none and none fails.

    Before the fix the link's batch exited 2, failing the scan and losing
    that batch's findings while the other batches still reported.

    Args:
        semgrep_plugin: Plugin under test.
        six_files: Six files and ``f4_link.py``.
    """
    names = [f"f{index}.py" for index in range(6)]

    result, handed = _scan(semgrep_plugin, six_files)

    assert_that(len(handed)).is_greater_than(1)
    assert_that([name for batch in handed for name in batch]).is_equal_to(names)
    assert_that(result.execution_failed).is_false()
    assert_that(sorted(issue.file for issue in result.issues)).is_equal_to(names)
    assert_that(_note(result)["message"]).ends_with(
        "Target scanned under its own path (1): f4_link.py.",
    )


def _fail_batch_of(name: str) -> Semgrep:
    """Fail only the invocation handed ``name``, with an error-level entry.

    Args:
        name: File whose batch fails.

    Returns:
        A responder that otherwise behaves like :func:`_semgrep`.
    """
    clean = _semgrep()

    def answer(files: list[str], cwd: str) -> SubprocessResult:
        if name not in files:
            return clean(files, cwd)
        report = json.loads(clean(files, cwd).stdout)
        report["errors"] = [{"level": "error", "type": "Fatal", "message": "boom"}]
        return _report_text(report, returncode=2)

    return answer


def _time_out_batch_of(name: str) -> Semgrep:
    """Time out the invocation handed ``name``.

    Args:
        name: File whose batch times out.

    Returns:
        A responder that otherwise behaves like :func:`_semgrep`.
    """
    clean = _semgrep()

    def answer(files: list[str], cwd: str) -> SubprocessResult:
        if name in files:
            raise subprocess.TimeoutExpired(cmd="semgrep", timeout=1)
        return clean(files, cwd)

    return answer


@pytest.mark.usefixtures("two_per_batch")
@pytest.mark.parametrize(
    "semgrep",
    [_fail_batch_of("f4.py"), _time_out_batch_of("f2.py")],
    ids=["target-batch-failed", "target-batch-not-started"],
)
def test_target_in_a_batch_without_a_clean_verdict_is_unconfirmed(
    semgrep_plugin: SemgrepPlugin,
    six_files: Path,
    semgrep: Semgrep,
) -> None:
    """The target's batch failing or never running confirms nothing.

    A timeout on the batch before it spends the shared deadline, so the
    target's batch is never started.

    Args:
        semgrep_plugin: Plugin under test.
        six_files: Six files and ``f4_link.py``.
        semgrep: Responder whose failure covers ``f4.py``'s batch.
    """
    result, _ = _scan(semgrep_plugin, six_files, semgrep)
    note = _note(result)

    assert_that(result.execution_failed or result.timed_out).is_true()
    assert_that(note["summary"]).ends_with("; target scan unconfirmed: f4_link.py")
    assert_that(note["message"]).does_not_contain("Target scanned under")


def test_single_invocation_without_a_report_confirms_nothing(
    semgrep_plugin: SemgrepPlugin,
    project: Path,
) -> None:
    """A crash with no JSON report claims coverage for no target.

    Args:
        semgrep_plugin: Plugin under test.
        project: Project with symlinks.
    """
    result, _ = _scan(
        semgrep_plugin,
        project,
        lambda _files, _cwd: SubprocessResult(2, "fatal", "", "fatal"),
    )
    note = _note(result)

    assert_that(result.success).is_false()
    assert_that(note["message"]).does_not_contain("Target scanned under")
    assert_that(note["summary"]).ends_with(
        "; target not scanned: src/link_out.py; "
        "target scan unconfirmed: src/link_to_app.py",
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
            links=[("./b.py", os.path.realpath(files[0]))],
        ),
    )


def test_chained_link_resolves_to_the_final_target(tmp_path: Path) -> None:
    """A link to a link counts as scanned when the file at its end was.

    Args:
        tmp_path: Directory for the files.
    """
    (tmp_path / "real.py").write_text("")
    (tmp_path / "hop.py").symlink_to("real.py")
    (tmp_path / "chain.py").symlink_to("hop.py")
    names = ["chain.py", "hop.py", "real.py"]
    filtered = drop_symlinked_files([str(tmp_path / n) for n in names], names)

    coverage = classify_links(filtered, cwd=str(tmp_path), scanned=["real.py"])

    assert_that(coverage).is_equal_to(
        LinkCoverage(
            dropped=["chain.py", "hop.py"],
            scanned=["chain.py", "hop.py"],
            unconfirmed=[],
            uncovered=[],
        ),
    )


def test_link_to_an_unlisted_target_inside_the_project_is_uncovered(
    tmp_path: Path,
) -> None:
    """A target discovery left out (here: not a Semgrep pattern) is not scanned.

    Args:
        tmp_path: Directory for the files.
    """
    (tmp_path / "notes.txt").write_text("")
    (tmp_path / "notes.py").symlink_to("notes.txt")
    filtered = drop_symlinked_files([str(tmp_path / "notes.py")], ["notes.py"])

    coverage = classify_links(filtered, cwd=str(tmp_path), scanned=None)

    assert_that(filtered.files).is_empty()
    assert_that(coverage.uncovered).is_equal_to(["notes.py"])


def test_filter_rejects_unpaired_lists() -> None:
    """Absolute and relative lists must pair up index for index."""
    assert_that(drop_symlinked_files).raises(ValueError).when_called_with(
        ["/a.py"],
        [],
    ).contains("pair up")


@pytest.mark.parametrize(
    ("count", "listed"),
    [
        (5, "l0.py, l1.py, l2.py, l3.py, l4.py"),
        (7, "l0.py, l1.py, l2.py, l3.py, l4.py and 2 more"),
    ],
    ids=["at-cap", "over-cap"],
)
def test_summary_and_note_name_at_most_five_links(count: int, listed: str) -> None:
    """The lists are capped so a tree of links cannot flood the summary.

    Args:
        count: Links dropped, none of them covered.
        listed: How each list reads.
    """
    links = [f"l{index}.py" for index in range(count)]
    note = symlink_note(
        LinkCoverage(dropped=links, scanned=[], unconfirmed=[], uncovered=links),
    )

    assert_that(note).is_not_none()
    assert_that(note.summary if note else "").is_equal_to(
        f"symlinks not passed to semgrep: {listed}; target not scanned: {listed}",
    )
    assert_that(note.message if note else "").starts_with(
        f"{count} symlinked file(s) not passed to semgrep, {_REFUSAL}: {listed}.",
    )


def test_no_dropped_link_gives_no_note() -> None:
    """Nothing dropped means nothing to say."""
    none = LinkCoverage(dropped=[], scanned=[], unconfirmed=[], uncovered=[])

    assert_that(symlink_note(none)).is_none()
