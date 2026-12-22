"""Where Trivy runs and which of the user's own files it reads.

lintro passes Trivy's policy through untouched: Trivy reads ``trivy.yaml``
and ``.trivyignore`` from its working directory itself. lintro only chooses
that directory, the nearest one at or above the scan root that holds one of
those files, so a scan of a subdirectory still sees the project's policy.
The upward search stops at the project root, so a policy file in a far
ancestor such as ``/tmp`` or ``/`` is never picked up.

lintro also chooses the scan roots, under one rule: a Trivy scan input may
not contain a symlink component. Inputs are taken relative to the real
invocation directory and every component the input names is checked without
following links, so the path the user typed is the path Trivy scans, and
findings are reported under it. Several inputs are scanned one directory
each, never widened to a common ancestor.

The planned roots are the only source of what lintro itself reads: each one
fixes its ignore file by real path and device/inode, inside the project (or
inside a root named directly outside it). :func:`read_policy_text` reads that
file only if it is still the same file.
"""

from __future__ import annotations

import os
import stat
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


#: The only symlinks an absolute input may pass through: these entries
#: directly under ``/``, and only when root owns the link. They are resolved
#: once per run (macOS links them to ``/private/...``). Any other symlink in
#: an input is refused.
_SYSTEM_LINKS: tuple[str, ...] = ("/tmp", "/var", "/etc")  # nosec B108


def _system_links() -> dict[str, str]:
    """Return the root-owned system links present here and their targets.

    Returns:
        Each entry of :data:`_SYSTEM_LINKS` that is a root-owned symlink,
        mapped to its real path.
    """
    links: dict[str, str] = {}
    for link in _SYSTEM_LINKS:
        try:
            info = os.lstat(link)
        except OSError:
            continue
        if stat.S_ISLNK(info.st_mode) and info.st_uid == 0:
            links[link] = os.path.realpath(link)
    return links


def _rebase(path: str, old: str, new: str) -> str:
    """Return ``path`` with a leading directory ``old`` replaced by ``new``.

    Args:
        path: Absolute path, as written.
        old: Directory prefix to replace.
        new: Its replacement.

    Returns:
        The rewritten path, or ``path`` when it does not start with ``old``.
    """
    if old == new:
        return path
    if path == old:
        return new
    prefix = old.rstrip(os.sep) + os.sep
    return new + os.sep + path[len(prefix) :] if path.startswith(prefix) else path


def _rebase_all(path: str, prefixes: dict[str, str]) -> str:
    """Return ``path`` with each matching leading directory rewritten.

    Args:
        path: Absolute path, as written.
        prefixes: Leading directories and their replacements.

    Returns:
        The rewritten path.
    """
    for old, new in prefixes.items():
        path = _rebase(path, old, new)
    return path


def _real_input(raw: str, *, base: str, prefixes: dict[str, str]) -> str:
    """Return the path an input names, refusing any symlink component.

    The input is walked one component at a time from ``base`` (or from
    ``/`` when absolute): ``.`` is skipped, ``..`` steps to the lexical
    parent, and every other component is checked with ``lstat``. Since no
    checked component is a link, the lexical parent is also the real one,
    and the result is a real path. A ``..`` that cancels a link, as in
    ``out/..``, still names that link and is refused.

    Args:
        raw: The input as given.
        base: Real invocation directory.
        prefixes: Leading directories rewritten before the walk: the
            system links, and the invocation directory as written.

    Returns:
        The real absolute path of the input.

    Raises:
        ScanScopeError: A component is a symlink, or does not exist.
    """
    written = _rebase_all(raw, prefixes) if os.path.isabs(raw) else raw
    current = os.sep if os.path.isabs(written) else base
    for part in written.split(os.sep):
        if part in ("", "."):
            continue
        if part == "..":
            current = os.path.dirname(current)
            continue
        current = os.path.join(current, part)
        try:
            info = os.lstat(current)
        except OSError as exc:
            raise ScanScopeError(
                f"Trivy input {raw} does not exist ({current}: {exc.strerror}); "
                "nothing was scanned.",
            ) from exc
        if stat.S_ISLNK(info.st_mode):
            raise ScanScopeError(
                f"Trivy input {raw} goes through the symlink {current} "
                f"(-> {os.path.realpath(current)}); nothing was scanned. "
                "lintro scans only paths without symlinks: pass the real path "
                "instead.",
            )
    return current


