"""Directories held open by descriptor, for the Trivy plugin.

Every path here is walked one component at a time from ``/``: each component
is looked up relative to the directory held before it and opened with
``O_NOFOLLOW``, so no component can be a symlink and each descriptor is the
exact directory the walk checked. A name changed afterwards, above or at a
held directory, does not change what the descriptor refers to.

POSIX only: :data:`DESCRIPTORS_SUPPORTED` is False where ``dir_fd``,
``O_NOFOLLOW`` or ``fchdir`` are missing (Windows).
"""

from __future__ import annotations

import os
import stat
from collections import deque
from contextlib import ExitStack
from dataclasses import dataclass

from lintro.utils.path_filtering import PROJECT_ROOT_MARKERS

#: Most directories the upward searches inspect, counting the start.
MAX_SEARCH_DEPTH: int = 20

#: Most symlinks followed while resolving one policy file, as the kernel's.
_MAX_LINKS: int = 40

#: Whether this platform can open a path one component at a time relative to
#: a held directory, refuse a symlink there, and start a process inside a
#: held directory. Windows cannot; lintro does not run Trivy there.
DESCRIPTORS_SUPPORTED: bool = (
    hasattr(os, "O_NOFOLLOW")
    and hasattr(os, "O_DIRECTORY")
    and hasattr(os, "fchdir")
    and os.open in os.supports_dir_fd
    and os.stat in os.supports_dir_fd
    and os.readlink in os.supports_dir_fd
    and os.stat in os.supports_follow_symlinks
)

_CLOEXEC: int = getattr(os, "O_CLOEXEC", 0)
_DIR_FLAGS: int = (
    os.O_RDONLY
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | _CLOEXEC
)
_FILE_FLAGS: int = (
    os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | _CLOEXEC
)

#: Device and inode of a file or directory.
Identity = tuple[int, int]

#: A held directory: its real path (as walked, no symlink) and descriptor.
Held = tuple[str, int]


class ScanScopeError(ValueError):
    """An input would take Trivy's scan somewhere lintro refuses to go."""


def is_within(path: str, root: str) -> bool:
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


def identity_of(info: os.stat_result) -> Identity:
    """Return the device and inode of a stat result.

    Args:
        info: The stat result.

    Returns:
        ``(st_dev, st_ino)``.
    """
    return info.st_dev, info.st_ino


#: The only symlinks an absolute input may pass through: these entries
#: directly under ``/``, and only when root owns the link. They are resolved
#: once per run (macOS links them to ``/private/...``). Any other symlink in
#: an input is refused.
_SYSTEM_LINKS: tuple[str, ...] = ("/tmp", "/var", "/etc")  # nosec B108


def system_links() -> dict[str, str]:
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


# --- Holding directories ---------------------------------------------------


def open_root(closer: ExitStack) -> Held:
    """Open ``/`` and keep it open until ``closer`` closes.

    Args:
        closer: Owns the descriptor.

    Returns:
        ``/`` and its descriptor.
    """
    fd = os.open(os.sep, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _CLOEXEC)
    closer.callback(os.close, fd)
    return os.sep, fd


def _open_dir(parent: Held, name: str, closer: ExitStack) -> Held:
    """Open the directory ``name`` inside a held directory, never a symlink.

    Args:
        parent: The held directory.
        name: One path component.
        closer: Owns the new descriptor.

    Returns:
        The directory's path and descriptor. ``os.open`` raises ``OSError``
        when it is missing, a symlink, or not a directory.
    """
    fd = os.open(name, _DIR_FLAGS, dir_fd=parent[1])
    closer.callback(os.close, fd)
    return os.path.join(parent[0], name), fd


def lstat_in(parent: Held, name: str) -> os.stat_result | None:
    """Return ``lstat`` of ``name`` inside a held directory.

    Args:
        parent: The held directory.
        name: One path component.

    Returns:
        The stat result, or None when it does not exist.
    """
    try:
        return os.stat(name, dir_fd=parent[1], follow_symlinks=False)
    except OSError:
        return None


