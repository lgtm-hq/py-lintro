"""Issue model for Trivy filesystem-scan output."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import ClassVar

from lintro.enums.severity_level import SeverityLevel
from lintro.parsers.base_issue import BaseIssue
from lintro.parsers.trivy.trivy_finding_type import TrivyFindingType


@dataclass
class TrivyIssue(BaseIssue):
    """A vulnerability, misconfiguration, secret or license finding.

    Attributes:
        DISPLAY_FIELD_MAP: Mapping of display field names to attribute names.
        DEFAULT_SEVERITY: Fallback severity (ERROR for security findings).
        DISPLAY_PATH_FINAL: True; the plugin already mapped ``file`` to the
            path the user typed, so the table formatter keeps it.
        finding_type: Which ``Results[]`` array the finding came from.
        rule_id: CVE/GHSA id, misconfiguration check id, secret rule id or
            license name.
        severity: Trivy severity (CRITICAL, HIGH, MEDIUM, LOW, UNKNOWN).
        title: Short description of the finding.
        target: Target as Trivy reported it, relative to the scan root.
        package_name: Affected package (vulnerabilities and licenses).
        installed_version: Installed package version (vulnerabilities).
        fixed_version: Versions that fix the vulnerability, if any.
        cvss_score: Highest CVSS v3 score across vendors, if any.
        vendor_ids: Advisory aliases such as GHSA ids.
        primary_url: Trivy's primary reference URL.
        references: Further reference URLs.
        resolution: Remediation text (misconfigurations).
    """

    DISPLAY_FIELD_MAP: ClassVar[dict[str, str]] = {
        **BaseIssue.DISPLAY_FIELD_MAP,
        "code": "rule_id",
    }

    DEFAULT_SEVERITY: ClassVar[SeverityLevel] = SeverityLevel.ERROR
    #: The plugin maps ``file`` through the planned scan root to the path the
    #: user typed (see ``lintro.tools.trivy.workspace.display_path``).
    DISPLAY_PATH_FINAL: ClassVar[bool] = True

    finding_type: TrivyFindingType = field(default=TrivyFindingType.VULNERABILITY)
    rule_id: str = field(default="")
    severity: str = field(default="UNKNOWN")
    title: str = field(default="")
    target: str = field(default="")
    package_name: str = field(default="")
    installed_version: str = field(default="")
    fixed_version: str = field(default="")
    cvss_score: float | None = field(default=None)
    vendor_ids: list[str] = field(default_factory=list)
    primary_url: str = field(default="")
    references: list[str] = field(default_factory=list)
    resolution: str = field(default="")

    def __post_init__(self) -> None:
        """Fill in the file and the formatted message."""
        if not self.file:
            self.file = self.target
        if not self.message:
            self.message = self._get_message()

    def to_display_row(self) -> dict[str, str]:
        """Return the display row, with the already-mapped path kept as is.

        A path under the current directory gets the ``./`` prefix the shared
        normalizer gives every other tool; nothing is resolved again.

        Returns:
            The unified display row.
        """
        row = super().to_display_row()
        file = row.get("file", "")
        if file and not os.path.isabs(file) and not file.startswith(("./", "../")):
            row["file"] = f"./{file}"
        return row

    def _get_message(self) -> str:
        """Build the message shown for this finding.

        Returns:
            A one-line description with the identifiers a reader acts on.
        """
        if self.finding_type is TrivyFindingType.VULNERABILITY:
            text = f"[{self.rule_id}] {self.package_name}@{self.installed_version}"
            if self.fixed_version:
                text += f" (fix: {self.fixed_version})"
            if self.title:
                text += f": {self.title}"
            return text
        if self.finding_type is TrivyFindingType.LICENSE:
            return f"[{self.rule_id}] license of {self.package_name or self.target}"
        text = f"[{self.rule_id}] {self.title}".rstrip()
        if self.resolution:
            text += f" ({self.resolution})"
        return text