def _outermost(dirs: list[str]) -> list[str]:
    """Return the directories not already inside another one of them.

    Sorting by path components puts every directory right after its
    ancestors, so each one is compared only with the last directory kept.
    That keeps the filter near-linear for thousands of inputs.

    Args:
        dirs: Real directories, possibly repeated.

    Returns:
        The outermost directories, sorted, so no file is scanned twice.
    """
    kept: list[str] = []
    for directory in sorted(set(dirs), key=lambda d: Path(d).parts):
        if kept and _is_within(directory, kept[-1]):
            continue
        kept.append(directory)
    return sorted(kept)


def _identity(path: Path) -> tuple[int, int]:
    """Return the device and inode of a directory.

    Args:
        path: Real directory.

    Returns:
        ``(st_dev, st_ino)``.
    """
    info = os.stat(path)
    return info.st_dev, info.st_ino


def _file_identity(path: str) -> tuple[int, int] | None:
    """Return the device and inode of a regular file, without following it.

    Args:
        path: Real file path.

    Returns:
        ``(st_dev, st_ino)``, or None when ``path`` is not a regular file.
    """
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode):
        return None
    return info.st_dev, info.st_ino


@dataclass(frozen=True)
class PolicyFile:
    """The ignore file one scan uses, fixed when its root was planned.

    Attributes:
        path: The ignore file as Trivy is told to read it.
        real: Its real path when planned.
        identity: Device and inode when planned; None when it was missing
            or lintro refuses to read it.
        refused: Why lintro does not read it (outside the project, or the
            config naming it lies outside), else None.
    """

    path: Path
    real: str
    identity: tuple[int, int] | None
    refused: str | None = None

    @property
    def key(self) -> tuple[int, int] | str:
        """Return what identifies this file across scans.

        Returns:
            Device and inode for an existing file, else the real path, so
            two spellings of one file, or a symlink to it, share a key.
        """
        return self.identity if self.identity is not None else self.real


def read_policy_text(policy: PolicyFile) -> str | None:
    """Read a planned ignore file if it is still the file that was planned.

    The real path held no symlink when planned; the file is opened without
    following a symlink in its last component and its device and inode are
    compared with the planned ones, so a file swapped since planning is never
    read.

    Args:
        policy: The planned ignore file.

    Returns:
        The text, ``""`` for a file that was missing when planned and still
        is, or None when lintro will not or cannot read it.
    """
    if policy.refused is not None:
        return None
    if policy.identity is None:
        return None if os.path.lexists(policy.real) else ""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(policy.real, flags)
    except OSError as exc:
        logger.debug("[trivy] Could not open {}: {}", policy.real, exc)
        return None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or (info.st_dev, info.st_ino) != policy.identity
        ):
            logger.debug("[trivy] {} was replaced after planning", policy.real)
            return None
        try:
            return handle.read().decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            logger.debug("[trivy] Could not read {}: {}", policy.real, exc)
            return None


def _policy_boundary(run_dir: Path, *, project: str) -> str:
    """Return the directory a run directory's policy files must lie in.

    Args:
        run_dir: Real directory Trivy runs in.
        project: Real project directory of the invocation.

    Returns:
        The invocation's project when ``run_dir`` is inside it, else the
        project of ``run_dir`` (a root named directly outside the project),
        else ``run_dir`` itself.
    """
    if _is_within(str(run_dir), project):
        return project
    own = _project_root(run_dir)
    if own is not None and _is_within(str(run_dir), str(own)):
        return str(own)
    return str(run_dir)


def plan_policy_file(
    run_dir: Path,
    config: Path | None,
    *,
    boundary: str,
) -> PolicyFile:
    """Fix the ignore file a scan uses, by real path and identity.

    Args:
        run_dir: Real directory Trivy runs in.
        config: The Trivy config file in ``run_dir``, if any.
        boundary: Directory the config and ignore file must really lie in.

    Returns:
        The planned ignore file. One lintro will not read carries the reason.
    """
    if config is not None:
        config_real = os.path.realpath(config)
        if not _is_within(config_real, boundary):
            return PolicyFile(
                path=run_dir / DEFAULT_IGNOREFILE,
                real=os.path.realpath(run_dir / DEFAULT_IGNOREFILE),
                identity=None,
                refused=f"{config} leads outside {boundary}, to {config_real}",
            )
    path = resolve_ignorefile(run_dir, config)
    real = os.path.realpath(path)
    if not _is_within(real, boundary):
        return PolicyFile(
            path=path,
            real=real,
            identity=None,
            refused=f"{path} leads outside {boundary}, to {real}",
        )
    if not os.path.lexists(real):
        return PolicyFile(path=path, real=real, identity=None)
    try:
        identity = _file_identity(real)
    except OSError as exc:
        return PolicyFile(path=path, real=real, identity=None, refused=str(exc))
    if identity is None:
        return PolicyFile(
            path=path,
            real=real,
            identity=None,
            refused=f"{path} is not a regular file",
        )
    return PolicyFile(path=path, real=real, identity=identity)


