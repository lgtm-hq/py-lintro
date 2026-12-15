"""The project units a project-scoped check actually examined (#3366).

A tool whose definition sets ``partitionable=False`` checks from a project
root rather than the files it is handed, so the verify pass treats its
answered verdict as covering the tool's whole project. That holds for
``cargo fmt --all``, but not for a check that selects part of the project:
clippy runs ``cargo clippy -p <package>`` for the packages of the files it was
handed, and golangci-lint runs once per Go module of those files. A finding in
a package or module the check never ran over was not re-examined, and the
fold must not read the check's silence about it as "fixed".

:class:`UnitCoverage` is how such a check says what it ran over: the root
directory of every unit it examined, and the marker file (``Cargo.toml``,
``go.mod``) that makes a directory a unit root. A file belongs to the unit of
its nearest enclosing marker, the same walk the producers use to pick their
units, so a member crate nested inside a covered root package is not covered
unless it was selected too.

Example:
    >>> coverage = unit_coverage("Cargo.toml", ["/ws/a"])  # doctest: +SKIP
    >>> coverage.covers("/ws/b/src/main.rs")  # doctest: +SKIP
    False
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

__all__ = ["UnitCoverage", "unit_coverage", "unit_coverage_of"]


def _nearest_unit(path: str, marker: str) -> Path | None:
    """Find the unit root that owns a path.

    Args:
        path: File or directory to locate.
        marker: File name that marks a unit root.

    Returns:
        The nearest directory at or above the path that holds ``marker``,
        resolved, or ``None`` when no directory above it does.
    """
    current = Path(path).resolve()
    if not current.is_dir():
        current = current.parent
    for candidate in (current, *current.parents):
        if (candidate / marker).exists():
            return candidate
    return None


@dataclass(frozen=True)
class UnitCoverage:
    """The units a project-scoped check ran over, when not all of them.

    Attributes:
        marker: File name that marks a unit root, such as ``Cargo.toml``.
        roots: Resolved root directories of the units the check examined.
    """

    marker: str
    roots: frozenset[str]

    def covers(self, path: str) -> bool:
        """Report whether the check examined the unit that owns a path.

        Args:
            path: Absolute path of a file a finding names.

        Returns:
            True when the path's nearest unit root is one the check ran over.
            A path no unit owns is not covered, so the fold keeps its finding.
        """
        unit = _nearest_unit(path, self.marker)
        return unit is not None and str(unit) in self.roots


def unit_coverage(marker: str, roots: Iterable[str | Path]) -> UnitCoverage:
    """Build a coverage record with resolved unit roots.

    Args:
        marker: File name that marks a unit root.
        roots: Root directories of the units the check examined.

    Returns:
        The coverage, with every root resolved so it compares equal to the
        roots :meth:`UnitCoverage.covers` finds.
    """
    return UnitCoverage(
        marker=marker,
        roots=frozenset(str(Path(root).resolve()) for root in roots),
    )


def unit_coverage_of(marker: str, paths: Iterable[str]) -> UnitCoverage:
    """Build the coverage of a check that ran over the units of some paths.

    Args:
        marker: File name that marks a unit root.
        paths: The files or directories the check was handed. Each selects
            the unit of its nearest enclosing marker, the way Cargo package
            selection and Go module discovery pick theirs.

    Returns:
        The coverage of those units. A path no unit owns selects nothing.
    """
    units = (_nearest_unit(path, marker) for path in paths)
    return unit_coverage(marker, (unit for unit in units if unit is not None))
