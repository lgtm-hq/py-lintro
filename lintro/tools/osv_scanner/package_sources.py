"""Whether the files to check hold anything OSV-Scanner reads (#3859)."""

from __future__ import annotations

from collections.abc import Sequence

from lintro.tools.osv_scanner.extraction_log import MANIFEST_NAMES
from lintro.utils.path_filtering import walk_files_with_excludes

#: Lockfile, manifest and SBOM names. A name too many only keeps the report
#: that osv-scanner could not start, so the list errs on the wide side.
PACKAGE_SOURCE_PATTERNS: tuple[str, ...] = (
    *sorted(MANIFEST_NAMES),
    "*requirements*.txt",
    "*.deps.json",
    "package_config.json",
    "osv-scanner*.json",
    "*.spdx",
    "*.spdx.*",
    "*.cdx.*",
    "bom.json",
    "bom.xml",
)


def has_package_source(
    paths: Sequence[str],
    *,
    exclude_patterns: Sequence[str],
    include_venv: bool,
) -> bool:
    """Return whether ``paths`` hold a file OSV-Scanner would read.

    Args:
        paths: Files or directories to check.
        exclude_patterns: Exclusion patterns of the run.
        include_venv: Whether virtual environments are searched.

    Returns:
        True when a named file, or one under a named directory, is a lockfile,
        manifest or SBOM.
    """
    return bool(
        walk_files_with_excludes(
            paths=list(paths),
            file_patterns=list(PACKAGE_SOURCE_PATTERNS),
            exclude_patterns=list(exclude_patterns),
            include_venv=include_venv,
        ),
    )
