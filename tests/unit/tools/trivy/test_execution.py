"""Tests for how the Trivy plugin runs Trivy and reads its verdict."""

from __future__ import annotations

import subprocess  # nosec B404 - only for TimeoutExpired in a mocked run
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.enums.action import Action
from lintro.models.core.subprocess_result import SubprocessResult
from lintro.tools.trivy.definition import TrivyPlugin
from lintro.tools.trivy.workspace import scan_argument
from lintro.utils.meaningful_run import baseline_is_eligible

from .conftest import FIXTURES, Launch, RunTrivy, record_launch


def test_command_is_pure_pass_through(run_trivy: RunTrivy, tmp_path: Path) -> None:
    """Only output flags are added; Trivy reads the user's policy itself.

    With no policy above it, the scan directory is its own policy root:
    Trivy starts inside it and scans ``.``. lintro adds no config, ignore,
    scanner, severity, skip or exit-code flag.

    Args:
        run_trivy: Runs the plugin with a canned process.
        tmp_path: Scanned directory.
    """
    _, cmd, cwd = run_trivy(stdout=(FIXTURES / "empty_report.json").read_text())

    assert_that(cmd[:2]).is_equal_to(["trivy", "fs"])
    assert_that(cmd).contains("--format", "json", "--quiet", "--show-suppressed")
    assert_that(cmd[-1]).is_equal_to(".")
    for flag in (
        "--config",
        "--ignorefile",
        "--scanners",
        "--severity",
        "--skip-dirs",
        "--exit-code",
    ):
        assert_that(cmd).does_not_contain(flag)
    assert_that(cwd).is_equal_to(str(tmp_path.resolve()))


def test_project_policy_reaches_a_subdirectory_scan(
    trivy_plugin: TrivyPlugin,
    tmp_path: Path,
) -> None:
    """A subdirectory scan runs from the project's policy directory.

    Trivy starts in the held directory that holds ``trivy.yaml`` and scans
    the subdirectory by its relative path, as by hand, so the config and
    every file it references resolve where they do natively.

    Args:
        trivy_plugin: Plugin under test.
        tmp_path: Project root.
    """
    (tmp_path / ".git").mkdir()
    (tmp_path / "trivy.yaml").write_text("scan:\n  scanners: [vuln]\n")
    (tmp_path / ".trivyignore").write_text("CVE-2019-14234\n")
    sub = tmp_path / "service" / "api"
    sub.mkdir(parents=True)
    launches: list[Launch] = []
    empty = (FIXTURES / "empty_report.json").read_text()

    with patch.object(
        trivy_plugin,
        "_run_in_held_directory",
        side_effect=record_launch(
            launches,
            lambda: SubprocessResult(
                returncode=0,
                stdout=empty,
                stderr="",
                output=empty,
            ),
        ),
    ):
        trivy_plugin.check([str(sub)], {})

    (launch,) = launches
    assert_that(launch.cwd).is_equal_to(str(tmp_path.resolve()))
    assert_that(launch.cmd[-2:]).is_equal_to(["--", "./service/api"])
    assert_that(launch.cmd).does_not_contain("--config")
    assert_that(launch.cmd).does_not_contain("--ignorefile")


