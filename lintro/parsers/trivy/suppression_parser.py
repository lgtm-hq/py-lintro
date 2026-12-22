"""Parser for Trivy ignore files and classifier for their entries.

Trivy reads ``.trivyignore`` (one id per line, optional ``exp:YYYY-MM-DD``)
or, when its config points ``ignorefile`` at one, ``.trivyignore.yaml``. Each
entry is classified against the findings Trivy reported as suppressed in the
same run, so no second scan is needed.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml
from loguru import logger

from lintro.parsers.trivy.suppression_models import (
    ClassifiedSuppression,
    SuppressedFinding,
    SuppressionEntry,
)
from lintro.parsers.trivy.suppression_status import SuppressionStatus

#: Top-level lists of a ``.trivyignore.yaml`` file.
_YAML_SECTIONS: tuple[str, ...] = (
    "vulnerabilities",
    "misconfigurations",
    "secrets",
    "licenses",
)

_EXPIRY_PREFIX: str = "exp:"


def _parse_date(value: object) -> date | None:
    """Read an expiry date from an ignore entry.

    Args:
        value: A date, a datetime, or an ISO ``YYYY-MM-DD`` string.

    Returns:
        The date, or None when ``value`` is not one.
    """
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


def _parse_text(text: str) -> list[SuppressionEntry]:
    """Parse the plain ``.trivyignore`` format.

    Comment lines directly above an entry become its reason.

    Args:
        text: File contents.

    Returns:
        The entries in file order.
    """
    entries: list[SuppressionEntry] = []
    comments: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            comments = []
            continue
        if line.startswith("#"):
            comments.append(line.lstrip("#").strip())
            continue
        tokens = line.split()
        expires: date | None = None
        for token in tokens[1:]:
            if token.startswith(_EXPIRY_PREFIX):
                expires = _parse_date(token[len(_EXPIRY_PREFIX) :])
                if expires is None:
                    logger.debug("Ignoring unreadable Trivy expiry: {}", token)
        entries.append(
            SuppressionEntry(
                id=tokens[0],
                expires=expires,
                reason=" ".join(c for c in comments if c),
            ),
        )
        comments = []
    return entries


#: Loads YAML text into Python data.
YamlLoader = Callable[[str], Any]


def _parse_yaml(text: str, load_yaml: YamlLoader) -> list[SuppressionEntry]:
    """Parse the ``.trivyignore.yaml`` format.

    Args:
        text: File contents.
        load_yaml: Safe YAML loader.

    Returns:
        The entries in file order.
    """
    try:
        data: Any = load_yaml(text)
    except yaml.YAMLError as exc:
        logger.warning("Failed to parse Trivy ignore file: {}", exc)
        return []
    if not isinstance(data, dict):
        return []
    entries: list[SuppressionEntry] = []
    for section in _YAML_SECTIONS:
        items = data.get(section)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            entry_id = item.get("id")
            if not isinstance(entry_id, str) or not entry_id:
                continue
            statement = item.get("statement")
            entries.append(
                SuppressionEntry(
                    id=entry_id,
                    expires=_parse_date(item.get("expired_at")),
                    reason=statement if isinstance(statement, str) else "",
                ),
            )
    return entries


def parse_suppressions(
    ignore_path: Path,
    *,
    load_yaml: YamlLoader,
) -> list[SuppressionEntry]:
    """Parse the entries of a Trivy ignore file.

    Args:
        ignore_path: Path to ``.trivyignore`` or a ``.yaml``/``.yml`` ignore
            file.
        load_yaml: Safe YAML loader for ``.yaml`` ignore files. Callers pass
            ``lintro.utils.yaml_loader.safe_load``; the parser package does
            not import ``lintro.utils`` itself, so it adds no import cycle.

    Returns:
        The entries. Empty when the file is missing or unreadable.
    """
    if not ignore_path.is_file():
        return []
    try:
        text = ignore_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("Failed to read {}: {}", ignore_path, exc)
        return []
    return parse_suppression_text(text, name=ignore_path.name, load_yaml=load_yaml)


def parse_suppression_text(
    text: str,
    *,
    name: str,
    load_yaml: YamlLoader,
) -> list[SuppressionEntry]:
    """Parse the entries of an ignore file already read by the caller.

    Args:
        text: The file's contents.
        name: The file's name; a ``.yaml``/``.yml`` suffix selects the YAML
            format.
        load_yaml: Safe YAML loader, as for :func:`parse_suppressions`.

    Returns:
        The entries.
    """
    if Path(name).suffix.lower() in {".yaml", ".yml"}:
        return _parse_yaml(text, load_yaml)
    return _parse_text(text)


def classify_suppressions(
    entries: Iterable[SuppressionEntry],
    suppressed: Iterable[SuppressedFinding],
    today: date | None = None,
) -> list[ClassifiedSuppression]:
    """Classify ignore entries as ACTIVE, STALE, or EXPIRED.

    Args:
        entries: Entries parsed from the ignore file.
        suppressed: Findings Trivy reported as suppressed in this run.
        today: Override for the current date (for testing).

    Returns:
        One classification per entry, in order.
    """
    if today is None:
        today = date.today()
    matched: set[str] = set()
    for finding in suppressed:
        matched.update(finding.aliases)
    classified: list[ClassifiedSuppression] = []
    for entry in entries:
        if entry.expires is not None and today > entry.expires:
            status = SuppressionStatus.EXPIRED
        elif entry.id.upper() in matched:
            status = SuppressionStatus.ACTIVE
        else:
            status = SuppressionStatus.STALE
        classified.append(ClassifiedSuppression(entry=entry, status=status))
    return classified
