"""Models for Trivy suppressions: ignore-file entries and suppressed findings."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from lintro.parsers.trivy.suppression_status import SuppressionStatus
from lintro.parsers.trivy.trivy_finding_type import TrivyFindingType


@dataclass(frozen=True)
class SuppressionEntry:
    """One entry of a ``.trivyignore`` or ``.trivyignore.yaml`` file.

    Attributes:
        id: Finding identifier (CVE, GHSA, misconfiguration or secret rule id).
        expires: Date after which Trivy stops honouring the entry, if any.
        reason: The entry's statement, or the comment lines above it.
    """

    id: str
    expires: date | None = None
    reason: str = ""


@dataclass(frozen=True)
class SuppressedFinding:
    """A finding Trivy suppressed and reported with ``--show-suppressed``.

    Attributes:
        finding_type: Which kind of finding was suppressed.
        rule_id: The finding's primary identifier.
        target: The file or package source the finding belongs to.
        severity: Trivy's severity for the finding.
        title: Short description of the finding.
        status: Trivy's modification status, such as ``ignored`` or
            ``not_affected``.
        source: What suppressed it, such as ``.trivyignore`` or a VEX file.
        statement: The justification Trivy recorded, if any.
        aliases: Every identifier an ignore entry may use for this finding.
    """

    finding_type: TrivyFindingType
    rule_id: str
    target: str
    severity: str = ""
    title: str = ""
    status: str = ""
    source: str = ""
    statement: str = ""
    aliases: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True)
class ClassifiedSuppression:
    """An ignore-file entry with its classification.

    Attributes:
        entry: The original suppression entry.
        status: Whether the entry is ACTIVE, STALE, or EXPIRED.
    """

    entry: SuppressionEntry
    status: SuppressionStatus