def _input_step(
    raw: str,
    parent: Held,
    name: str,
    *,
    last: bool,
    closer: ExitStack,
) -> Held | None:
    """Take one step of an input walk, refusing a symlink.

    Args:
        raw: The input as given, for messages.
        parent: The held directory the step starts in.
        name: The component.
        last: Whether no further component follows.
        closer: Owns the new descriptor.

    Returns:
        The held directory, or None for a regular file as the last component.

    Raises:
        ScanScopeError: It is missing, a symlink, of the wrong type, or it
            changed between its ``lstat`` and its opening.
    """
    path = os.path.join(parent[0], name)
    info = lstat_in(parent, name)
    if info is None:
        raise ScanScopeError(
            f"Trivy input {raw} does not exist ({path}); nothing was scanned.",
        )
    if stat.S_ISLNK(info.st_mode):
        try:
            target = os.readlink(name, dir_fd=parent[1])
        except OSError:
            target = "?"
        raise ScanScopeError(
            f"Trivy input {raw} goes through the symlink {path} (-> {target}); "
            "nothing was scanned. lintro scans only paths without symlinks: "
            "pass the real path instead.",
        )
    if stat.S_ISDIR(info.st_mode):
        try:
            held = _open_dir(parent, name, closer)
        except OSError as exc:
            raise ScanScopeError(
                f"Trivy input {path} changed while it was checked "
                f"({exc.strerror}); nothing was scanned.",
            ) from exc
        if identity_of(os.fstat(held[1])) != identity_of(info):
            raise ScanScopeError(
                f"Trivy input {path} changed while it was checked; nothing was "
                "scanned.",
            )
        return held
    if not last:
        raise ScanScopeError(
            f"Trivy input {raw} goes through {path}, which is not a "
            "directory; nothing was scanned.",
        )
    if stat.S_ISREG(info.st_mode):
        return None
    raise ScanScopeError(
        f"Trivy input {raw} names {path}, which is neither a directory nor a "
        "regular file; nothing was scanned.",
    )


def walk(
    raw: str,
    parts: list[str],
    start: list[Held],
    closer: ExitStack,
) -> list[Held]:
    """Walk ``parts`` from ``start``, holding every directory on the way.

    ``.`` is skipped and ``..`` returns to the directory the walk came
    from: no component is a symlink, so that is its real parent. A ``..``
    that cancels a link, as in ``out/..``, still names that link and is
    refused. A regular file as the last component leaves the walk in the
    directory holding it.

    Args:
        raw: The input as given, for messages.
        parts: Path components.
        start: Held directories from ``/`` to where the walk begins.
        closer: Owns the descriptors opened.

    Returns:
        The held directories from ``/`` to the directory to scan.
    """
    stack = list(start)
    for index, part in enumerate(parts):
        if part in ("", "."):
            continue
        if part == "..":
            if len(stack) > 1:
                stack.pop()
            continue
        held = _input_step(
            raw,
            stack[-1],
            part,
            last=index == len(parts) - 1,
            closer=closer,
        )
        if held is not None:
            stack.append(held)
    return stack


def walk_input(
    raw: str,
    *,
    base: list[Held],
    system: dict[str, str],
    closer: ExitStack,
) -> list[Held]:
    """Walk one input, refusing any symlink component.

    Args:
        raw: The input as given.
        base: Held directories from ``/`` to the invocation directory.
        system: Root-owned system links and their real paths.
        closer: Owns the descriptors opened.

    Returns:
        The held directories from ``/`` to the directory to scan.
    """
    if os.path.isabs(raw):
        return walk(raw, _rebase_system(raw, system).split(os.sep), base[:1], closer)
    return walk(raw, raw.split(os.sep), base, closer)


def held_chain(stack: list[Held]) -> tuple[tuple[str, Identity], ...]:
    """Return the path and identity of each held directory.

    Args:
        stack: Held directories.

    Returns:
        Their paths and device/inode pairs, read from the descriptors.
    """
    return tuple((path, identity_of(os.fstat(fd))) for path, fd in stack)


def pin_chain(chain: tuple[tuple[str, Identity], ...], closer: ExitStack) -> list[Held]:
    """Open a planned directory again from ``/`` and check every identity.

    Args:
        chain: Path and identity of ``/`` and of every directory down to
            the planned one, as planning saw them.
        closer: Owns the descriptors opened.

    Returns:
        The held directories, the planned one last.

    Raises:
        ScanScopeError: A directory on the way is missing, is now a symlink
            or another directory. The message names it.
    """
    stack = [open_root(closer)]
    if identity_of(os.fstat(stack[0][1])) != chain[0][1]:
        raise ScanScopeError(f"{os.sep} was replaced")
    for path, identity in chain[1:]:
        name = os.path.basename(path)
        try:
            held = _open_dir(stack[-1], name, closer)
        except OSError as exc:
            info = lstat_in(stack[-1], name)
            if info is None:
                raise ScanScopeError(f"{path} no longer exists") from exc
            if stat.S_ISLNK(info.st_mode):
                raise ScanScopeError(f"{path} was replaced by a symlink") from exc
            raise ScanScopeError(f"{path} is no longer a directory") from exc
        if identity_of(os.fstat(held[1])) != identity:
            raise ScanScopeError(f"{path} was replaced by another directory")
        stack.append(held)
    return stack