def display_path(root: Path, target: str) -> str:
    """Return a reported target as a path the user can open.

    The scan root holds no symlink, so it is also the path the user gave.

    Args:
        root: Real directory Trivy scanned.
        target: Target relative to the scan root.

    Returns:
        The path relative to the current directory, or the absolute one
        outside it.
    """
    absolute = os.path.normpath(os.path.join(root, target))
    cwd = os.getcwd()
    try:
        if os.path.commonpath([absolute, cwd]) == cwd:
            return os.path.relpath(absolute, cwd)
    except ValueError:
        pass
    return absolute


@dataclass(frozen=True)
class ScanRoot:
    """One directory Trivy scans, fixed when the inputs were checked.

    Attributes:
        real: Real directory passed to ``trivy fs``; the input named it
            without any symlink, so findings are reported under it.
        identity: Device and inode of ``real``.
        run_dir: Real directory Trivy runs in, where its policy lives.
        run_dir_identity: Device and inode of ``run_dir``.
        config: The Trivy config file in ``run_dir``, if any.
        ignorefile: The ignore file Trivy reads in this run, fixed by real
            path and identity.
    """

    real: Path
    identity: tuple[int, int]
    run_dir: Path
    run_dir_identity: tuple[int, int]
    config: Path | None
    ignorefile: PolicyFile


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


def _invocation_dirs(cwd: str | None) -> tuple[str, str]:
    """Return the invocation directory as written and as its real path.

    Args:
        cwd: Invocation directory, or None for the current one.

    Returns:
        ``(written, real)``. Without ``cwd`` the written form is ``$PWD``
        when it names the current directory, so ``"$PWD/src"`` works in a
        checkout reached through a symlink.
    """
    if cwd is not None:
        return os.path.normpath(os.path.abspath(cwd)), os.path.realpath(cwd)
    real = os.path.realpath(os.getcwd())
    logical = os.environ.get("PWD", "")
    if os.path.isabs(logical) and os.path.realpath(logical) == real:
        return os.path.normpath(logical), real
    return real, real


def plan_scan_roots(paths: list[str], *, cwd: str | None = None) -> list[ScanRoot]:
    """Return the directories ``trivy fs`` scans for the given inputs.

    The invocation directory is resolved once to its real path (so a
    checkout reached through a symlink, or macOS's ``/var`` ->
    ``/private/var``, still works), and relative inputs start there. An
    absolute input that starts with the invocation directory as written, or
    with a root-owned ``/tmp``, ``/var`` or ``/etc`` link, has that prefix
    replaced by its real path. After that, no component of any input may be
    a symlink, inside the project or outside it: such an input, or a missing
    one, refuses the whole run before Trivy starts. The typed path is
    therefore the scanned path. A real directory named outside the project
    is scanned as given.

    A file input is scanned through its directory. Inputs are never widened
    to a common ancestor: each distinct directory is scanned on its own, and
    one that lies inside another is dropped.

    Args:
        paths: Input file or directory paths (non-empty).
        cwd: Invocation directory. Defaults to the current directory.

    Returns:
        The planned roots, outermost only, sorted by path.

    Raises:
        ScanScopeError: An input is missing or has a symlink component.
    """
    written_cwd, base = _invocation_dirs(cwd)
    system = _system_links()
    prefixes = {**system, _rebase_all(written_cwd, system): base}
    root = _project_root(Path(base))
    project = str(root) if root is not None else base

    dirs: list[str] = []
    for raw in paths:
        real = _real_input(raw, base=base, prefixes=prefixes)
        dirs.append(real if os.path.isdir(real) else os.path.dirname(real))

    planned: list[ScanRoot] = []
    for directory in _outermost(dirs):
        real_path = Path(directory)
        run_dir = find_run_dir(real_path)
        config = find_config(run_dir)
        try:
            identity = _identity(real_path)
            run_dir_identity = _identity(run_dir)
        except OSError as exc:
            raise ScanScopeError(
                f"Trivy input {directory} vanished while it was checked ({exc}); "
                "nothing was scanned.",
            ) from exc
        planned.append(
            ScanRoot(
                real=real_path,
                identity=identity,
                run_dir=run_dir,
                run_dir_identity=run_dir_identity,
                config=config,
                ignorefile=plan_policy_file(
                    run_dir,
                    config,
                    boundary=_policy_boundary(run_dir, project=project),
                ),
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
