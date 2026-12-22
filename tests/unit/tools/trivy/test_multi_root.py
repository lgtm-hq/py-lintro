"""Several Trivy scan roots in one run: binding, partial failure, suppressions."""

from __future__ import annotations

import os
import subprocess  # nosec B404 - only for TimeoutExpired in a mocked run
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.models.core.subprocess_result import SubprocessResult
from lintro.models.core.tool_result import ToolResult
from lintro.tools.trivy import held, workspace
from lintro.tools.trivy.definition import TrivyPlugin
from lintro.tools.trivy.workspace import _outermost, resolve_scan_roots

from .conftest import FIXTURES, Launch, record_launch

DB_ERROR = (FIXTURES / "db_download_failed.stderr").read_text(encoding="utf-8")


def _proc(stdout: str = "", stderr: str = "", returncode: int = 0) -> SubprocessResult:
    """Return a finished Trivy process.

    Args:
        stdout: Report text.
        stderr: Trivy's log.
        returncode: Exit code.

    Returns:
        The process result.
    """
    return SubprocessResult(
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        output=stdout + stderr,
    )


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Build a git project with directories ``a`` and ``b`` and chdir into it.

    Args:
        tmp_path: Temporary directory.
        monkeypatch: Changes the working directory.

    Returns:
        The real project root.
    """
    root = tmp_path.resolve() / "project"
    (root / ".git").mkdir(parents=True)
    (root / "a").mkdir()
    (root / "b").mkdir()
    monkeypatch.chdir(root)
    return root


def _check(
    plugin: TrivyPlugin,
    paths: list[str],
    side_effect: list[Any] | Callable[..., SubprocessResult],
) -> tuple[ToolResult, list[list[str]]]:
    """Run the plugin with one canned Trivy outcome per scan.

    Args:
        plugin: Plugin under test.
        paths: Inputs.
        side_effect: Outcomes in scan order, or a function producing them.

    Returns:
        The result and the commands run.
    """
    with patch.object(
        plugin,
        "_run_in_held_directory",
        side_effect=side_effect,
    ) as mocked:
        result = plugin.check(paths, {})
    return result, [list(call.args[0]) for call in mocked.call_args_list]


# --- A failed root keeps the other roots' findings ------------------------


def test_findings_before_a_failed_root_are_kept(
    trivy_plugin: TrivyPlugin,
    project: Path,
    real_report: str,
) -> None:
    """``a`` has findings, ``b`` cannot load the database.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
        real_report: Captured report with four findings.
    """
    result, cmds = _check(
        trivy_plugin,
        ["a", "b"],
        [_proc(stdout=real_report), _proc(stderr=DB_ERROR, returncode=1)],
    )

    assert_that(cmds).is_length(2)
    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.findings_complete).is_false()
    assert_that(result.issues_count).is_equal_to(4)
    assert_that({i.file.split("/")[0] for i in result.issues}).is_equal_to({"a"})
    assert_that(result.output).contains("1 of 2 Trivy scans", "Scan of b:")
    assert_that(result.output).does_not_contain("Scan of a:")
    assert_that(result.metadata).contains_key("suppressions")


def test_findings_after_a_failed_root_are_kept(
    trivy_plugin: TrivyPlugin,
    project: Path,
    real_report: str,
) -> None:
    """``a`` cannot load the database, ``b`` still runs and has findings.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
        real_report: Captured report with four findings.
    """
    result, cmds = _check(
        trivy_plugin,
        ["a", "b"],
        [_proc(stderr=DB_ERROR, returncode=1), _proc(stdout=real_report)],
    )

    assert_that(cmds).is_length(2)
    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.issues_count).is_equal_to(4)
    assert_that({i.file.split("/")[0] for i in result.issues}).is_equal_to({"b"})
    assert_that(result.output).contains("Scan of a:")
    assert_that(result.parse_failures_count).is_none()


def test_every_root_failing_names_each(
    trivy_plugin: TrivyPlugin,
    project: Path,
) -> None:
    """Both roots fail: no finding, and both are named.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
    """
    result, _ = _check(
        trivy_plugin,
        ["a", "b"],
        [_proc(stderr=DB_ERROR, returncode=1), _proc(stdout="", returncode=2)],
    )

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.issues_count).is_equal_to(0)
    assert_that(result.output).contains("2 of 2", "Scan of a:", "Scan of b:")


def test_timeout_in_a_later_root_keeps_findings(
    trivy_plugin: TrivyPlugin,
    project: Path,
    real_report: str,
) -> None:
    """A timed-out root is reported as a timeout with the others' findings.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
        real_report: Captured report with four findings.
    """
    result, _ = _check(
        trivy_plugin,
        ["a", "b"],
        [_proc(stdout=real_report), subprocess.TimeoutExpired("trivy", 1)],
    )

    assert_that(result.success).is_false()
    assert_that(result.timed_out).is_true()
    assert_that(result.findings_complete).is_false()
    assert_that(result.issues_count).is_equal_to(4)
    assert_that(result.output).contains("Scan of b:", "timed out")


def test_malformed_later_report_keeps_earlier_findings(
    trivy_plugin: TrivyPlugin,
    project: Path,
    real_report: str,
) -> None:
    """A malformed report in ``b`` keeps ``a``'s findings and its own count.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
        real_report: Captured report with four findings.
    """
    malformed = (
        '{"SchemaVersion": 2, "Results": [{"Target": "go.mod", '
        '"Vulnerabilities": [{"VulnerabilityID": "CVE-1"}, {"x": 1}]}]}'
    )

    result, _ = _check(
        trivy_plugin,
        ["a", "b"],
        [_proc(stdout=real_report), _proc(stdout=malformed)],
    )

    assert_that(result.execution_failed).is_true()
    assert_that(result.issues_count).is_equal_to(5)
    assert_that(result.parse_failures_count).is_equal_to(1)
    assert_that(result.output).contains("Scan of b:")


# --- Suppressions are judged once per ignore file -------------------------


def _rows(result: ToolResult, status: str) -> list[dict[str, str]]:
    """Return the suppression rows with one status.

    Args:
        result: Check result.
        status: ``active``, ``stale`` or ``expired``.

    Returns:
        The matching rows.
    """
    rows: list[dict[str, str]] = result.metadata.get("suppressions", [])
    return [row for row in rows if row["status"] == status]


def test_shared_rule_matching_in_one_root_is_not_stale(
    trivy_plugin: TrivyPlugin,
    project: Path,
    real_report: str,
) -> None:
    """A rule that matched in ``a`` but not in ``b`` is active, never stale.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
        real_report: Captured report that suppresses CVE-2019-14234.
    """
    (project / ".trivyignore").write_text("CVE-2019-14234\nCVE-2000-0001\n")
    empty = (FIXTURES / "empty_report.json").read_text()

    result, _ = _check(
        trivy_plugin,
        ["a", "b"],
        [_proc(stdout=real_report), _proc(stdout=empty)],
    )

    active_ids = {row["id"] for row in _rows(result, "active")}
    stale_ids = [row["id"] for row in _rows(result, "stale")]
    assert_that(active_ids).contains("CVE-2019-14234")
    assert_that(stale_ids).is_equal_to(["CVE-2000-0001"])


def test_shared_rule_matching_in_two_roots_keeps_both_targets(
    trivy_plugin: TrivyPlugin,
    project: Path,
    real_report: str,
) -> None:
    """The same finding in ``a`` and ``b`` is two active rows, by real target.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
        real_report: Captured report that suppresses CVE-2019-14234.
    """
    (project / ".trivyignore").write_text("CVE-2019-14234\n")

    result, _ = _check(
        trivy_plugin,
        ["a", "b"],
        [_proc(stdout=real_report), _proc(stdout=real_report)],
    )

    targets = {
        row["target"]
        for row in _rows(result, "active")
        if row["id"] == "CVE-2019-14234"
    }
    assert_that(targets).is_equal_to({"a/requirements.txt", "b/requirements.txt"})
    assert_that(_rows(result, "stale")).is_empty()


def test_no_rule_is_stale_when_a_root_sharing_the_file_failed(
    trivy_plugin: TrivyPlugin,
    project: Path,
) -> None:
    """A failed root might have matched the rule, so it is not called stale.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
    """
    (project / ".trivyignore").write_text("CVE-2000-0001\n")
    empty = (FIXTURES / "empty_report.json").read_text()

    result, _ = _check(
        trivy_plugin,
        ["a", "b"],
        [_proc(stdout=empty), _proc(stderr=DB_ERROR, returncode=1)],
    )

    assert_that(result.execution_failed).is_true()
    assert_that(_rows(result, "stale")).is_empty()


# --- A bad input beside a valid root -------------------------------------


@pytest.mark.parametrize("kind", ["escaping", "in-project link", "dangling"])
def test_symlinked_input_beside_a_valid_root_refuses_the_whole_run(
    trivy_plugin: TrivyPlugin,
    project: Path,
    real_report: str,
    kind: str,
) -> None:
    """``a`` beside a symlinked input: nothing is scanned and the run fails.

    Whole-run refusal is intended for any input with a symlink component.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
        real_report: Captured report with four findings.
        kind: Which symlink the bad input is.
    """
    target = {
        "escaping": project.parent / "outside",
        "in-project link": project / "b",
        "dangling": project / "gone",
    }[kind]
    if kind == "escaping":
        target.mkdir()
    (project / "bad").symlink_to(target, target_is_directory=True)

    result, cmds = _check(trivy_plugin, ["a", "bad"], [_proc(stdout=real_report)])

    assert_that(cmds).is_empty()
    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.issues_count).is_equal_to(0)
    assert_that(result.output).contains(
        "Trivy input bad goes through the symlink",
        "nothing was scanned",
    )


def test_missing_input_beside_a_valid_root_refuses_the_whole_run_today(
    trivy_plugin: TrivyPlugin,
    project: Path,
    real_report: str,
) -> None:
    """``a`` beside a missing input: today nothing is scanned and the run fails.

    This pins current behaviour, which fails closed. The follow-up
    https://github.com/lgtm-hq/py-lintro/issues/3854 will scan ``a``, keep
    its findings and still fail the run naming ``missing``; update this test
    then.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
        real_report: Captured report with four findings.
    """
    result, cmds = _check(
        trivy_plugin,
        ["a", "missing"],
        [_proc(stdout=real_report)],
    )

    assert_that(cmds).is_empty()
    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.output).contains(
        "Trivy input missing does not exist",
        "nothing was scanned",
    )


# --- Each scan is bound to the directory that was checked -----------------


@pytest.fixture
def swappable(project: Path) -> tuple[Path, Path]:
    """Add ``c/sub`` in the project and an external ``sub`` with its own policy.

    Args:
        project: Project root (cwd).

    Returns:
        The project's ``c`` and the external directory.
    """
    (project / "c" / "sub").mkdir(parents=True)
    external = project.parent / "external"
    (external / "sub").mkdir(parents=True)
    (external / "sub" / "trivy.yaml").write_text("scan:\n  scanners: [secret]\n")
    return project / "c", external


def _swap(directory: Path, external: Path) -> None:
    """Move ``directory`` aside and put a symlink to ``external`` in its place.

    Args:
        directory: Directory to replace.
        external: Symlink target.
    """
    directory.rename(directory.with_name(f"{directory.name}-moved"))
    directory.symlink_to(external, target_is_directory=True)


def test_root_swapped_for_a_symlink_before_its_scan_is_refused(
    trivy_plugin: TrivyPlugin,
    project: Path,
    swappable: tuple[Path, Path],
    real_report: str,
) -> None:
    """Astra's race: ``c`` becomes a symlink outside after ``a`` is scanned.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
        swappable: The project's ``c`` and the external directory.
        real_report: Captured report with four findings.
    """
    c_dir, external = swappable

    def _run(cmd: list[str], **_: Any) -> SubprocessResult:
        _swap(c_dir, external)
        return _proc(stdout=real_report)

    result, cmds = _check(trivy_plugin, ["a", "c/sub"], _run)

    assert_that(cmds).is_length(1)
    assert_that(result.execution_failed).is_true()
    assert_that(result.issues_count).is_equal_to(4)
    assert_that(result.output).contains("Scan of c/sub:", "not scanned")
    assert_that(result.output).does_not_contain("Scan of a:")


def test_root_swapped_during_its_scan_keeps_the_held_directory(
    trivy_plugin: TrivyPlugin,
    project: Path,
    swappable: tuple[Path, Path],
    real_report: str,
) -> None:
    """``c`` swapped for a link once Trivy runs changes nothing it scans.

    ``c/sub`` holds no Trivy policy, so it is its own policy root: Trivy
    started inside the held ``c/sub`` and scanned ``.``, so its report
    describes that directory and is kept under ``c/sub``. The real-Trivy tests show the
    report's content follows the held directory.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
        swappable: The project's ``c`` and the external directory.
        real_report: Captured report with four findings.
    """
    c_dir, external = swappable
    launches: list[Launch] = []
    record = record_launch(launches, lambda: _proc(stdout=real_report))

    def _run(cmd: list[str], **kwargs: Any) -> SubprocessResult:
        fd = kwargs["fd"]
        held = os.fstat(fd)
        _swap(c_dir, external)
        assert_that(os.fstat(fd).st_ino).is_equal_to(held.st_ino)
        return record(cmd, **kwargs)

    result, _ = _check(trivy_plugin, ["c/sub"], _run)

    assert_that(launches[0].cmd[-1]).is_equal_to(".")
    assert_that(launches[0].cwd).is_equal_to(str(project / "c-moved" / "sub"))
    assert_that(result.execution_failed).is_false()
    assert_that(result.issues_count).is_equal_to(4)
    assert_that({i.file.split("/")[0] for i in result.issues}).is_equal_to({"c"})


def test_alias_is_refused_so_a_repoint_cannot_misattribute(
    trivy_plugin: TrivyPlugin,
    project: Path,
    real_report: str,
) -> None:
    """Astra's Round 6 P2: ``alias -> a`` repointed to ``b`` mid-scan.

    The alias is refused before any scan, so no finding can be published
    under ``alias/`` while it names another directory.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
        real_report: Captured report with four findings.
    """
    (project / "a" / "requirements.txt").write_text("django==2.2.0\n")
    (project / "b" / "requirements.txt").write_text("django==2.2.0\n")
    alias = project / "alias"
    alias.symlink_to(project / "a", target_is_directory=True)

    def _run(cmd: list[str], **_: Any) -> SubprocessResult:
        alias.unlink()
        alias.symlink_to(project / "b", target_is_directory=True)
        return _proc(stdout=real_report)

    result, cmds = _check(trivy_plugin, ["alias"], _run)

    assert_that(cmds).is_empty()
    assert_that(result.execution_failed).is_true()
    assert_that(result.issues_count).is_equal_to(0)
    assert_that(result.output).contains(f"symlink {alias} (-> {project / 'a'})")


def test_findings_are_reported_under_the_scanned_directory(
    trivy_plugin: TrivyPlugin,
    project: Path,
    real_report: str,
) -> None:
    """Trivy gets ``a`` and every finding is reported under ``a/``.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
        real_report: Captured report with four findings.
    """
    launches: list[Launch] = []
    with patch.object(
        trivy_plugin,
        "_run_in_held_directory",
        side_effect=record_launch(launches, lambda: _proc(stdout=real_report)),
    ):
        result = trivy_plugin.check(["./a"], {})

    assert_that(launches[0].cmd[-1]).is_equal_to(".")
    assert_that(launches[0].cwd).is_equal_to(str(project / "a"))
    files = {issue.file for issue in result.issues}
    assert_that(files).is_not_empty()
    assert_that(all(f.startswith("a/") for f in files)).is_true()


# --- Nested-directory filtering stays near-linear -------------------------


def test_outermost_keeps_siblings_that_share_a_prefix() -> None:
    """``a-b`` sorts between ``a`` and ``a/c`` and must not hide the nesting."""
    kept = _outermost(["/p/a/c", "/p/a-b", "/p/a", "/p/a-b/x", "/q", "/p/a"])

    assert_that(kept).is_equal_to(["/p/a", "/p/a-b", "/q"])


def _count_containment_checks() -> tuple[list[int], Any]:
    """Return a counter and a patch counting the workspace's containment checks.

    Returns:
        A one-element list holding the count, and the active patch.
    """
    calls = [0]
    real = held.is_within

    def _counted(path: str, root: str) -> bool:
        calls[0] += 1
        return real(path, root)

    return calls, patch.object(workspace, "is_within", new=_counted)


def test_outermost_of_many_directories_is_linear() -> None:
    """15,000 directories, nested and sibling, take one check each at most.

    Counting checks instead of timing them keeps the test independent of
    the machine: a quadratic filter would make about 10^8 of them.
    """
    dirs = [f"/p/d{i:05d}" for i in range(5000)]
    dirs += [f"/p/d{i:05d}/sub" for i in range(5000)]
    dirs += [f"/p/d{i:05d}-x" for i in range(5000)]
    calls, counting = _count_containment_checks()

    with counting:
        kept = _outermost(dirs)

    assert_that(kept).is_length(10000)
    assert_that(calls[0]).is_less_than_or_equal_to(len(dirs))


def test_resolving_1500_directories_is_linear(project: Path) -> None:
    """Astra's case: 1,500 sibling directories, a bounded number of checks each.

    Args:
        project: Project root (cwd).
    """
    names = [f"d{i:04d}" for i in range(1500)]
    for name in names:
        (project / name).mkdir()
    calls, counting = _count_containment_checks()

    with counting:
        roots = resolve_scan_roots(names)

    assert_that(roots).is_length(1500)
    assert_that(calls[0]).is_less_than_or_equal_to(4 * len(names))
