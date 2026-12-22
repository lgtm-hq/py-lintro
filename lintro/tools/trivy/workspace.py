"""Where Trivy runs and which of the user's own files it reads.

lintro passes Trivy's policy through untouched: Trivy reads ``trivy.yaml``
and ``.trivyignore`` from its working directory itself. lintro only chooses
that directory, the nearest one at or above the scan root that holds one of
those files, so a scan of a subdirectory still sees the project's policy.
The upward search stops at the project root, so a policy file in a far
ancestor such as ``/tmp`` or ``/`` is never picked up.

lintro also chooses the scan roots, under one rule: a Trivy scan input may
not contain a symlink component. Relative inputs are taken from the real
invocation directory (``os.getcwd()``; ``$PWD`` is never read) and absolute
ones from ``/`` exactly as typed. Every component the input names is checked
without following links, and its type and device/inode are recorded, so the
path the user typed is the path Trivy scans, and findings are reported under
it. Several inputs are scanned one directory each, never widened to a common
ancestor.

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


def _rebase_system(path: str, links: dict[str, str]) -> str:
    """Return ``path`` with a leading root-owned system link replaced.

    Args:
        path: Absolute path, as typed.
        links: The root-owned system links and their real paths.

    Returns:
        The rewritten path, or ``path`` when it starts with no such link.
    """
    for link, real in links.items():
        if path == link:
            return real
        if path.startswith(link + os.sep):
            return real + path[len(link) :]
    return path


#: Device and inode of a walked component.
Identity = tuple[int, int]


@dataclass(frozen=True)
class _Walked:
    """What the component walk of one input observed.

    Attributes:
        directory: Directory to scan: the input itself when it is a
            directory, else the directory holding the regular file it names.
        chain: Device and inode of ``directory`` and of every directory
            above it, as ``lstat`` saw them during the walk.
    """

    directory: str
    chain: dict[str, Identity]


def _lstat_component(raw: str, path: str) -> os.stat_result:
    """Return ``lstat`` of one input component, refusing a symlink.

    Args:
        raw: The input as given, for the message.
        path: The component's path.

    Returns:
        Its ``lstat`` result.

    Raises:
        ScanScopeError: It is missing or a symlink.
    """
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise ScanScopeError(
            f"Trivy input {raw} does not exist ({path}: {exc.strerror}); "
            "nothing was scanned.",
        ) from exc
    if stat.S_ISLNK(info.st_mode):
        raise ScanScopeError(
            f"Trivy input {raw} goes through the symlink {path} "
            f"(-> {os.path.realpath(path)}); nothing was scanned. "
            "lintro scans only paths without symlinks: pass the real path "
            "instead.",
        )
    return info


def _walk_input(raw: str, *, base: str, system: dict[str, str]) -> _Walked:
    """Walk an input one component at a time, refusing any symlink.

    The walk starts at ``/`` and, for a relative input, first descends to
    ``base``. An absolute input is walked exactly as typed; only a leading
    root-owned system link is replaced. ``.`` is skipped, ``..`` returns to
    the directory the walk came from, and every other component is checked
    with ``lstat``. Since no component is a link, the lexical parent is the
    real one. A ``..`` that cancels a link, as in ``out/..``, still names
    that link and is refused.

    Every component followed by more of the input must be a directory. The
    last one must be a directory, which is scanned, or a regular file, whose
    containing directory is scanned. That choice uses the type seen here;
    nothing is looked up again by following links.

    Args:
        raw: The input as given.
        base: Real invocation directory.
        system: Root-owned system links and their real paths.

    Returns:
        The directory to scan and the identities seen on the way.

    Raises:
        ScanScopeError: A component is a symlink, missing, or of the wrong
            type.
    """
    stack: list[tuple[str, os.stat_result]] = [(os.sep, os.lstat(os.sep))]
    if os.path.isabs(raw):
        parts = _rebase_system(raw, system).split(os.sep)
    else:
        for part in base.split(os.sep):
            if part:
                path = os.path.join(stack[-1][0], part)
                stack.append((path, _lstat_component(raw, path)))
        parts = raw.split(os.sep)
    for index, part in enumerate(parts):
        if part in ("", "."):
            continue
        if part == "..":
            if len(stack) > 1:
                stack.pop()
            continue
        path = os.path.join(stack[-1][0], part)
        stack.append((path, _lstat_component(raw, path)))
        if index < len(parts) - 1 and not stat.S_ISDIR(stack[-1][1].st_mode):
            raise ScanScopeError(
                f"Trivy input {raw} goes through {path}, which is not a "
                "directory; nothing was scanned.",
            )
    path, info = stack[-1]
    if stat.S_ISREG(info.st_mode):
        stack.pop()
    elif not stat.S_ISDIR(info.st_mode):
        raise ScanScopeError(
            f"Trivy input {raw} names {path}, which is neither a directory "
            "nor a regular file; nothing was scanned.",
        )
    return _Walked(
        directory=stack[-1][0],
        chain={p: (i.st_dev, i.st_ino) for p, i in stack},
    )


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


def _unchanged(path: str | Path, identity: Identity) -> str | None:
    """Return why a walked directory no longer is the one that was walked.

    It held no symlink when walked, so a path that now resolves elsewhere
    was swapped. It is checked with ``lstat`` and never followed.

    Args:
        path: Directory as walked.
        identity: Device and inode seen during the walk.

    Returns:
        The reason, or None when it is the same directory.
    """
    now = os.path.realpath(path)
    if now != str(path):
        return f"{path} now leads to {now} through a symlink"
    try:
        info = os.lstat(path)
    except OSError:
        return f"{path} no longer exists"
    if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != identity:
        return f"{path} was replaced by another directory"
    return None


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
        identity: Device and inode of ``real``, as the input walk saw it.
        run_dir: Real directory Trivy runs in, where its policy lives.
        run_dir_identity: Device and inode of ``run_dir``, as the input walk
            saw it (``real`` or a directory above it).
        config: The Trivy config file in ``run_dir``, if any.
        ignorefile: The ignore file Trivy reads in this run, fixed by real
            path and identity.
    """

    real: Path
    identity: Identity
    run_dir: Path
    run_dir_identity: Identity
    config: Path | None
    ignorefile: PolicyFile


