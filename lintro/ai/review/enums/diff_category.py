"""Reporting categories for the bytes of a review diff (#3785)."""

from __future__ import annotations

from enum import StrEnum, auto

__all__ = ["DiffCategory"]


class DiffCategory(StrEnum):
    """What kind of change a file's diff bytes are counted as.

    Attributes:
        CODE: Hand-authored source, shell, CI workflows and security files.
        CONFIG: Project configuration and dependency manifests.
        TESTS: Tests and their fixtures.
        DOCS: Documentation.
    """

    CODE = auto()
    CONFIG = auto()
    TESTS = auto()
    DOCS = auto()
