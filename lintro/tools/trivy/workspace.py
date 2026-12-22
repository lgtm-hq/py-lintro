"""Where Trivy runs and which of the user's own files it reads.

lintro passes Trivy's policy through untouched: Trivy reads ``trivy.yaml``
and ``.trivyignore`` from its working directory itself. lintro only chooses
that directory, the nearest one at or above the scan root that holds one of
those files, so a scan of a subdirectory still sees the project's policy.
The upward search stops at the project root, so a policy file in a far
ancestor such as ``/tmp`` or ``/`` is never picked up.

lintro also chooses the scan root. A symlink inside the project that points
outside it never moves the scan out of the project.
"""

from __future__ import annotations

import os
from itertools import islice
from pathlib import Path
from typing import Any

import yaml
from loguru import logger

from lintro.utils.path_filtering import find_project_root
from lintro.utils.yaml_loader import safe_load

#: Config files Trivy reads by default (``trivy.yaml``) or that the issue
#: tracker's convention allows (``.trivy.yaml``, passed with ``--config``).
CONFIG_NAMES: tuple[str, ...] = ("trivy.yaml", ".trivy.yaml")

#: Ignore file Trivy reads by default.
DEFAULT_IGNOREFILE: str = ".trivyignore"

#: Files whose presence makes a directory Trivy's working directory.
_POLICY_FILES: tuple[str, ...] = (*CONFIG_NAMES, DEFAULT_IGNOREFILE)

#: Most directories the upward searches inspect, counting the start.
_MAX_SEARCH_DEPTH: int = 20


def _is_within(path: str, root: str) -> bool:
    """Return whether ``path`` is ``root`` or lies under it.

    Args:
        path: Absolute path.
        root: Absolute directory.

    Returns:
        True when ``path`` is inside ``root``.
    """
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


def _project_root(start: Path) -> Path | None:
    """Return the project root of ``start``, preferring the git root.

    Args:
        start: Real directory to search from.

    Returns:
        The nearest directory at or above ``start`` holding ``.git``, else
        the nearest one holding any lintro project marker, else None.
    """
    for directory in islice((start, *start.parents), _MAX_SEARCH_DEPTH):
        if (directory / ".git").exists():
            return directory
    found = find_project_root(start)
    return Path(found) if found is not None else None


def _contained_dir(logical: str, *, anchor: str) -> str:
    """Return the real directory to scan for one input inside the project.

    Args:
        logical: Absolute input directory, symlinks not resolved.
        anchor: Real project directory the input lies in.

    Returns:
        The input's real path when it stays inside ``anchor``. When a symlink
        leads it outside, the nearest ancestor of the input (as written)
        whose real path is still inside ``anchor``.
    """
    current = logical
    while True:
        real = os.path.realpath(current)
        if _is_within(real, anchor):
            if current != logical:
                logger.warning(
                    "[trivy] {} leads outside the project through a symlink; "
                    "scanning {} instead",
                    logical,
                    real,
                )
            return real
        parent = os.path.dirname(current)
        if parent == current:
            return anchor
        current = parent


def resolve_scan_root(paths: list[str], *, cwd: str | None = None) -> Path:
    """Return the directory ``trivy fs`` scans for the given inputs.

    Inputs are made absolute without following symlinks, as
    :func:`lintro.utils.execution_paths.get_cwd` does. An input inside the
    invocation's project (the project root of ``cwd``, or ``cwd`` itself)
    must stay inside it once symlinks are followed: a symlink pointing out
    of the project is replaced by its nearest ancestor inside the project,
    so Trivy never scans outside the project through it. An input given
    outside the project is the user's explicit choice and is scanned as is.

    Args:
        paths: Input file or directory paths (non-empty).
        cwd: Invocation directory. Defaults to the current directory.

    Returns:
        The real common ancestor of the inputs' directories.
    """
    start = os.path.abspath(cwd if cwd is not None else os.getcwd())
    root = _project_root(Path(os.path.realpath(start)))
    anchor = str(root) if root is not None else os.path.realpath(start)
    # ``start`` as written and ``anchor`` as resolved both count as inside.
    logical_anchors = (start, anchor)

    dirs: list[str] = []
    for raw in paths:
        logical = os.path.abspath(raw)
        directory = logical if os.path.isdir(logical) else os.path.dirname(logical)
        if any(_is_within(directory, a) for a in logical_anchors):
            dirs.append(_contained_dir(directory, anchor=anchor))
        else:
            dirs.append(os.path.realpath(directory))
    try:
        # Every entry is a real path, so their common ancestor is one too and
        # stays inside the project when they all do.
        return Path(os.path.commonpath(dirs))
    except ValueError:
        return Path(dirs[0])


def find_run_dir(scan_root: Path) -> Path:
    """Return the directory Trivy should run in.

    The search stops at the scan root's project root (its git root, else
    the nearest lintro project marker). Without a project root only the scan
    root itself is considered.

    Args:
        scan_root: Directory being scanned.

    Returns:
        The nearest directory from ``scan_root`` up to its project root
        holding a Trivy config or ignore file, or ``scan_root`` when there
        is none.
    """
    current = scan_root.resolve()
    boundary = _project_root(current)
    candidates: list[Path] = [current]
    if boundary is not None and _is_within(str(current), str(boundary)):
        candidates = [
            d
            for d in islice((current, *current.parents), _MAX_SEARCH_DEPTH)
            if _is_within(str(d), str(boundary))
        ]
    for directory in candidates:
        if any((directory / name).is_file() for name in _POLICY_FILES):
            return directory
    return current


def find_config(run_dir: Path) -> Path | None:
    """Return the Trivy config file in the run directory, if any.

    Args:
        run_dir: Trivy's working directory.

    Returns:
        ``trivy.yaml``, else ``.trivy.yaml``, or None.
    """
    for name in CONFIG_NAMES:
        candidate = run_dir / name
        if candidate.is_file():
            return candidate
    return None


def resolve_ignorefile(run_dir: Path, config: Path | None) -> Path:
    """Return the ignore file Trivy reads in this run.

    Trivy's own default is ``.trivyignore`` in its working directory; a
    config may point ``ignorefile`` elsewhere. lintro reads the same file to
    classify its entries, never to change which findings Trivy suppresses.

    Args:
        run_dir: Trivy's working directory.
        config: The config file Trivy reads, if any.

    Returns:
        The ignore file path (it may not exist).
    """
    name = DEFAULT_IGNOREFILE
    if config is not None:
        try:
            data: Any = safe_load(config.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            logger.debug("[trivy] Could not read {}: {}", config, exc)
            data = None
        configured = data.get("ignorefile") if isinstance(data, dict) else None
        if isinstance(configured, str) and configured:
            name = configured
    path = Path(name)
    return path if path.is_absolute() else run_dir / path
