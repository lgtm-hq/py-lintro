"""Rows for the findings Trivy suppressed and the state of its ignore file.

Every finding Trivy suppressed is reported, never dropped: one ``active`` row
per suppressed finding (from ``--show-suppressed``), plus one row per ignore
entry that is ``stale`` (matched nothing this run) or ``expired`` (Trivy no
longer honours it, so its finding is reported as an issue again).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from lintro.parsers.trivy import (
    SuppressedFinding,
    SuppressionEntry,
    SuppressionStatus,
    classify_suppressions,
    parse_suppressions,
)
from lintro.utils.yaml_loader import safe_load


def _entry_for(
    finding: SuppressedFinding,
    entries: Iterable[SuppressionEntry],
) -> SuppressionEntry | None:
    """Return the ignore entry that names a suppressed finding, if any.

    Args:
        finding: A finding Trivy suppressed.
        entries: Entries of the ignore file.

    Returns:
        The first entry whose id is one of the finding's aliases.
    """
    for entry in entries:
        if entry.id.upper() in finding.aliases:
            return entry
    return None


@dataclass(frozen=True)
class SuppressionScan:
    """What one Trivy scan of a multi-root run suppressed.

    Attributes:
        ignorefile: The ignore file Trivy read for this scan.
        suppressed: Findings it suppressed, targets as they are reported.
        complete: Whether the scan finished with a verdict.
    """

    ignorefile: Path
    suppressed: tuple[SuppressedFinding, ...]
    complete: bool


def suppression_rows(
    *,
    suppressed: list[SuppressedFinding],
    ignorefile: Path,
    today: date | None = None,
) -> list[dict[str, str]]:
    """Build the ``suppressions`` metadata rows for a single Trivy scan.

    Args:
        suppressed: Findings Trivy reported as suppressed.
        ignorefile: The ignore file Trivy read.
        today: Override for the current date (for testing).

    Returns:
        Rows with ``id``, ``target``, ``ignore_until``, ``status``,
        ``reason``, ``source`` and ``finding_type`` keys.
    """
    return run_suppression_rows(
        [SuppressionScan(ignorefile, tuple(suppressed), complete=True)],
        today=today,
    )


def run_suppression_rows(
    scans: Iterable[SuppressionScan],
    *,
    today: date | None = None,
) -> list[dict[str, str]]:
    """Build the ``suppressions`` metadata rows for every scan of one run.

    Each suppressed finding is one ``active`` row. An ignore file shared by
    several scans is judged once for the whole run: an entry is ``stale``
    only when it matched in no scan that read the file. When a scan that
    read the file did not finish, nothing is called stale for that file,
    since the unfinished scan might have matched the entry.

    Args:
        scans: The scans of one run, in order.
        today: Override for the current date (for testing).

    Returns:
        Rows with ``id``, ``target``, ``ignore_until``, ``status``,
        ``reason``, ``source`` and ``finding_type`` keys.
    """
    by_file: dict[Path, list[SuppressionScan]] = {}
    for scan in scans:
        by_file.setdefault(scan.ignorefile, []).append(scan)
    rows: list[dict[str, str]] = []
    for ignorefile, group in by_file.items():
        rows.extend(
            _file_rows(
                ignorefile=ignorefile,
                suppressed=[f for scan in group for f in scan.suppressed],
                judge_stale=all(scan.complete for scan in group),
                today=today,
            ),
        )
    return rows


def _file_rows(
    *,
    ignorefile: Path,
    suppressed: list[SuppressedFinding],
    judge_stale: bool,
    today: date | None,
) -> list[dict[str, str]]:
    """Build the rows for one ignore file across the scans that read it.

    Args:
        ignorefile: The ignore file.
        suppressed: Findings suppressed in every scan that read it.
        judge_stale: Whether every such scan finished.
        today: Override for the current date (for testing).

    Returns:
        The active rows, then the stale and expired entry rows.
    """
    entries = parse_suppressions(ignorefile, load_yaml=safe_load)
    rows: list[dict[str, str]] = []
    for finding in suppressed:
        entry = _entry_for(finding, entries)
        reason = (entry.reason if entry else "") or finding.statement
        rows.append(
            {
                "id": finding.rule_id,
                "target": finding.target,
                "finding_type": finding.finding_type.value,
                "severity": finding.severity,
                "ignore_until": (
                    entry.expires.isoformat() if entry and entry.expires else ""
                ),
                "status": SuppressionStatus.ACTIVE.value,
                "trivy_status": finding.status,
                "reason": reason or f"{finding.target}: {finding.title}".strip(),
                "source": finding.source or ignorefile.name,
            },
        )
    for classified in classify_suppressions(entries, suppressed, today=today):
        if classified.status is SuppressionStatus.ACTIVE:
            continue
        if classified.status is SuppressionStatus.STALE and not judge_stale:
            continue
        entry = classified.entry
        rows.append(
            {
                "id": entry.id,
                "target": "",
                "finding_type": "",
                "severity": "",
                "ignore_until": entry.expires.isoformat() if entry.expires else "",
                "status": classified.status.value,
                "trivy_status": "",
                "reason": entry.reason,
                "source": ignorefile.name,
            },
        )
    return rows