def _require_unchanged(path: str | Path, identity: Identity) -> None:
    """Refuse the run when a walked directory changed during planning.

    Args:
        path: Directory as walked.
        identity: Device and inode seen during the walk.

    Raises:
        ScanScopeError: It is no longer the directory that was walked.
    """
    changed = _unchanged(path, identity)
    if changed is not None:
        raise ScanScopeError(
            f"Trivy input {path} changed while it was checked ({changed}); "
            "nothing was scanned.",
        )


def scan_root_changed(root: ScanRoot) -> str | None:
    """Return why a planned scan root no longer is what was walked.

    Args:
        root: The planned root.

    Returns:
        The reason, or None when both directories are unchanged.
    """
    return _unchanged(root.real, root.identity) or _unchanged(
        root.run_dir,
        root.run_dir_identity,
    )


def plan_scan_roots(paths: list[str], *, cwd: str | None = None) -> list[ScanRoot]:
    """Return the directories ``trivy fs`` scans for the given inputs.

    The invocation directory is ``os.getcwd()`` resolved once to its real
    path; ``$PWD`` is never read. Relative inputs start there, so a checkout
    reached through a symlink works for every relative input. An absolute
    input is walked from ``/`` exactly as typed: only a leading root-owned
    ``/tmp``, ``/var`` or ``/etc`` link is replaced by its real path. An
    absolute input spelled through any other symlink, including a symlinked
    spelling of the checkout itself, is refused; pass the real path. No
    component of any input may be a symlink, inside the project or outside
    it: such an input, or a missing one, refuses the whole run before Trivy
    starts. The typed path is therefore the scanned path. A real directory
    named outside the project is scanned as given.

    A regular file input is scanned through its directory. Inputs are never
    widened to a common ancestor: each distinct directory is scanned on its
    own, and one that lies inside another is dropped. Each selected
    directory, and the directory Trivy runs in, must still have the identity
    the walk recorded before its policy is planned.

    Args:
        paths: Input file or directory paths (non-empty).
        cwd: Invocation directory. Defaults to the current directory.

    Returns:
        The planned roots, outermost only, sorted by path.

    Raises:
        ScanScopeError: An input is missing, has a symlink component, is
            neither a directory nor a regular file, or changed while it was
            planned.
    """
    base = os.path.realpath(cwd if cwd is not None else os.getcwd())
    system = _system_links()
    root = _project_root(Path(base))
    project = str(root) if root is not None else base

    chain: dict[str, Identity] = {}
    dirs: list[str] = []
    for raw in paths:
        walked = _walk_input(raw, base=base, system=system)
        for path, identity in walked.chain.items():
            if chain.setdefault(path, identity) != identity:
                raise ScanScopeError(
                    f"Trivy input {raw}: {path} changed while the inputs were "
                    "checked; nothing was scanned.",
                )
        dirs.append(walked.directory)

    planned: list[ScanRoot] = []
    for directory in _outermost(dirs):
        identity = chain[directory]
        _require_unchanged(directory, identity)
        run_dir = find_run_dir(Path(directory))
        run_dir_identity = chain.get(str(run_dir))
        if run_dir_identity is None:
            raise ScanScopeError(
                f"Trivy input {directory} changed while it was checked "
                f"({run_dir} is not a directory the input walk saw); "
                "nothing was scanned.",
            )
        _require_unchanged(run_dir, run_dir_identity)
        config = find_config(run_dir)
        planned.append(
            ScanRoot(
                real=Path(directory),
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
