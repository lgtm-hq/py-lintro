"""The planned roots are the only source of what the Trivy plugin reads.

Round 5 of #1159: ignore data comes only from roots whose scan was accepted
and finished, each real ignore file is read once and judged once however it
was spelled, and one finding shows the same path in every output format.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.enums.action import Action
from lintro.enums.output_format import OutputFormat
from lintro.formatters.formatter import format_issues
from lintro.models.core.subprocess_result import SubprocessResult
from lintro.models.core.tool_result import ToolResult
from lintro.tools.trivy import workspace
from lintro.tools.trivy.definition import TrivyPlugin
from lintro.tools.trivy.workspace import (
    PolicyFile,
    ScanScopeError,
    pin_scan_root,
    plan_scan_roots,
)
from lintro.utils.output.file_writer import render_csv_report, render_markdown_report
from lintro.utils.output.manager import _repo_relative_path
from lintro.utils.output.sarif.bridge import standard_issues_from_results
from lintro.utils.output.sarif.document import to_sarif

from .conftest import FIXTURES, Launch, record_launch

DB_ERROR = (FIXTURES / "db_download_failed.stderr").read_text(encoding="utf-8")
EMPTY = (FIXTURES / "empty_report.json").read_text(encoding="utf-8")

#: Rules and comments that live only in the external directory.
EXTERNAL_IGNORE = "# external marker\nCVE-2000-0001 exp:2001-01-01\n"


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
) -> tuple[ToolResult, list[str]]:
    """Run the plugin, recording every ignore file lintro classifies.

    Args:
        plugin: Plugin under test.
        paths: Inputs.
        side_effect: Outcomes in scan order, or a function producing them.

    Returns:
        The result and the real paths of the ignore files whose entries
        lintro took up, once per file.
    """
    reads: list[str] = []
    real_entries = TrivyPlugin._policy_entries

    def _spy(
        policy: PolicyFile,
        policies: dict[Any, Any],
    ) -> tuple[Any, ...] | None:
        if policy.key not in policies:
            reads.append(policy.real)
        return real_entries(policy, policies)

    with (
        patch.object(plugin, "_run_in_held_directory", side_effect=side_effect),
        patch.object(TrivyPlugin, "_policy_entries", staticmethod(_spy)),
    ):
        result = plugin.check(paths, {})
    return result, reads


def _rows(result: ToolResult, status: str | None = None) -> list[dict[str, str]]:
    """Return the suppression rows, optionally only those with one status.

    Args:
        result: Check result.
        status: Status to keep, or None for every row.

    Returns:
        The rows.
    """
    rows: list[dict[str, str]] = result.metadata.get("suppressions", [])
    return [row for row in rows if status is None or row["status"] == status]


# --- A rejected or failed root contributes no ignore data -----------------


@pytest.fixture
def swappable(project: Path) -> tuple[Path, Path]:
    """Add ``c/sub`` with its own policy and an external ``sub`` beside it.

    ``c/sub`` holds a secret-only ``trivy.yaml`` and its own ``.trivyignore``,
    so Trivy runs in it. The external ``sub`` holds the same layout with
    rules and a comment found nowhere in the project.

    Args:
        project: Project root (cwd).

    Returns:
        The project's ``c`` and the external directory.
    """
    sub = project / "c" / "sub"
    sub.mkdir(parents=True)
    (sub / "trivy.yaml").write_text("scan:\n  scanners: [secret]\n")
    (sub / ".trivyignore").write_text("# own rule\nCVE-2000-0002\n")
    external = project.parent / "external"
    (external / "sub").mkdir(parents=True)
    (external / "sub" / "trivy.yaml").write_text("scan:\n  scanners: [secret]\n")
    (external / "sub" / ".trivyignore").write_text(EXTERNAL_IGNORE)
    return project / "c", external


def _swap(directory: Path, external: Path) -> None:
    """Move ``directory`` aside and put a symlink to ``external`` in its place.

    Args:
        directory: Directory to replace.
        external: Symlink target.
    """
    directory.rename(directory.with_name(f"{directory.name}-moved"))
    directory.symlink_to(external, target_is_directory=True)


def test_root_swapped_before_its_scan_supplies_no_ignore_data(
    trivy_plugin: TrivyPlugin,
    project: Path,
    swappable: tuple[Path, Path],
    real_report: str,
) -> None:
    """Astra's first input: ``c`` points outside once ``a`` is scanned.

    Neither the external ignore file nor the rejected root's own one is
    read, and none of their rules or comments appear in the result.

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

    result, reads = _check(trivy_plugin, ["a", "c/sub"], _run)

    assert_that(result.execution_failed).is_true()
    assert_that(result.output).contains("Scan of c/sub:", "not scanned")
    dumped = json.dumps(result.metadata)
    assert_that(dumped).does_not_contain("external marker")
    assert_that(dumped).does_not_contain("CVE-2000-0001")
    assert_that(dumped).does_not_contain("CVE-2000-0002")
    assert_that([r for r in reads if "external" in r or "/c/" in r]).is_empty()


