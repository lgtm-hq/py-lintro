"""Rows for the findings Trivy suppressed and the state of its ignore file.

Every finding Trivy suppressed is reported, never dropped: one ``active`` row
per suppressed finding (from ``--show-suppressed``), plus one row per ignore
entry that is ``stale`` (matched nothing this run), ``expired`` (Trivy no
longer honours it, so its finding is reported as an issue again) or
``not_evaluated`` (a scan that used the file has no complete verdict).

This module opens no file. Ignore entries arrive already read, through the
held scan directories (:func:`lintro.tools.trivy.workspace.pin_scan_root`), and
only from scans whose root was accepted and finished.
"""

from __future__ import annotations

from collections.abc import Hashable, Iterable
from dataclasses import dataclass
from datetime import date

from lintro.parsers.trivy import (
    SuppressedFinding,
    SuppressionEntry,
    SuppressionStatus,
    classify_suppressions,
)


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
        key: Identity of the ignore file the scan used (device and inode, or
            real path), so every spelling of one file groups together.
        source: The ignore file's name, shown as the rows' source.
        entries: Its entries, or None when this scan contributes none (its
            root was rejected, the scan failed, or lintro would not read the
            file).
        suppressed: Findings it suppressed, targets as they are reported.
        complete: Whether the scan finished with a verdict.
    """

    key: Hashable
    source: str
    entries: tuple[SuppressionEntry, ...] | None
    suppressed: tuple[SuppressedFinding, ...]
    complete: bool


def suppression_rows(
    *,
    suppressed: list[SuppressedFinding],
    entries: list[SuppressionEntry],
    source: str,
    today: date | None = None,
) -> list[dict[str, str]]:
    """Build the ``suppressions`` metadata rows for a single Trivy scan.

    Args:
        suppressed: Findings Trivy reported as suppressed.
        entries: Entries of the ignore file Trivy read.
        source: The ignore file's name.
        today: Override for the current date (for testing).

    Returns:
        Rows with ``id``, ``target``, ``ignore_until``, ``status``,
        ``reason``, ``source`` and ``finding_type`` keys.
    """
    return run_suppression_rows(
        [
            SuppressionScan(
                key=source,
                source=source,
                entries=tuple(entries),
                suppressed=tuple(suppressed),
                complete=True,
            ),
        ],
        today=today,
    )


def run_suppression_rows(
    scans: Iterable[SuppressionScan],
    *,
    today: date | None = None,
) -> list[dict[str, str]]:
    """Build the ``suppressions`` metadata rows for every scan of one run.

    Scans are grouped by the identity of their ignore file, so one file is
    judged once for the whole run, however it was spelled. Its entries come
    only from scans that finished. An entry is ``stale`` only when every
    scan that used the file finished and none matched it; when one did not
    finish, the entry is ``not_evaluated`` instead.

    Args:
        scans: The scans of one run, in order.
        today: Override for the current date (for testing).

    Returns:
        Rows with ``id``, ``target``, ``ignore_until``, ``status``,
        ``reason``, ``source`` and ``finding_type`` keys.
    """
    by_file: dict[Hashable, list[SuppressionScan]] = {}
    for scan in scans:
        by_file.setdefault(scan.key, []).append(scan)
    rows: list[dict[str, str]] = []
    for group in by_file.values():
        entries = next(
            (
                scan.entries
                for scan in group
                if scan.complete and scan.entries is not None
            ),
            None,
        )
        rows.extend(
            _file_rows(
                source=group[0].source,
                entries=list(entries or ()),
                suppressed=[f for scan in group for f in scan.suppressed],
                judge_stale=all(scan.complete for scan in group),
                today=today,
            ),
        )
    return rows


def _file_rows(
    *,
    source: str,
    entries: list[SuppressionEntry],
    suppressed: list[SuppressedFinding],
    judge_stale: bool,
    today: date | None,
) -> list[dict[str, str]]:
    """Build the rows for one ignore file across the scans that used it.

    Args:
        source: The ignore file's name.
        entries: Its entries, read through a finished scan's planned root.
        suppressed: Findings suppressed in every scan that used it.
        judge_stale: Whether every such scan finished.
        today: Override for the current date (for testing).

    Returns:
        The active rows, then the stale, not-evaluated and expired rows.
    """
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
                "source": finding.source or source,
            },
        )
    for classified in classify_suppressions(entries, suppressed, today=today):
        status = classified.status
        if status is SuppressionStatus.ACTIVE:
            continue
        if status is SuppressionStatus.STALE and not judge_stale:
            status = SuppressionStatus.NOT_EVALUATED
        entry = classified.entry
        rows.append(
            {
                "id": entry.id,
                "target": "",
                "finding_type": "",
                "severity": "",
                "ignore_until": entry.expires.isoformat() if entry.expires else "",
                "status": status.value,
                "trivy_status": "",
                "reason": entry.reason,
                "source": source,
            },
        )
    return rows
