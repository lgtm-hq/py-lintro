"""Where Trivy runs and which of the user's own files it reads.

lintro passes Trivy's policy through untouched: Trivy reads ``trivy.yaml``
and ``.trivyignore`` from its working directory itself. lintro only chooses
that directory, the nearest one at or above the scan root that holds one of
those files, so a scan of a subdirectory still sees the project's policy.
The upward search stops at the project root, so a policy file in a far
ancestor such as ``/tmp`` or ``/`` is never picked up.

lintro also chooses the scan roots. An input written through the project
that leads outside it through a symlink is refused rather than followed, and
several inputs are scanned one directory each, never widened to a common
ancestor.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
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


class ScanScopeError(ValueError):
    """An input would take Trivy's scan somewhere lintro refuses to go."""


def _reaches_project(logical: str, *, project: str) -> bool:
    """Return whether any ancestor of an input resolves inside the project.

    Args:
        logical: Absolute input path, symlinks not resolved.
        project: Real project directory.

    Returns:
        True when the input is written through the project, for example as
        ``<checkout alias>/out`` or ``<project>/link``.
    """
    current = os.path.dirname(logical)
    while True:
        if _is_within(os.path.realpath(current), project):
            return True
        parent = os.path.dirname(current)
        if parent == current:
            return False
        current = parent


def _outermost(dirs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Return the directories not already inside another one of them.

    Sorting by path components puts every directory right after its
    ancestors, so each one is compared only with the last directory kept.
    That keeps the filter near-linear for thousands of inputs.

    Args:
        dirs: Pairs of a real directory and how the user spelled it.

    Returns:
        The outermost pairs, sorted by real path, so no file is scanned
        twice. A directory given twice keeps its first spelling.
    """
    spelling: dict[str, str] = {}
    for real, shown in dirs:
        spelling.setdefault(real, shown)
    kept: list[str] = []
    for directory in sorted(spelling, key=lambda d: Path(d).parts):
        if kept and _is_within(directory, kept[-1]):
            continue
        kept.append(directory)
    return [(d, spelling[d]) for d in sorted(kept)]


def _identity(path: Path) -> tuple[int, int]:
    """Return the device and inode of a directory.

    Args:
        path: Real directory.

    Returns:
        ``(st_dev, st_ino)``.
    """
    info = os.stat(path)
    return info.st_dev, info.st_ino


@dataclass(frozen=True)
class ScanRoot:
    """One directory Trivy scans, fixed when the inputs were checked.

    Attributes:
        real: Real directory passed to ``trivy fs``.
        shown: Absolute directory as the user wrote it; findings are reported
            under it.
        identity: Device and inode of ``real``.
        run_dir: Real directory Trivy runs in, where its policy lives.
        run_dir_identity: Device and inode of ``run_dir``.
        config: The Trivy config file in ``run_dir``, if any.
        ignorefile: The ignore file Trivy reads in this run.
    """

    real: Path
    shown: str
    identity: tuple[int, int]
    run_dir: Path
    run_dir_identity: tuple[int, int]
    config: Path | None
    ignorefile: Path


def scan_root_changed(root: ScanRoot) -> str | None:
    """Return why a planned scan root no longer is what was checked.

    The real paths held no symlink when they were planned, so a path that
    now resolves elsewhere, or names another directory, was swapped.

    Args:
        root: The planned root.

    Returns:
        The reason, or None when both directories are unchanged.
    """
    for path, identity in (
        (root.real, root.identity),
        (root.run_dir, root.run_dir_identity),
    ):
        now = os.path.realpath(path)
        if now != str(path):
            return f"{path} now leads to {now} through a symlink"
        try:
            if not os.path.isdir(path) or _identity(path) != identity:
                return f"{path} was replaced by another directory"
        except OSError:
            return f"{path} no longer exists"
    return None


def plan_scan_roots(paths: list[str], *, cwd: str | None = None) -> list[ScanRoot]:
    """Return the directories ``trivy fs`` scans for the given inputs.

    Every comparison is between real paths: the project root is the real
    project of ``cwd`` (so a checkout reached through a symlink, or macOS's
    ``/var`` -> ``/private/var``, is the same project), and each input is
    judged by where it really leads.

    An input that really lies inside the project is scanned at its real
    directory (a file's directory, since Trivy scans directories). An input
    written through the project that leads outside it, through a symlink at
    any level, is refused. So is a dangling symlink or a missing path. An
    input that does not go through the project at all is the user's explicit
    choice and is scanned as is.

    Inputs are never widened to a common ancestor: each distinct directory
    is scanned on its own, and one that lies inside another is dropped.

    Args:
        paths: Input file or directory paths (non-empty).
        cwd: Invocation directory. Defaults to the current directory.

    Returns:
        The planned roots, outermost only, sorted by real path.

    Raises:
        ScanScopeError: An input is missing, a dangling symlink, or leads
            outside the project through a symlink.
    """
    start = os.path.abspath(cwd if cwd is not None else os.getcwd())
    start_real = os.path.realpath(start)
    root = _project_root(Path(start_real))
    project = str(root) if root is not None else start_real

    dirs: list[tuple[str, str]] = []
    for raw in paths:
        logical = os.path.abspath(os.path.join(start, raw))
        if not os.path.exists(logical):
            kind = (
                "is a dangling symlink"
                if os.path.lexists(logical)
                else "does not exist"
            )
            raise ScanScopeError(f"Trivy input {raw} {kind}; nothing was scanned.")
        real = os.path.realpath(logical)
        is_dir = os.path.isdir(real)
        real_dir = real if is_dir else os.path.dirname(real)
        if not _is_within(real, project) and _reaches_project(
            logical,
            project=project,
        ):
            raise ScanScopeError(
                f"Trivy input {raw} leads outside the project ({project}) "
                f"through a symlink, to {real}; nothing was scanned. Name the "
                "target directly to scan it on purpose.",
            )
        shown = logical if is_dir else os.path.dirname(logical)
        if os.path.realpath(shown) != real_dir:
            # A symlinked file: its findings belong to the real directory.
            shown = real_dir
        dirs.append((real_dir, shown))

    planned: list[ScanRoot] = []
    for real_dir, shown in _outermost(dirs):
        real_path = Path(real_dir)
        run_dir = find_run_dir(real_path)
        config = find_config(run_dir)
        try:
            identity = _identity(real_path)
            run_dir_identity = _identity(run_dir)
        except OSError as exc:
            raise ScanScopeError(
                f"Trivy input {shown} vanished while it was checked ({exc}); "
                "nothing was scanned.",
            ) from exc
        planned.append(
            ScanRoot(
                real=real_path,
                shown=shown,
                identity=identity,
                run_dir=run_dir,
                run_dir_identity=run_dir_identity,
                config=config,
                ignorefile=resolve_ignorefile(run_dir, config),
            ),
        )
    return planned


def resolve_scan_roots(paths: list[str], *, cwd: str | None = None) -> list[Path]:
    """Return the real directories ``trivy fs`` scans for the given inputs.

    See :func:`plan_scan_roots`.

    Args:
        paths: Input file or directory paths (non-empty).
        cwd: Invocation directory. Defaults to the current directory.

    Returns:
        The real directories to scan, outermost only, sorted.
    """
    return [root.real for root in plan_scan_roots(paths, cwd=cwd)]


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
