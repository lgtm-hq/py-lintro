"""Findings suppressed by .trivyignore are reported with a status."""

from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.parsers.trivy import parse_suppressions, parse_trivy_report
from lintro.tools.trivy import resolve_ignorefile, suppression_rows
from lintro.utils.yaml_loader import safe_load

from .conftest import FIXTURES, RunTrivy

SAMPLES = (
    Path(__file__).resolve().parents[4]
    / "test_samples"
    / "tools"
    / "security"
    / "trivy"
)


def test_suppressed_findings_are_in_metadata(
    run_trivy: RunTrivy,
    real_report: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every suppressed finding appears as an active suppression row.

    Args:
        run_trivy: Runs the plugin with a canned process.
        real_report: Captured Trivy report.
        tmp_path: Scanned directory.
        monkeypatch: Runs from the scanned directory.
    """
    (tmp_path / ".trivyignore").write_text("CVE-2019-14234\nDS002\n")
    monkeypatch.chdir(tmp_path)

    result, _, _ = run_trivy(stdout=real_report)

    rows = result.metadata["suppressions"]
    active = {row["id"]: row for row in rows if row["status"] == "active"}
    assert_that(active).contains_key("CVE-2019-14234", "DS-0002")
    assert_that(active["CVE-2019-14234"]["source"]).is_equal_to(".trivyignore")
    assert_that(active["CVE-2019-14234"]["target"]).is_equal_to("requirements.txt")
    assert_that(active["DS-0002"]["finding_type"]).is_equal_to("misconfiguration")
    # Suppressed findings are reported, but they do not fail the check alone.
    issue_ids = {issue.rule_id for issue in result.issues}  # type: ignore[attr-defined]
    assert_that(issue_ids).does_not_contain("CVE-2019-14234")
    assert_that(issue_ids).does_not_contain("DS-0002")


def test_stale_and_expired_entries_are_flagged(
    real_report: str,
    tmp_path: Path,
) -> None:
    """Entries matching nothing are stale; lapsed ones are expired.

    Args:
        real_report: Captured Trivy report.
        tmp_path: Directory holding the ignore file.
    """
    ignorefile = tmp_path / ".trivyignore"
    shutil.copy(SAMPLES / "trivyignore_sample", ignorefile)
    report = parse_trivy_report(real_report)
    assert report is not None

    rows = suppression_rows(
        suppressed=report.suppressed,
        entries=parse_suppressions(ignorefile, load_yaml=safe_load),
        source=ignorefile.name,
        today=date(2026, 12, 22),
    )

    statuses = {(row["id"], row["status"]) for row in rows}
    assert_that(statuses).contains(
        ("CVE-2019-14234", "active"),
        ("DS-0002", "active"),
        ("CVE-2019-19844", "expired"),
        ("CVE-2000-0001", "stale"),
    )
    cve = next(row for row in rows if row["id"] == "CVE-2019-14234")
    assert_that(cve["ignore_until"]).is_equal_to("2099-12-31")
    assert_that(cve["reason"]).contains("Django upgrade")


def test_suppression_without_ignore_entry_uses_trivy_reason(
    real_report: str,
    tmp_path: Path,
) -> None:
    """A finding suppressed by another source (VEX) still gets a row.

    Args:
        real_report: Captured Trivy report.
        tmp_path: Unused; kept for fixture parity.
    """
    report = parse_trivy_report(real_report)
    assert report is not None

    rows = suppression_rows(
        suppressed=report.suppressed,
        entries=[],
        source=".trivyignore",
    )

    assert_that(rows).is_length(2)
    assert_that([row["status"] for row in rows]).is_equal_to(["active", "active"])
    assert_that(rows[0]["reason"]).is_not_empty()


def test_ignorefile_follows_trivy_config(tmp_path: Path) -> None:
    """The ignore file lintro classifies is the one trivy.yaml names.

    Args:
        tmp_path: Project root.
    """
    config = tmp_path / "trivy.yaml"
    config.write_text("ignorefile: policy/.trivyignore.yaml\n")

    assert_that(resolve_ignorefile(tmp_path, config)).is_equal_to(
        tmp_path / "policy" / ".trivyignore.yaml",
    )
    assert_that(resolve_ignorefile(tmp_path, None)).is_equal_to(
        tmp_path / ".trivyignore",
    )


def test_unreadable_trivy_config_falls_back_to_default(tmp_path: Path) -> None:
    """An unreadable trivy.yaml leaves Trivy's default ignore file.

    Args:
        tmp_path: Project root.
    """
    config = tmp_path / "trivy.yaml"
    config.write_text(": : [ not yaml\n")

    assert_that(resolve_ignorefile(tmp_path, config)).is_equal_to(
        tmp_path / ".trivyignore",
    )


def test_suppression_table_names_the_trivy_source(
    run_trivy: RunTrivy,
    real_report: str,
    tmp_path: Path,
) -> None:
    """The console table says the rows came from .trivyignore.

    Args:
        run_trivy: Runs the plugin with a canned process.
        real_report: Captured Trivy report.
        tmp_path: Scanned directory.
    """
    from lintro.utils.result_formatters import _print_suppression_table

    (tmp_path / ".trivyignore").write_text("CVE-2019-14234\n")
    result, _, _ = run_trivy(stdout=real_report)
    lines: list[str] = []

    _print_suppression_table(
        lambda text="": lines.append(text),
        result.metadata,
    )

    assert_that("\n".join(lines)).contains("Suppressed Findings (via .trivyignore)")
    assert_that(FIXTURES.is_dir()).is_true()
