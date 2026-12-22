"""Recognise a Trivy run that failed for want of its vulnerability database.

The lintro tools image ships the Trivy binary only, never the database. A
scan that cannot load or download it stops with ``FATAL ... DB error`` and no
report. lintro reports that run as incomplete with these instructions, so a
missing database can never read as a clean pass.
"""

from __future__ import annotations

import re

#: Trivy's messages when its vulnerability (or Java) database is unusable.
_DB_ERROR = re.compile(
    r"DB error|vulnerability DB|java DB|--skip-db-update cannot be specified",
    re.IGNORECASE,
)

#: What a user does about a missing database.
DB_MISSING_HELP: str = (
    "Trivy could not load its vulnerability database, so the scan did not "
    "run. lintro does not bundle the database. Fetch it with network access "
    "using `trivy fs --download-db-only .`, or point TRIVY_CACHE_DIR at a "
    "cache that already holds it (with `db: skip-update: true` in trivy.yaml "
    "for offline runs)."
)


def is_db_error(stderr: str) -> bool:
    """Return whether Trivy's standard error reports a database failure.

    Args:
        stderr: What Trivy printed on standard error.

    Returns:
        True when the run failed because of the vulnerability database.
    """
    return bool(_DB_ERROR.search(stderr))
