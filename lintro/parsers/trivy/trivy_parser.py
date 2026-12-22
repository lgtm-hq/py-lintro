"""Parser for Trivy's native JSON report (``trivy fs --format json``).

Native JSON is used instead of Trivy's SARIF because SARIF drops what a
reader of a security finding acts on: the five-level severity (CRITICAL and
HIGH both become ``error``), the structured package, installed and fixed
versions, vendor advisory ids, CVSS scores, and every finding suppressed by
``.trivyignore`` (see ``docs/tool-analysis/trivy-analysis.md``).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

from lintro.parsers.trivy.suppression_models import SuppressedFinding
from lintro.parsers.trivy.trivy_finding_type import TrivyFindingType
from lintro.parsers.trivy.trivy_issue import TrivyIssue

#: Array of each result that holds each kind of finding.
_FINDING_ARRAYS: dict[str, TrivyFindingType] = {
    "Vulnerabilities": TrivyFindingType.VULNERABILITY,
    "Misconfigurations": TrivyFindingType.MISCONFIGURATION,
    "Secrets": TrivyFindingType.SECRET,
    "Licenses": TrivyFindingType.LICENSE,
}

#: Array Trivy fills with suppressed findings under ``--show-suppressed``.
_SUPPRESSED_ARRAY: str = "ExperimentalModifiedFindings"

#: Misconfiguration statuses that are not a finding.
_PASSING_MISCONFIG_STATUSES: frozenset[str] = frozenset({"PASS", "EXCEPTION"})


@dataclass
class TrivyReport:
    """A Trivy JSON report split into what lintro reports.

    Attributes:
        issues: Findings Trivy did not suppress.
        suppressed: Findings Trivy suppressed (``--show-suppressed``).
        malformed: Results or findings lintro could not read.
    """

    issues: list[TrivyIssue] = field(default_factory=list)
    suppressed: list[SuppressedFinding] = field(default_factory=list)
    malformed: int = 0


def _str(data: dict[str, Any], key: str) -> str:
    """Return a string field, or an empty string.

    Args:
        data: JSON object.
        key: Field name.

    Returns:
        The value when it is a string, otherwise ``""``.
    """
    value = data.get(key)
    return value if isinstance(value, str) else ""


def _str_list(data: dict[str, Any], key: str) -> list[str]:
    """Return the string items of a list field.

    Args:
        data: JSON object.
        key: Field name.

    Returns:
        The string items, or an empty list.
    """
    value = data.get(key)
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _max_cvss(vuln: dict[str, Any]) -> float | None:
    """Return the highest CVSS v3 score any vendor gives a vulnerability.

    Args:
        vuln: One ``Vulnerabilities[]`` entry.

    Returns:
        The highest ``V3Score``, or None when no vendor scored it.
    """
    cvss = vuln.get("CVSS")
    if not isinstance(cvss, dict):
        return None
    scores = [
        float(entry["V3Score"])
        for entry in cvss.values()
        if isinstance(entry, dict)
        and isinstance(entry.get("V3Score"), int | float)
        and not isinstance(entry.get("V3Score"), bool)
    ]
    return max(scores) if scores else None


def _start_line(finding: dict[str, Any]) -> int:
    """Return the first line a finding points at, or 0.

    Args:
        finding: A misconfiguration or secret entry.

    Returns:
        The 1-based start line, or 0 when Trivy gave none.
    """
    meta = finding.get("CauseMetadata")
    source = meta if isinstance(meta, dict) else finding
    line = source.get("StartLine")
    return line if isinstance(line, int) and not isinstance(line, bool) else 0


def _vulnerability(target: str, data: dict[str, Any]) -> TrivyIssue | None:
    """Build an issue from a ``Vulnerabilities[]`` entry.

    Args:
        target: The result's target.
        data: The entry.

    Returns:
        The issue, or None when the entry has no id.
    """
    rule_id = _str(data, "VulnerabilityID")
    if not rule_id:
        return None
    return TrivyIssue(
        target=target,
        finding_type=TrivyFindingType.VULNERABILITY,
        rule_id=rule_id,
        severity=_str(data, "Severity") or "UNKNOWN",
        title=_str(data, "Title"),
        package_name=_str(data, "PkgName"),
        installed_version=_str(data, "InstalledVersion"),
        fixed_version=_str(data, "FixedVersion"),
        cvss_score=_max_cvss(data),
        vendor_ids=_str_list(data, "VendorIDs"),
        primary_url=_str(data, "PrimaryURL"),
        references=_str_list(data, "References"),
    )


def _misconfiguration(target: str, data: dict[str, Any]) -> TrivyIssue | None:
    """Build an issue from a failing ``Misconfigurations[]`` entry.

    Args:
        target: The result's target.
        data: The entry.

    Returns:
        The issue, or None for a passing check or an entry with no id.
    """
    rule_id = _str(data, "ID") or _str(data, "AVDID")
    if not rule_id or _str(data, "Status").upper() in _PASSING_MISCONFIG_STATUSES:
        return None
    return TrivyIssue(
        target=target,
        line=_start_line(data),
        finding_type=TrivyFindingType.MISCONFIGURATION,
        rule_id=rule_id,
        severity=_str(data, "Severity") or "UNKNOWN",
        title=_str(data, "Message") or _str(data, "Title"),
        primary_url=_str(data, "PrimaryURL"),
        references=_str_list(data, "References"),
        resolution=_str(data, "Resolution"),
    )


def _secret(target: str, data: dict[str, Any]) -> TrivyIssue | None:
    """Build an issue from a ``Secrets[]`` entry.

    The matched text is never copied: Trivy masks it, but the issue only
    needs the rule and the line.

    Args:
        target: The result's target.
        data: The entry.

    Returns:
        The issue, or None when the entry has no rule id.
    """
    rule_id = _str(data, "RuleID")
    if not rule_id:
        return None
    return TrivyIssue(
        target=target,
        line=_start_line(data),
        finding_type=TrivyFindingType.SECRET,
        rule_id=rule_id,
        severity=_str(data, "Severity") or "UNKNOWN",
        title=_str(data, "Title"),
    )


def _license(target: str, data: dict[str, Any]) -> TrivyIssue | None:
    """Build an issue from a ``Licenses[]`` entry.

    Args:
        target: The result's target.
        data: The entry.

    Returns:
        The issue, or None when the entry names no license.
    """
    rule_id = _str(data, "Name")
    if not rule_id:
        return None
    return TrivyIssue(
        target=_str(data, "FilePath") or target,
        finding_type=TrivyFindingType.LICENSE,
        rule_id=rule_id,
        severity=_str(data, "Severity") or "UNKNOWN",
        title=_str(data, "Category"),
        package_name=_str(data, "PkgName"),
        primary_url=_str(data, "Link"),
    )


_BUILDERS: dict[TrivyFindingType, Callable[[str, dict[str, Any]], TrivyIssue | None]]
_BUILDERS = {
    TrivyFindingType.VULNERABILITY: _vulnerability,
    TrivyFindingType.MISCONFIGURATION: _misconfiguration,
    TrivyFindingType.SECRET: _secret,
    TrivyFindingType.LICENSE: _license,
}


def finding_aliases(
    finding_type: TrivyFindingType,
    data: dict[str, Any],
) -> frozenset[str]:
    """Return every id an ignore entry may use for a finding, upper-cased.

    Trivy matches a misconfiguration by its current id (``DS-0002``), its
    legacy short id (``DS002``) and its AVD id (``AVD-DS-0002``), and a
    vulnerability by its CVE or any vendor id.

    Args:
        finding_type: Which kind of finding ``data`` is.
        data: The finding as Trivy wrote it.

    Returns:
        The upper-cased identifiers.
    """
    ids: list[str] = []
    if finding_type is TrivyFindingType.VULNERABILITY:
        ids = [_str(data, "VulnerabilityID"), *_str_list(data, "VendorIDs")]
    elif finding_type is TrivyFindingType.MISCONFIGURATION:
        check_id = _str(data, "ID")
        namespace = _str(data, "Namespace")
        ids = [check_id, _str(data, "AVDID"), namespace.rsplit(".", 1)[-1]]
        if check_id and not check_id.upper().startswith("AVD-"):
            ids.append(f"AVD-{check_id}")
    elif finding_type is TrivyFindingType.SECRET:
        ids = [_str(data, "RuleID")]
    else:
        ids = [_str(data, "Name")]
    return frozenset(i.upper() for i in ids if i)


def _suppressed(target: str, data: dict[str, Any]) -> SuppressedFinding | None:
    """Build a suppressed finding from an ``ExperimentalModifiedFindings`` entry.

    Args:
        target: The result's target.
        data: The entry.

    Returns:
        The suppressed finding, or None when it cannot be read.
    """
    finding = data.get("Finding")
    try:
        finding_type = TrivyFindingType(_str(data, "Type").lower())
    except ValueError:
        return None
    if not isinstance(finding, dict):
        return None
    built = _BUILDERS[finding_type](target, finding)
    if built is None:
        # A passing misconfiguration is never suppressed; an id-less one is
        # unreadable.
        return None
    return SuppressedFinding(
        finding_type=finding_type,
        rule_id=built.rule_id,
        target=built.target,
        severity=built.severity,
        title=built.title,
        status=_str(data, "Status"),
        source=_str(data, "Source"),
        statement=_str(data, "Statement"),
        aliases=finding_aliases(finding_type, finding),
    )


def _parse_result(result: dict[str, Any], report: TrivyReport) -> None:
    """Add one ``Results[]`` entry's findings to a report.

    Args:
        result: The result.
        report: Report being filled.
    """
    target = _str(result, "Target")
    for key, finding_type in _FINDING_ARRAYS.items():
        entries = result.get(key)
        if entries is None:
            continue
        if not isinstance(entries, list):
            report.malformed += 1
            continue
        for entry in entries:
            issue = (
                _BUILDERS[finding_type](target, entry)
                if isinstance(entry, dict)
                else None
            )
            if issue is not None:
                report.issues.append(issue)
            elif not (
                isinstance(entry, dict)
                and finding_type is TrivyFindingType.MISCONFIGURATION
                and _str(entry, "Status").upper() in _PASSING_MISCONFIG_STATUSES
            ):
                report.malformed += 1
    modified = result.get(_SUPPRESSED_ARRAY)
    if modified is None:
        return
    if not isinstance(modified, list):
        report.malformed += 1
        return
    for entry in modified:
        suppressed = _suppressed(target, entry) if isinstance(entry, dict) else None
        if suppressed is None:
            report.malformed += 1
        else:
            report.suppressed.append(suppressed)


def extract_trivy_payload(output: str | None) -> dict[str, Any] | None:
    """Decode a Trivy JSON report.

    A report is a JSON object with an integer ``SchemaVersion``. Trivy omits
    ``Results`` when it found nothing, so a missing array is a clean report;
    ``"Results": null`` is malformed.

    Args:
        output: Trivy's standard output.

    Returns:
        The report object, or None when ``output`` holds no report.
    """
    if output is None or not output.strip():
        return None
    start = output.find("{")
    if start == -1:
        return None
    try:
        data, _ = json.JSONDecoder().raw_decode(output[start:])
    except (json.JSONDecodeError, ValueError) as exc:
        logger.warning("Failed to parse Trivy JSON output: {}", exc)
        return None
    if not isinstance(data, dict):
        return None
    version = data.get("SchemaVersion")
    if not isinstance(version, int) or isinstance(version, bool):
        return None
    return data


def parse_trivy_report(output: str | None) -> TrivyReport | None:
    """Parse a Trivy JSON report into findings and suppressed findings.

    Args:
        output: Trivy's standard output.

    Returns:
        The parsed report, or None when ``output`` holds no Trivy report.
    """
    data = extract_trivy_payload(output)
    if data is None:
        return None
    report = TrivyReport()
    # Trivy omits Results from a clean report; an explicit null is not one.
    if "Results" not in data:
        return report
    results = data["Results"]
    if not isinstance(results, list):
        report.malformed += 1
        return report
    for result in results:
        if isinstance(result, dict):
            _parse_result(result, report)
        else:
            report.malformed += 1
    return report


def parse_trivy_output(output: str | None) -> list[TrivyIssue]:
    """Parse Trivy JSON output into the findings Trivy did not suppress.

    Args:
        output: Trivy's standard output, or None.

    Returns:
        The findings. Empty for None, empty or invalid output.
    """
    report = parse_trivy_report(output)
    return [] if report is None else report.issues