def identity_below(start: Held, relative: str) -> Identity | None:
    """Return the identity of a directory reached from a held one by name.

    Each component of ``relative`` is opened relative to the directory before
    it with ``O_NOFOLLOW``, as Trivy resolves its relative scan target from
    its working directory, except that a symlink stops the walk.

    Args:
        start: The held directory ``relative`` is taken from.
        relative: Path without ``..`` components, or ``.``.

    Returns:
        Its device and inode, or None when a component is missing, a
        symlink or not a directory.
    """
    with ExitStack() as closer:
        held = start
        for part in relative.split(os.sep):
            if part in ("", "."):
                continue
            try:
                held = _open_dir(held, part, closer)
            except OSError:
                return None
        return identity_of(os.fstat(held[1]))


def project_index(stack: list[Held]) -> int | None:
    """Return where in ``stack`` the project root of its last entry is.

    Args:
        stack: Held directories from ``/`` down.

    Returns:
        The index of the nearest directory at or above the last one holding
        ``.git``, else the nearest one holding any lintro project marker
        (both searches bounded), else None.
    """
    nearest = range(len(stack) - 1, max(-1, len(stack) - 1 - MAX_SEARCH_DEPTH), -1)
    for index in nearest:
        if lstat_in(stack[index], ".git") is not None:
            return index
    for index in nearest:
        if any(lstat_in(stack[index], m) is not None for m in PROJECT_ROOT_MARKERS):
            return index
    return None


@dataclass(frozen=True)
class Found:
    """A policy file looked up through held directories.

    Attributes:
        real: Its real path, or the path it would have when missing.
        identity: Device and inode, or None when it is missing.
        data: Its bytes, or None when missing or unreadable.
        problem: Why it cannot be used (not a regular file, unreadable, too
            many links), else None.
    """

    real: str
    identity: Identity | None = None
    data: bytes | None = None
    problem: str | None = None


def read_file(start: list[Held], name: str, closer: ExitStack) -> Found:
    """Find and read a policy file, following symlinks one held hop at a time.

    Each component is looked up relative to the directory held before it
    and opened with ``O_NOFOLLOW``. A symlink is read with ``readlink``
    relative to its held directory and its target walked the same way, so
    the file read is the one the held directories lead to, whatever their
    names do meanwhile.

    Args:
        start: Held directories from ``/`` to where ``name`` is relative to.
        name: Relative or absolute file name.
        closer: Owns the descriptors opened.

    Returns:
        What was found.
    """
    stack = start[:1] if os.path.isabs(name) else list(start)
    parts: deque[str] = deque(name.split(os.sep))
    links = 0
    while parts:
        part = parts.popleft()
        if part in ("", "."):
            continue
        if part == "..":
            if len(stack) > 1:
                stack.pop()
            continue
        parent = stack[-1]
        path = os.path.join(parent[0], part)
        info = lstat_in(parent, part)
        if info is None:
            return Found(real=os.path.normpath(os.path.join(path, *parts)))
        if stat.S_ISLNK(info.st_mode):
            links += 1
            if links > _MAX_LINKS:
                return Found(real=path, problem=f"{name} has too many symlinks")
            target = os.readlink(part, dir_fd=parent[1])
            if os.path.isabs(target):
                stack = stack[:1]
            parts.extendleft(reversed(target.split(os.sep)))
            continue
        if any(p not in ("", ".") for p in parts):
            if not stat.S_ISDIR(info.st_mode):
                return Found(real=os.path.normpath(os.path.join(path, *parts)))
            try:
                stack.append(_open_dir(parent, part, closer))
            except OSError as exc:
                return Found(real=path, problem=f"{path}: {exc.strerror}")
            continue
        if not stat.S_ISREG(info.st_mode):
            return Found(real=path, problem=f"{path} is not a regular file")
        return _read_regular(parent, part, path)
    real = stack[-1][0]
    return Found(real=real, problem=f"{real} is not a regular file")


def _read_regular(parent: Held, name: str, path: str) -> Found:
    """Read a regular file inside a held directory, never through a link.

    Args:
        parent: The held directory.
        name: The file's name in it.
        path: Its real path, for messages.

    Returns:
        Its identity and bytes, or the problem.
    """
    try:
        fd = os.open(name, _FILE_FLAGS, dir_fd=parent[1])
    except OSError as exc:
        return Found(real=path, problem=f"{path}: {exc.strerror}")
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            return Found(real=path, problem=f"{path} is not a regular file")
        try:
            data = handle.read()
        except OSError as exc:
            return Found(real=path, problem=f"{path}: {exc.strerror}")
    return Found(real=path, identity=identity_of(info), data=data)
