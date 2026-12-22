"""Trivy parser module."""

from lintro.parsers.trivy.suppression_models import (
    ClassifiedSuppression,
    SuppressedFinding,
    SuppressionEntry,
)
from lintro.parsers.trivy.suppression_parser import (
    classify_suppressions,
    parse_suppression_text,
    parse_suppressions,
)
from lintro.parsers.trivy.suppression_status import SuppressionStatus
from lintro.parsers.trivy.trivy_finding_type import TrivyFindingType
from lintro.parsers.trivy.trivy_issue import TrivyIssue
from lintro.parsers.trivy.trivy_parser import (
    TrivyReport,
    extract_trivy_payload,
    finding_aliases,
    parse_trivy_output,
    parse_trivy_report,
)

__all__ = [
    "ClassifiedSuppression",
    "SuppressedFinding",
    "SuppressionEntry",
    "SuppressionStatus",
    "TrivyFindingType",
    "TrivyIssue",
    "TrivyReport",
    "classify_suppressions",
    "extract_trivy_payload",
    "finding_aliases",
    "parse_suppression_text",
    "parse_suppressions",
    "parse_trivy_output",
    "parse_trivy_report",
]
