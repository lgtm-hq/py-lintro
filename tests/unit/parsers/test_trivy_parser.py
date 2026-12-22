"""Tests for the Trivy JSON parser and ignore-file parser.

The report fixture is real ``trivy fs --format json --show-suppressed`` output
(trivy 0.77.0) over a requirements file, a Dockerfile and a credentials file,
trimmed to a few findings per array. The ``.stderr`` fixtures are what trivy
0.77.0 printed when its vulnerability database was missing.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.enums.severity_level import SeverityLevel
from lintro.parsers.trivy import (
    SuppressionStatus,
    TrivyFindingType,
    classify_suppressions,
    extract_trivy_payload,
    parse_suppressions,
    parse_trivy_output,
    parse_trivy_report,
)
from lintro.tools.trivy import is_db_error
from lintro.utils.yaml_loader import safe_load

FIXTURES = Path(__file__).parent / "trivy_fixtures"
SAMPLES = (
    Path(__file__).resolve().parents[3]
    / "test_samples"
    / "tools"
    / "security"
    / "trivy"
)


@pytest.fixture
def real_report() -> str:
    """Return the captured Trivy report.

    Returns:
        The report text.
    """
    return (FIXTURES / "fs_report.json").read_text(encoding="utf-8")


def test_parses_every_finding_array(real_report: str) -> None:
    """Vulnerabilities, misconfigurations and secrets all become issues.

    Args:
        real_report: Captured Trivy report.
    """
    report = parse_trivy_report(real_report)

    assert_that(report).is_not_none()
    assert report is not None
    kinds = [issue.finding_type for issue in report.issues]
    assert_that(kinds).contains(
        TrivyFindingType.VULNERABILITY,
        TrivyFindingType.MISCONFIGURATION,
        TrivyFindingType.SECRET,
    )
    assert_that(report.issues).is_length(4)
    assert_that(report.malformed).is_equal_to(0)


def test_vulnerability_keeps_native_fields(real_report: str) -> None:
    """A vulnerability keeps the fields SARIF would drop or flatten.

    Args:
        real_report: Captured Trivy report.
    """
    issues = parse_trivy_output(real_report)
    vuln = next(i for i in issues if i.rule_id == "CVE-2019-19844")

    assert_that(vuln.file).is_equal_to("requirements.txt")
    assert_that(vuln.package_name).is_equal_to("django")
    assert_that(vuln.installed_version).is_equal_to("2.2.0")
    assert_that(vuln.fixed_version).is_equal_to("1.11.27, 2.2.9, 3.0.1")
    assert_that(vuln.severity).is_equal_to("CRITICAL")
    assert_that(vuln.cvss_score).is_equal_to(9.8)
    assert_that(vuln.vendor_ids).contains("GHSA-vfq6-hq5r-27r6")
    assert_that(vuln.primary_url).ends_with("cve-2019-19844")
    assert_that(vuln.references).is_not_empty()
    assert_that(vuln.title).contains("account takeover")
    assert_that(vuln.get_severity()).is_equal_to(SeverityLevel.ERROR)
    assert_that(vuln.message).starts_with("[CVE-2019-19844] django@2.2.0 (fix: ")


def test_misconfiguration_and_secret_have_lines(real_report: str) -> None:
    """Misconfigurations and secrets point at the line Trivy reported.

    Args:
        real_report: Captured Trivy report.
    """
    issues = parse_trivy_output(real_report)
    misconfig = next(i for i in issues if i.rule_id == "DS-0001")
    secret = next(i for i in issues if i.rule_id == "github-pat")

    assert_that(misconfig.file).is_equal_to("Dockerfile")
    assert_that(misconfig.line).is_equal_to(1)
    assert_that(misconfig.resolution).is_not_empty()
    assert_that(secret.file).is_equal_to("creds.ini")
    assert_that(secret.line).is_equal_to(3)
    assert_that(secret.message).does_not_contain("****")


def test_suppressed_findings_are_reported_not_dropped(real_report: str) -> None:
    """Findings suppressed by .trivyignore come back with their source.

    Args:
        real_report: Captured Trivy report.
    """
    report = parse_trivy_report(real_report)
    assert report is not None
    by_id = {s.rule_id: s for s in report.suppressed}

    assert_that(by_id).contains_key("CVE-2019-14234", "DS-0002")
    vuln = by_id["CVE-2019-14234"]
    assert_that(vuln.source).is_equal_to(".trivyignore")
    assert_that(vuln.status).is_equal_to("ignored")
    assert_that(vuln.target).is_equal_to("requirements.txt")
    assert_that(vuln.aliases).contains("CVE-2019-14234", "GHSA-6R97-CJ55-9HRQ")
    assert_that(by_id["DS-0002"].aliases).contains("DS002", "AVD-DS-0002")
    issue_ids = [i.rule_id for i in report.issues]
    assert_that(issue_ids).does_not_contain("CVE-2019-14234")
    assert_that(issue_ids).does_not_contain("DS-0002")


def test_clean_report_without_results_is_a_verdict() -> None:
    """Trivy omits Results when it finds nothing; that is a clean report."""
    report = parse_trivy_report((FIXTURES / "empty_report.json").read_text())

    assert_that(report).is_not_none()
    assert report is not None
    assert_that(report.issues).is_empty()
    assert_that(report.malformed).is_equal_to(0)


@pytest.mark.parametrize(
    "output",
    [None, "", "   ", "not json", "[1, 2]", '{"Results": []}', "{broken"],
    ids=["none", "empty", "blank", "text", "array", "no-schema", "truncated"],
)
def test_output_without_a_report_is_none(output: str | None) -> None:
    """Anything that is not a Trivy report yields no report at all.

    Args:
        output: Candidate standard output.
    """
    assert_that(parse_trivy_report(output)).is_none()
    assert_that(parse_trivy_output(output)).is_empty()


def test_malformed_entries_are_counted() -> None:
    """Unreadable results and findings are counted, readable ones kept."""
    payload = {
        "SchemaVersion": 2,
        "Results": [
            "not-an-object",
            {
                "Target": "go.mod",
                "Vulnerabilities": [{"PkgName": "x"}, {"VulnerabilityID": "CVE-1"}],
                "Secrets": "oops",
                "ExperimentalModifiedFindings": [{"Type": "unknown"}],
            },
        ],
    }
    report = parse_trivy_report(json.dumps(payload))

    assert report is not None
    assert_that([i.rule_id for i in report.issues]).is_equal_to(["CVE-1"])
    assert_that(report.malformed).is_equal_to(4)


def test_passing_misconfiguration_is_not_a_finding() -> None:
    """A PASS misconfiguration (--include-non-failures) is neither issue nor error."""
    payload = {
        "SchemaVersion": 2,
        "Results": [
            {
                "Target": "Dockerfile",
                "Misconfigurations": [
                    {"ID": "DS-0005", "Status": "PASS", "Severity": "LOW"},
                ],
            },
        ],
    }
    report = parse_trivy_report(json.dumps(payload))

    assert report is not None
    assert_that(report.issues).is_empty()
    assert_that(report.malformed).is_equal_to(0)


def test_license_findings_are_parsed() -> None:
    """License findings (license scanner on in trivy.yaml) become issues."""
    payload = {
        "SchemaVersion": 2,
        "Results": [
            {
                "Target": "Python",
                "Class": "license",
                "Licenses": [
                    {
                        "Severity": "HIGH",
                        "Category": "restricted",
                        "PkgName": "somepkg",
                        "FilePath": "requirements.txt",
                        "Name": "GPL-3.0-only",
                        "Link": "https://spdx.org/licenses/GPL-3.0-only.html",
                    },
                ],
            },
        ],
    }
    issues = parse_trivy_output(json.dumps(payload))

    assert_that(issues).is_length(1)
    assert_that(issues[0].finding_type).is_equal_to(TrivyFindingType.LICENSE)
    assert_that(issues[0].file).is_equal_to("requirements.txt")
    assert_that(issues[0].message).contains("GPL-3.0-only", "somepkg")


def test_payload_after_log_lines_is_found(real_report: str) -> None:
    """A report preceded by a log line is still decoded.

    Args:
        real_report: Captured Trivy report.
    """
    data = extract_trivy_payload(f"2026-12-22T05:00:00Z INFO note\n{real_report}")

    assert_that(data).is_not_none()


@pytest.mark.parametrize(
    "fixture",
    ["db_skip_update_first_run.stderr", "db_download_failed.stderr"],
)
def test_missing_database_errors_are_recognised(fixture: str) -> None:
    """Real missing-database messages are recognised as database failures.

    Args:
        fixture: Captured standard error file.
    """
    stderr = (FIXTURES / fixture).read_text(encoding="utf-8")

    assert_that(parse_trivy_report("")).is_none()
    assert_that(is_db_error(stderr)).is_true()


def test_unrelated_fatal_error_is_not_a_database_error() -> None:
    """Other fatal errors are not mistaken for a missing database."""
    stderr = "FATAL\tFatal error\tfilesystem scan error: lstat /nope: no such file"

    assert_that(is_db_error(stderr)).is_false()


def test_parse_text_ignorefile_with_comments_and_expiry() -> None:
    """The sample .trivyignore yields ids, expiries and comment reasons."""
    entries = parse_suppressions(SAMPLES / "trivyignore_sample", load_yaml=safe_load)

    assert_that([e.id for e in entries]).is_equal_to(
        ["CVE-2019-14234", "CVE-2019-19844", "CVE-2000-0001"],
    )
    assert_that(entries[0].expires).is_equal_to(date(2099, 12, 31))
    assert_that(entries[0].reason).contains("Django upgrade")
    assert_that(entries[2].expires).is_none()


def test_parse_yaml_ignorefile(tmp_path: Path) -> None:
    """The .trivyignore.yaml format is read across its sections.

    Args:
        tmp_path: Temporary directory.
    """
    path = tmp_path / ".trivyignore.yaml"
    path.write_text(
        "vulnerabilities:\n"
        "  - id: CVE-2022-40897\n"
        "    statement: Accepted risk\n"
        "    expired_at: 2023-09-01\n"
        "misconfigurations:\n"
        "  - id: AVD-DS-0002\n"
        "secrets:\n"
        "  - id: aws-access-key-id\n",
        encoding="utf-8",
    )

    entries = parse_suppressions(path, load_yaml=safe_load)

    assert_that([e.id for e in entries]).is_equal_to(
        ["CVE-2022-40897", "AVD-DS-0002", "aws-access-key-id"],
    )
    assert_that(entries[0].reason).is_equal_to("Accepted risk")
    assert_that(entries[0].expires).is_equal_to(date(2023, 9, 1))


@pytest.mark.parametrize(
    "content",
    ["", ": : not yaml : [", "- just\n- a list\n"],
    ids=["empty", "invalid", "list"],
)
def test_unreadable_yaml_ignorefile_has_no_entries(
    tmp_path: Path,
    content: str,
) -> None:
    """An unreadable YAML ignore file yields no entries.

    Args:
        tmp_path: Temporary directory.
        content: File contents.
    """
    path = tmp_path / ".trivyignore.yaml"
    path.write_text(content, encoding="utf-8")

    assert_that(parse_suppressions(path, load_yaml=safe_load)).is_empty()


def test_missing_ignorefile_has_no_entries(tmp_path: Path) -> None:
    """A missing ignore file yields no entries.

    Args:
        tmp_path: Temporary directory.
    """
    assert_that(
        parse_suppressions(tmp_path / ".trivyignore", load_yaml=safe_load),
    ).is_empty()


def test_classify_active_stale_expired(real_report: str) -> None:
    """Entries are active, stale or expired against the suppressed findings.

    Args:
        real_report: Captured Trivy report.
    """
    report = parse_trivy_report(real_report)
    assert report is not None
    entries = parse_suppressions(SAMPLES / "trivyignore_sample", load_yaml=safe_load)

    classified = classify_suppressions(
        entries,
        report.suppressed,
        today=date(2026, 12, 22),
    )

    assert_that({c.entry.id: c.status for c in classified}).is_equal_to(
        {
            "CVE-2019-14234": SuppressionStatus.ACTIVE,
            "CVE-2019-19844": SuppressionStatus.EXPIRED,
            "CVE-2000-0001": SuppressionStatus.STALE,
        },
    )