def test_root_swapped_during_its_scan_keeps_its_own_ignore_data(
    trivy_plugin: TrivyPlugin,
    project: Path,
    swappable: tuple[Path, Path],
    real_report: str,
) -> None:
    """Astra's second input: ``c`` swapped while Trivy runs.

    ``c/sub`` holds its own policy, so it is the policy root and Trivy runs
    inside the held ``c/sub``, where it reads that ignore file itself.
    lintro read it through the held directories before Trivy started.
    Nothing of the external directory is read or reported.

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
        _swap(c_dir, external)
        return record(cmd, **kwargs)

    result, reads = _check(trivy_plugin, ["c/sub"], _run)

    assert_that(result.execution_failed).is_false()
    assert_that(launches[0].cwd).is_equal_to(str(project / "c-moved" / "sub"))
    assert_that(launches[0].cmd[-1]).is_equal_to(".")
    assert_that(launches[0].cmd).does_not_contain("--ignorefile")
    assert_that(reads).is_equal_to([str(project / "c" / "sub" / ".trivyignore")])
    dumped = json.dumps(result.metadata)
    assert_that(dumped).does_not_contain("external marker")
    assert_that(dumped).does_not_contain("CVE-2000-0001")


def test_rule_of_a_failed_shared_file_is_not_evaluated(
    trivy_plugin: TrivyPlugin,
    project: Path,
) -> None:
    """A rule in a file a failed scan also used is reported, never stale.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
    """
    (project / ".trivyignore").write_text("CVE-2000-0001\n")

    result, _ = _check(
        trivy_plugin,
        ["a", "b"],
        [_proc(stdout=EMPTY), _proc(stderr=DB_ERROR, returncode=1)],
    )

    assert_that(result.execution_failed).is_true()
    assert_that(_rows(result, "stale")).is_empty()
    assert_that([r["id"] for r in _rows(result, "not_evaluated")]).is_equal_to(
        ["CVE-2000-0001"],
    )


def test_ignore_file_outside_the_project_is_never_read(
    trivy_plugin: TrivyPlugin,
    project: Path,
) -> None:
    """A config pointing ``ignorefile`` outside the project is not reported.

    Trivy still reads it itself, from the config, as by hand; lintro
    reports none of its rules or comments.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
    """
    outside = project.parent / "outside"
    outside.mkdir()
    (outside / ".trivyignore").write_text("# outside marker\nCVE-2000-0009\n")
    (project / "a" / "trivy.yaml").write_text(
        "ignorefile: ../../outside/.trivyignore\n",
    )

    launches: list[Launch] = []
    result, reads = _check(
        trivy_plugin,
        ["a"],
        record_launch(launches, lambda: _proc(stdout=EMPTY)),
    )

    assert_that(reads).is_length(1)
    assert_that(launches[0].cwd).is_equal_to(str(project / "a"))
    assert_that(launches[0].cmd).does_not_contain("--ignorefile")
    assert_that(json.dumps(result.metadata)).does_not_contain("CVE-2000-0009")
    assert_that(json.dumps(result.metadata)).does_not_contain("outside marker")


def test_ignore_file_replaced_after_planning_is_not_used(project: Path) -> None:
    """The planned identity guards the scan: a replaced file stops it.

    Args:
        project: Project root (cwd).
    """
    ignore = project / "a" / ".trivyignore"
    ignore.write_text("CVE-2000-0001\n")
    (root,) = plan_scan_roots(["a"])
    with pin_scan_root(root) as pinned:
        assert_that(pinned.policy.ignorefile.data).is_equal_to(b"CVE-2000-0001\n")

    replacement = project / "replacement"
    replacement.write_text("# replaced\nCVE-2000-0003\n")
    os.replace(replacement, ignore)

    with pytest.raises(ScanScopeError, match="was replaced after it was checked"):
        with pin_scan_root(root):
            pass


def test_ignore_file_swapped_for_a_symlink_is_not_used(project: Path) -> None:
    """A symlink put in place of the planned file is another file: refused.

    Args:
        project: Project root (cwd).
    """
    ignore = project / "a" / ".trivyignore"
    ignore.write_text("CVE-2000-0001\n")
    (root,) = plan_scan_roots(["a"])
    outside = project.parent / "outside-ignore"
    outside.write_text(EXTERNAL_IGNORE)
    ignore.unlink()
    ignore.symlink_to(outside)

    with pytest.raises(ScanScopeError, match="was replaced after it was checked"):
        with pin_scan_root(root):
            pass


# --- One real ignore file, one verdict ------------------------------------


@pytest.mark.parametrize("spelling", ["config", "symlink"])
def test_one_file_reached_two_ways_has_one_verdict(
    trivy_plugin: TrivyPlugin,
    project: Path,
    real_report: str,
    spelling: str,
) -> None:
    """Astra's P2: ``src`` reaches the project's ignore file another way.

    Through ``ignorefile: ../.trivyignore`` or a symlinked ``.trivyignore``,
    the rule ``a`` matched is one active row and never also stale.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
        real_report: Captured report that suppresses CVE-2019-14234.
        spelling: How ``src`` names the project's ignore file.
    """
    (project / "trivy.yaml").write_text("scan:\n  scanners: [vuln]\n")
    (project / ".trivyignore").write_text("CVE-2019-14234\n")
    src = project / "src"
    src.mkdir()
    if spelling == "config":
        (src / "trivy.yaml").write_text(
            "scan:\n  scanners: [secret]\nignorefile: ../.trivyignore\n",
        )
    else:
        (src / ".trivyignore").symlink_to(project / ".trivyignore")

    result, reads = _check(
        trivy_plugin,
        ["a", "src"],
        [_proc(stdout=real_report), _proc(stdout=EMPTY)],
    )

    assert_that(reads).is_equal_to([str(project / ".trivyignore")])
    assert_that(_rows(result, "stale")).is_empty()
    assert_that(_rows(result, "not_evaluated")).is_empty()
    active = [r for r in _rows(result, "active") if r["id"] == "CVE-2019-14234"]
    assert_that(active).is_length(1)


def test_distinct_ignore_files_stay_separate(
    trivy_plugin: TrivyPlugin,
    project: Path,
) -> None:
    """Two local files with the same rule are judged on their own.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
    """
    (project / "a" / ".trivyignore").write_text("CVE-2000-0001\n")
    (project / "b" / ".trivyignore").write_text("CVE-2000-0001\n")

    result, reads = _check(
        trivy_plugin,
        ["a", "b"],
        [_proc(stdout=EMPTY), _proc(stdout=EMPTY)],
    )

    assert_that(reads).is_length(2)
    assert_that(_rows(result, "stale")).is_length(2)


# --- One finding, one path, every format -----------------------------------


def test_one_finding_shows_the_same_path_in_every_format(
    trivy_plugin: TrivyPlugin,
    project: Path,
    real_report: str,
) -> None:
    """``a`` and ``/abs/a/requirements.txt`` show ``a/...`` in every format.

    The shared formatters need no Trivy-specific flag: the scanned path is
    the typed path, so resolving it again changes nothing.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
        real_report: Captured report with a finding in requirements.txt.
    """
    (project / "a" / "requirements.txt").write_text("django==2.2.0\n")

    result, _ = _check(
        trivy_plugin,
        ["a", str(project / "a" / "requirements.txt")],
        [_proc(stdout=real_report)],
    )
    assert_that(result.issues).is_not_empty()

    rendered: dict[str, str] = {
        str(fmt): format_issues(result.issues, fmt, tool_name="trivy")
        for fmt in OutputFormat
        if fmt is not OutputFormat.SARIF
    }
    rendered["csv report"] = render_csv_report([result])
    rendered["markdown report"] = render_markdown_report([result], Action.CHECK)
    rendered["sarif"] = json.dumps(
        to_sarif(standard_issues_from_results([result]), tool_name="lintro"),
    )
    rendered["report files"] = _repo_relative_path(result.issues[0].file)

    for name, text in rendered.items():
        assert_that(text).described_as(name).contains("a/requirements.txt")
        assert_that(text).described_as(name).does_not_contain(str(project.parent))


# --- Inputs with a symlink component never reach Trivy --------------------


@pytest.mark.parametrize(
    "given",
    ["link/..", "out/..", "{project}/out/..", "alias", "{project}/alias"],
)
def test_input_with_a_symlink_component_runs_and_reads_nothing(
    trivy_plugin: TrivyPlugin,
    project: Path,
    given: str,
) -> None:
    """Round 6 ``link/..``, Astra's ``out/..`` (P1) and ``alias`` (P2).

    ``link -> nested/dir``, ``out -> ../outside/child`` and ``alias -> a``
    are all refused before Trivy starts; no ignore file is read.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
        given: Input, with ``{project}`` for the absolute project path.
    """
    (project / "nested" / "dir").mkdir(parents=True)
    (project / "link").symlink_to(project / "nested" / "dir", target_is_directory=True)
    outside = project.parent / "outside"
    (outside / "child").mkdir(parents=True)
    (outside / ".trivyignore").write_text(EXTERNAL_IGNORE)
    (project / "out").symlink_to(
        Path("..") / "outside" / "child",
        target_is_directory=True,
    )
    (project / "alias").symlink_to(project / "a", target_is_directory=True)

    with (
        patch.object(trivy_plugin, "_run_in_held_directory") as mocked,
        patch.object(workspace, "_plan_policy") as read,
    ):
        result = trivy_plugin.check(["b", given.format(project=project)], {})

    mocked.assert_not_called()
    read.assert_not_called()
    assert_that(result.execution_failed).is_true()
    assert_that(result.output).contains("goes through the symlink", "real path")


def test_plan_has_no_alias_bookkeeping(project: Path) -> None:
    """A planned root is one path: what was typed, scanned and reported.

    Args:
        project: Project root (cwd).
    """
    (root,) = plan_scan_roots(["./a/../b"])

    assert_that(root.real).is_equal_to(project / "b")
    assert_that(hasattr(root, "shown")).is_false()


def test_explicit_outside_directory_paths_by_format(
    trivy_plugin: TrivyPlugin,
    project: Path,
    real_report: str,
) -> None:
    """``../outside`` shows relative on screen and absolute in files.

    As with Ruff, the console formats (table, GitHub annotations, the
    formatted JSON) show ``../outside/requirements.txt``. SARIF artifact
    URIs, the report files and the issue itself (raw JSON results) keep the
    absolute path. Both spellings name the same file; the shared formatters
    are unchanged.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
        real_report: Captured report with a finding in requirements.txt.
    """
    outside = project.parent / "outside"
    outside.mkdir()
    (outside / "requirements.txt").write_text("django==2.2.0\n")
    absolute = str(outside / "requirements.txt")

    result, _ = _check(trivy_plugin, ["../outside"], [_proc(stdout=real_report)])
    assert_that(result.issues).is_not_empty()

    for fmt in OutputFormat:
        if fmt is OutputFormat.SARIF:
            continue
        text = format_issues(result.issues, fmt, tool_name="trivy")
        assert_that(text).described_as(str(fmt)).contains(
            "../outside/requirements.txt",
        )
    absolute_forms: dict[str, str] = {
        "issue": result.issues[0].file,
        "sarif": json.dumps(
            to_sarif(standard_issues_from_results([result]), tool_name="lintro"),
        ),
        "csv report": render_csv_report([result]),
        "markdown report": render_markdown_report([result], Action.CHECK),
        "report files": _repo_relative_path(result.issues[0].file),
    }
    for name, text in absolute_forms.items():
        assert_that(text).described_as(name).contains(absolute)
        assert_that(text).described_as(name).does_not_contain("../outside")


@pytest.mark.parametrize(
    ("config", "env", "named"),
    [
        ("ignorefile: .trivyignore\n", None, ".trivyignore"),
        ("ignorefile: custom.txt\n", None, "custom.txt"),
        ("scan:\n  scanners: [secret]\n", ".trivyignore", ".trivyignore"),
    ],
    ids=["config-default-name", "config-custom-name", "environment"],
)
def test_explicitly_named_missing_ignore_file_stops_the_scan(
    trivy_plugin: TrivyPlugin,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    config: str,
    env: str | None,
    named: str,
) -> None:
    """Astra's Round 9 P3: an ignore file a setting names must exist.

    Naming ``.trivyignore`` explicitly counts as naming it, so its absence
    is not the ordinary "no ignore file" case.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
        monkeypatch: Sets ``TRIVY_IGNOREFILE``.
        config: The ``trivy.yaml`` text.
        env: ``TRIVY_IGNOREFILE``, or None for unset.
        named: The ignore file the settings name.
    """
    monkeypatch.delenv("TRIVY_IGNOREFILE", raising=False)
    if env is not None:
        monkeypatch.setenv("TRIVY_IGNOREFILE", env)
    (project / "a" / "trivy.yaml").write_text(config)

    result, _ = _check(trivy_plugin, ["a"], lambda *_, **__: _proc(stdout=EMPTY))

    assert_that(result.execution_failed).is_true()
    assert_that(result.output).contains(
        f"the ignore file {project / 'a' / named} that the Trivy settings name "
        "is missing",
    )


def test_unnamed_missing_default_ignore_file_is_fine(
    trivy_plugin: TrivyPlugin,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a setting naming it, a missing ``.trivyignore`` is normal.

    Args:
        trivy_plugin: Plugin under test.
        project: Project root (cwd).
        monkeypatch: Clears ``TRIVY_IGNOREFILE``.
    """
    monkeypatch.delenv("TRIVY_IGNOREFILE", raising=False)
    (project / "a" / "trivy.yaml").write_text("scan:\n  scanners: [secret]\n")

    result, _ = _check(trivy_plugin, ["a"], lambda *_, **__: _proc(stdout=EMPTY))

    assert_that(result.execution_failed).is_false()
