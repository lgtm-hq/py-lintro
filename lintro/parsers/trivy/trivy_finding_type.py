"""Kinds of finding Trivy reports in a filesystem scan."""

from enum import StrEnum, auto


class TrivyFindingType(StrEnum):
    """The ``Results[]`` array a Trivy finding came from.

    The values match the ``Type`` Trivy writes on a suppressed finding in
    ``ExperimentalModifiedFindings``.
    """

    VULNERABILITY = auto()
    MISCONFIGURATION = auto()
    SECRET = auto()
    LICENSE = auto()