def test_no_temporary_policy_copies(
    run_trivy: RunTrivy,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nothing is written to a temporary directory for Trivy's policy.

    Args:
        run_trivy: Runs the plugin with a canned process.
        tmp_path: Scanned directory.
        monkeypatch: Points the temporary directory at a watched one.
    """
    (tmp_path / "trivy.yaml").write_text("scan:\n  scanners: [secret]\n")
    (tmp_path / ".trivyignore").write_text("CVE-2019-14234\n")
    watched = tmp_path.parent / f"{tmp_path.name}-tmp"
    watched.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(watched))

    run_trivy(stdout=(FIXTURES / "empty_report.json").read_text())

    assert_that(list(watched.iterdir())).is_empty()


def test_scan_directory_moved_during_the_scan_is_incomplete(
    trivy_plugin: TrivyPlugin,
    tmp_path: Path,
) -> None:
    """A target that no longer leads to the held directory has no verdict.

    Args:
        trivy_plugin: Plugin under test.
        tmp_path: Project root.
    """
    (tmp_path / ".git").mkdir()
    (tmp_path / "trivy.yaml").write_text("scan:\n  scanners: [secret]\n")
    sub = tmp_path / "service"
    sub.mkdir()
    report = (FIXTURES / "fs_report.json").read_text()

    def _run(cmd: list[str], **_: object) -> SubprocessResult:
        sub.rename(tmp_path / "service-old")
        sub.mkdir()
        return SubprocessResult(returncode=0, stdout=report, stderr="", output="")

    with patch.object(trivy_plugin, "_run_in_held_directory", side_effect=_run):
        result = trivy_plugin.check([str(sub)], {})

    assert_that(result.execution_failed).is_true()
    assert_that(result.issues_count).is_equal_to(0)
    assert_that(result.output).contains("was moved or replaced while Trivy scanned")


def test_dot_trivy_yaml_is_passed_with_config(
    run_trivy: RunTrivy,
    tmp_path: Path,
) -> None:
    """``.trivy.yaml``, which Trivy does not look for, is passed explicitly.

    Args:
        run_trivy: Runs the plugin with a canned process.
        tmp_path: Project root.
    """
    (tmp_path / ".trivy.yaml").write_text("severity: [HIGH]\n")

    _, cmd, _ = run_trivy(stdout=(FIXTURES / "empty_report.json").read_text())

    assert_that(cmd).contains("--config")
    assert_that(cmd[cmd.index("--config") + 1]).is_equal_to(".trivy.yaml")


def test_findings_fail_the_check(run_trivy: RunTrivy, real_report: str) -> None:
    """Unsuppressed findings make the check fail with every finding kept.

    Args:
        run_trivy: Runs the plugin with a canned process.
        real_report: Captured Trivy report.
    """
    result, _, _ = run_trivy(stdout=real_report)

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(4)
    assert_that(result.execution_failed).is_false()
    assert_that(result.findings_complete).is_true()
    codes = {issue.rule_id for issue in result.issues}  # type: ignore[attr-defined]
    assert_that(codes).contains("CVE-2019-19844", "DS-0001", "github-pat")


def test_clean_report_passes(run_trivy: RunTrivy) -> None:
    """A report without Results is a clean, complete pass."""
    result, _, _ = run_trivy(stdout=(FIXTURES / "empty_report.json").read_text())

    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)
    assert_that(result.execution_failed).is_false()


def test_user_exit_code_with_findings_is_a_verdict(
    run_trivy: RunTrivy,
    real_report: str,
) -> None:
    """A non-zero exit from ``exit-code`` in trivy.yaml beside findings is complete.

    Args:
        run_trivy: Runs the plugin with a canned process.
        real_report: Captured Trivy report.
    """
    result, _, _ = run_trivy(stdout=real_report, returncode=1)

    assert_that(result.execution_failed).is_false()
    assert_that(result.issues_count).is_equal_to(4)


def test_missing_database_fails_closed(run_trivy: RunTrivy) -> None:
    """A missing vulnerability database is an incomplete run, never a pass."""
    stderr = (FIXTURES / "db_skip_update_first_run.stderr").read_text()

    result, _, _ = run_trivy(stderr=stderr, returncode=1)

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.findings_complete).is_false()
    assert_that(result.inspected_files).is_none()
    assert_that(
        baseline_is_eligible(
            action=Action.CHECK,
            dry_run_preview=False,
            tool_results=[result],
        ),
    ).is_false()
    assert_that(result.output).contains(
        "vulnerability database",
        "trivy fs --download-db-only",
        "TRIVY_CACHE_DIR",
        "--skip-db-update cannot be specified on the first run",
    )


def test_database_download_failure_fails_closed(run_trivy: RunTrivy) -> None:
    """An offline run that cannot download the database fails closed."""
    stderr = (FIXTURES / "db_download_failed.stderr").read_text()

    result, _, _ = run_trivy(stderr=stderr, returncode=1)

    assert_that(result.execution_failed).is_true()
    assert_that(result.output).contains("lintro does not bundle the database")


def test_no_report_without_database_error_fails_closed(run_trivy: RunTrivy) -> None:
    """Any run without a report is incomplete, naming the exit code."""
    result, _, _ = run_trivy(stderr="FATAL\tFatal error\tboom", returncode=1)

    assert_that(result.execution_failed).is_true()
    assert_that(result.output).contains("printed no report (exit code 1)", "boom")


def test_report_with_output_redirected_away_fails_closed(run_trivy: RunTrivy) -> None:
    """Exit 0 with empty stdout (``output:`` set in trivy.yaml) is not a pass."""
    result, _, _ = run_trivy(stdout="", returncode=0)

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()


def test_error_exit_without_findings_fails_closed(run_trivy: RunTrivy) -> None:
    """A clean report beside an unexplained error exit is incomplete."""
    result, _, _ = run_trivy(
        stdout=(FIXTURES / "empty_report.json").read_text(),
        stderr="ERROR something went wrong",
        returncode=2,
    )

    assert_that(result.execution_failed).is_true()
    assert_that(result.output).contains("exit code 2", "something went wrong")


def test_malformed_report_fails_closed_keeping_findings(run_trivy: RunTrivy) -> None:
    """A report with unreadable entries is incomplete but keeps real findings."""
    stdout = (
        '{"SchemaVersion": 2, "Results": [{"Target": "go.mod", '
        '"Vulnerabilities": [{"VulnerabilityID": "CVE-1"}, {"x": 1}]}]}'
    )

    result, _, _ = run_trivy(stdout=stdout)

    assert_that(result.execution_failed).is_true()
    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.parse_failures_count).is_equal_to(1)


def test_timeout_is_reported(trivy_plugin: TrivyPlugin, tmp_path: Path) -> None:
    """A Trivy run past its timeout is reported as timed out.

    Args:
        trivy_plugin: Plugin under test.
        tmp_path: Scanned directory.
    """
    with patch.object(
        trivy_plugin,
        "_run_in_held_directory",
        side_effect=subprocess.TimeoutExpired(cmd="trivy", timeout=1),
    ):
        result = trivy_plugin.check([str(tmp_path)], {"timeout": 1})

    assert_that(result.success).is_false()
    assert_that(result.timed_out).is_true()


def test_findings_under_excluded_paths_are_dropped(
    trivy_plugin: TrivyPlugin,
    run_trivy: RunTrivy,
    real_report: str,
) -> None:
    """Lintro's exclusion set applies to the targets Trivy reports.

    Args:
        trivy_plugin: Plugin under test.
        run_trivy: Runs the plugin with a canned process.
        real_report: Captured Trivy report.
    """
    trivy_plugin.exclude_patterns = ["creds.ini", "Dockerfile"]

    result, _, _ = run_trivy(stdout=real_report)

    files = {issue.file for issue in result.issues}
    assert_that(files).does_not_contain("creds.ini")
    assert_that(files).does_not_contain("Dockerfile")
    assert_that(result.issues_count).is_equal_to(2)


def test_build_without_a_launcher_is_refused_and_incomplete(
    trivy_plugin: TrivyPlugin,
    tmp_path: Path,
) -> None:
    """A build that cannot start the launcher says so; the run has no verdict.

    Args:
        trivy_plugin: Plugin under test.
        tmp_path: Scanned directory.
    """
    with (
        patch(
            "lintro.tools.trivy.definition.running_compiled",
            return_value=True,
        ),
        patch("lintro.utils.fd_exec._compiled_self", None),
    ):
        result = trivy_plugin.check([str(tmp_path)], {})

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.output).contains("Trivy cannot be started")
    assert_that(result.output).contains("Docker image")


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        pytest.param(".", ".", id="root"),
        pytest.param("--help", "./--help", id="option-like"),
        pytest.param("-v/sub", "./-v/sub", id="option-like-nested"),
        pytest.param("src", "./src", id="plain"),
        pytest.param("..dots", "./..dots", id="dot-led-name"),
    ],
)
def test_scan_target_never_reads_as_an_option(target: str, expected: str) -> None:
    """A relative target keeps its ``./`` and follows ``--``.

    Args:
        target: Target relative to the policy root.
        expected: What Trivy's command line names.
    """
    assert_that(scan_argument(target)).is_equal_to(expected)
