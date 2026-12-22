"""Where Trivy runs and which of the user's own files it reads.

lintro scans exactly the directories the user named, under one rule: a Trivy
scan input may not contain a symlink component. Relative inputs are taken
from the real invocation directory (``os.getcwd()``; ``$PWD`` is never read)
and absolute ones from ``/`` exactly as typed, with only a leading root-owned
``/tmp``, ``/var`` or ``/etc`` link replaced by its real path. Several inputs
are scanned one directory each, never widened to a common ancestor, and
findings are reported under the path the user typed.

Every directory is held by descriptor, never looked up again by name. An
input is opened one component at a time from ``/``, each component relative
to the directory before it and with ``O_NOFOLLOW``, so the walk itself is the
no-symlink rule. Right before Trivy starts, its scan directory is opened again
the same way and must have the device and inode the first walk recorded for
it and for every directory above it. Trivy is then started inside that open
directory (``fchdir``) and told to scan ``.``. Renaming or swapping a
directory above it, or the directory itself, during the scan changes nothing
Trivy sees.

Trivy's policy is read the same way: ``trivy.yaml``, ``.trivy.yaml`` and the
ignore file are found and read through the held directories, a symlink among
them is followed one descriptor-relative hop at a time, and Trivy receives
private copies of exactly those bytes (``--config`` and ``--ignorefile``).
The directory searched for policy is the nearest one at or above the scan
directory holding a policy file; the search stops at the project root, so a
policy file in a far ancestor such as ``/tmp`` or ``/`` is never used.

Guarantee: Trivy scans exactly the directory validated when the run started,
with exactly the policy lintro read, even if names above it change during the
run. Someone who can change files inside the scanned tree during the scan
changes what is scanned; lintro does not, and cannot, protect against that.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from loguru import logger

from lintro.tools.trivy.held import (
    DESCRIPTORS_SUPPORTED,
    MAX_SEARCH_DEPTH,
    Found,
    Held,
    Identity,
    held_chain,
    identity_of,
    is_within,
    open_root,
    pin_chain,
    project_index,
    read_file,
    system_links,
    walk,
)
from lintro.tools.trivy.held import ScanScopeError as ScanScopeError
from lintro.tools.trivy.held import walk_input as walk_input
from lintro.utils.yaml_loader import safe_load

#: Config files Trivy reads by default (``trivy.yaml``) or that the issue
#: tracker's convention allows (``.trivy.yaml``).
CONFIG_NAMES: tuple[str, ...] = ("trivy.yaml", ".trivy.yaml")

#: Ignore file Trivy reads by default.
DEFAULT_IGNOREFILE: str = ".trivyignore"

#: Files whose presence makes a directory the one Trivy's policy comes from.
_POLICY_FILES: tuple[str, ...] = (*CONFIG_NAMES, DEFAULT_IGNOREFILE)

# --- Reading policy through held directories --------------------------------


@dataclass(frozen=True)
class PolicyFile:
    """A Trivy config or ignore file, as read through held directories.

    Attributes:
        name: The file as named, relative to the policy directory or
            absolute, as Trivy would have reported it.
        path: The file as named (directory plus ``name``).
        real: Its real path.
        identity: Device and inode; None when it is missing.
        data: The bytes Trivy receives; None when it is missing.
        refused: Why lintro does not report its entries (it, or the config
            naming it, lies outside the project), else None. Trivy still
            receives it.
    """

    name: str
    path: Path
    real: str
    identity: Identity | None
    data: bytes | None
    refused: str | None = None

    @property
    def key(self) -> Identity | str:
        """Return what identifies this file across scans.

        Returns:
            Device and inode for an existing file, else the real path, so
            two spellings of one file, or a symlink to it, share a key.
        """
        return self.identity if self.identity is not None else self.real

    @property
    def text(self) -> str | None:
        """Return the text lintro classifies.

        Returns:
            The decoded text, ``""`` for a missing file, or None when lintro
            will not or cannot read it.
        """
        if self.refused is not None:
            return None
        if self.data is None:
            return ""
        try:
            return self.data.decode("utf-8")
        except UnicodeDecodeError as exc:
            logger.debug("[trivy] Could not decode {}: {}", self.real, exc)
            return None


@dataclass(frozen=True)
class Policy:
    """The policy one scan uses, read through its held directories.

    Attributes:
        run_dir: Directory the policy came from: the nearest one at or above
            the scan directory holding a policy file, else the scan
            directory.
        config: The Trivy config file there, if any.
        ignorefile: The ignore file Trivy applies.
        problem: Why the scan cannot run with this policy, else None.
    """

    run_dir: str
    config: PolicyFile | None
    ignorefile: PolicyFile
    problem: str | None = None


def _policy_boundary(stack: list[Held], run_index: int, project: str) -> str:
    """Return the directory a policy's files must lie in to be reported.

    Args:
        stack: Held directories from ``/`` to the scan directory.
        run_index: Index of the policy directory in ``stack``.
        project: Real project directory of the invocation.

    Returns:
        The invocation's project when the policy directory is inside it,
        else the policy directory's own project, else the policy directory.
    """
    run_dir = stack[run_index][0]
    if is_within(run_dir, project):
        return project
    own = project_index(stack[: run_index + 1])
    return stack[own][0] if own is not None else run_dir


def _configured_ignorefile(config: Found) -> str | None:
    """Return the ``ignorefile`` a Trivy config sets, if any.

    Args:
        config: The config as read.

    Returns:
        The configured name, or None.
    """
    try:
        data: Any = safe_load((config.data or b"").decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        logger.debug("[trivy] Could not read {}: {}", config.real, exc)
        return None
    configured = data.get("ignorefile") if isinstance(data, dict) else None
    return configured if isinstance(configured, str) and configured else None


def _plan_policy(stack: list[Held], *, project: str, closer: ExitStack) -> Policy:
    """Find and read the policy of a held scan directory.

    The policy directory is the nearest one from the scan directory up to
    its project root (its git root, else the nearest lintro project marker)
    holding a Trivy config or ignore file. Without a project root only the
    scan directory is considered.

    Args:
        stack: Held directories from ``/`` to the scan directory.
        project: Real project directory of the invocation.
        closer: Owns the descriptors opened.

    Returns:
        The policy.
    """
    scan = len(stack) - 1
    own = project_index(stack)
    lowest = scan if own is None else max(own, scan - MAX_SEARCH_DEPTH + 1)
    found: dict[tuple[int, str], Found] = {}

    def _lookup(index: int, name: str) -> Found:
        if (index, name) not in found:
            found[index, name] = read_file(stack[: index + 1], name, closer)
        return found[index, name]

    run = next(
        (
            index
            for index in range(scan, lowest - 1, -1)
            if any(_lookup(index, name).data is not None for name in _POLICY_FILES)
        ),
        scan,
    )
    run_dir = stack[run][0]
    boundary = _policy_boundary(stack, run, project)
    config: PolicyFile | None = None
    refused: str | None = None
    name = DEFAULT_IGNOREFILE
    for config_name in CONFIG_NAMES:
        candidate = _lookup(run, config_name)
        if candidate.data is None:
            continue
        config = PolicyFile(
            name=config_name,
            path=Path(run_dir, config_name),
            real=candidate.real,
            identity=candidate.identity,
            data=candidate.data,
        )
        if not is_within(candidate.real, boundary):
            refused = f"{config.path} leads outside {boundary}, to {candidate.real}"
        name = _configured_ignorefile(candidate) or name
        break
    named = Path(name) if os.path.isabs(name) else Path(run_dir, name)
    ignore = _lookup(run, name)
    if refused is None and not is_within(ignore.real, boundary):
        refused = f"{named} leads outside {boundary}, to {ignore.real}"
    problem = ignore.problem
    named_by_config = config is not None and name != DEFAULT_IGNOREFILE
    if problem is None and ignore.data is None and named_by_config:
        problem = f"the ignore file {named} that the Trivy config names is missing"
    return Policy(
        run_dir=run_dir,
        config=config,
        ignorefile=PolicyFile(
            name=name,
            path=named,
            real=ignore.real,
            identity=ignore.identity,
            data=ignore.data,
            refused=refused,
        ),
        problem=problem,
    )


def policy_arguments(policy: Policy, private: Path) -> list[str]:
    """Write private copies of a policy and return the Trivy flags for them.

    Trivy receives the bytes lintro read through the held directories, in a
    directory only this process can reach, so no rename anywhere in the
    user's tree can point it at another file. The copies keep their names,
    so Trivy still tells a ``.trivyignore.yaml`` from a plain list.

    Args:
        policy: The policy read for the scan.
        private: A directory private to this run.

    Returns:
        ``--config`` and ``--ignorefile`` with the copies' paths.
    """
    config = policy.config
    copies = (
        ("config", config.path.name if config else CONFIG_NAMES[0], config),
        ("ignore", policy.ignorefile.path.name, policy.ignorefile),
    )
    flags: list[str] = []
    for kind, name, source in copies:
        folder = private / kind
        folder.mkdir(mode=0o700)
        target = folder / name
        fd = os.open(
            target,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        with os.fdopen(fd, "wb") as handle:
            handle.write((source.data or b"") if source is not None else b"")
        flags.extend(["--config" if kind == "config" else "--ignorefile", str(target)])
    return flags


# --- Planning and pinning scan roots ---------------------------------------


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
        if kept and is_within(directory, kept[-1]):
            continue
        kept.append(directory)
    return sorted(kept)


@dataclass(frozen=True)
class ScanRoot:
    """One directory Trivy scans, fixed when the inputs were checked.

    Attributes:
        real: The directory, reached without any symlink, so findings are
            reported under it.
        chain: Path and device/inode of ``/`` and of every directory down to
            ``real``, as the input walk saw them.
        project: Real project directory of the invocation.
        ignorefile_key: Identity of the ignore file planned for the scan.
        ignorefile_name: That file's name, shown as its rows' source.
    """

    real: Path
    chain: tuple[tuple[str, Identity], ...]
    project: str
    ignorefile_key: Identity | str
    ignorefile_name: str

    @property
    def identity(self) -> Identity:
        """Return the device and inode of the scan directory.

        Returns:
            Its identity as the input walk saw it.
        """
        return self.chain[-1][1]


@dataclass(frozen=True)
class PinnedRoot:
    """A scan root held open by descriptor, with the policy read through it.

    Attributes:
        root: The planned root.
        fd: Descriptor of the scan directory; Trivy starts inside it.
        policy: The policy read through the held directories.
    """

    root: ScanRoot
    fd: int
    policy: Policy


def _base_stack(base: str, *, check_cwd: bool, closer: ExitStack) -> list[Held]:
    """Hold the invocation directory and every directory above it.

    Args:
        base: Real invocation directory.
        check_cwd: Whether it must be this process's working directory.
        closer: Owns the descriptors opened.

    Returns:
        The held directories from ``/`` to ``base``.

    Raises:
        ScanScopeError: It cannot be walked without a symlink, or it is no
            longer the working directory it was resolved from.
    """
    stack = walk(base, base.split(os.sep), [open_root(closer)], closer)
    if stack[-1][0] != base:
        raise ScanScopeError(f"Trivy input base {base} is not a directory.")
    if check_cwd and identity_of(os.fstat(stack[-1][1])) != identity_of(
        os.stat(os.curdir),
    ):
        raise ScanScopeError(
            f"The current directory {base} changed while it was checked; "
            "nothing was scanned.",
        )
    return stack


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
    starts. A real directory named outside the project is scanned as given.

    A regular file input is scanned through its directory. Inputs are never
    widened to a common ancestor: each distinct directory is scanned on its
    own, and one that lies inside another is dropped. Each selected
    directory is then opened again and its policy read, which fixes the
    ignore file its scan will use.

    Args:
        paths: Input file or directory paths (non-empty).
        cwd: Invocation directory. Defaults to the current directory.

    Returns:
        The planned roots, outermost only, sorted by path.

    Raises:
        ScanScopeError: This platform cannot hold directories by descriptor,
            or an input is missing, has a symlink component, is neither a
            directory nor a regular file, or changed while it was planned.
    """
    if not DESCRIPTORS_SUPPORTED:
        raise ScanScopeError(
            "lintro runs Trivy only where it can hold the scanned directory "
            "open by descriptor (Linux, macOS and other POSIX systems); "
            "nothing was scanned.",
        )
    base = os.path.realpath(cwd if cwd is not None else os.getcwd())
    system = system_links()
    seen: dict[str, Identity] = {}
    chains: dict[str, tuple[tuple[str, Identity], ...]] = {}
    with ExitStack() as closer:
        base_stack = _base_stack(base, check_cwd=cwd is None, closer=closer)
        index = project_index(base_stack)
        project = base_stack[index][0] if index is not None else base
        for raw in paths:
            with ExitStack() as own:
                chain = held_chain(
                    walk_input(raw, base=base_stack, system=system, closer=own),
                )
            for path, identity in chain:
                if seen.setdefault(path, identity) != identity:
                    raise ScanScopeError(
                        f"Trivy input {raw}: {path} changed while the inputs "
                        "were checked; nothing was scanned.",
                    )
            chains.setdefault(chain[-1][0], chain)

    planned: list[ScanRoot] = []
    for directory in _outermost(list(chains)):
        chain = chains[directory]
        with ExitStack() as closer:
            try:
                stack = pin_chain(chain, closer)
            except ScanScopeError as exc:
                raise ScanScopeError(
                    f"Trivy input {directory} changed while it was checked "
                    f"({exc}); nothing was scanned.",
                ) from exc
            policy = _plan_policy(stack, project=project, closer=closer)
        planned.append(
            ScanRoot(
                real=Path(directory),
                chain=chain,
                project=project,
                ignorefile_key=policy.ignorefile.key,
                ignorefile_name=policy.ignorefile.path.name,
            ),
        )
    return planned


@contextmanager
def pin_scan_root(root: ScanRoot) -> Iterator[PinnedRoot]:
    """Hold a planned root open and read its policy through it.

    The root is opened again from ``/`` one component at a time with
    ``O_NOFOLLOW``, and every directory must have the identity planning saw.
    The descriptor stays open until the block ends, so a process started
    inside it scans this directory whatever happens to names around it.

    Args:
        root: The planned root.

    Yields:
        PinnedRoot: The held root and its policy.

    Raises:
        ScanScopeError: A directory changed since planning, the ignore file
            planned for it was replaced, or its policy cannot be used.
    """
    with ExitStack() as closer:
        try:
            stack = pin_chain(root.chain, closer)
        except ScanScopeError as exc:
            raise ScanScopeError(f"{exc} after it was checked") from exc
        policy = _plan_policy(stack, project=root.project, closer=closer)
        if policy.problem is not None:
            raise ScanScopeError(policy.problem)
        if policy.ignorefile.key != root.ignorefile_key:
            raise ScanScopeError(
                f"{policy.ignorefile.path} was replaced after it was checked",
            )
        yield PinnedRoot(root=root, fd=stack[-1][1], policy=policy)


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
    """Return the directory a scan's policy comes from.

    Args:
        scan_root: Real directory being scanned, reached without a symlink.

    Returns:
        The nearest directory from ``scan_root`` up to its project root
        holding a Trivy config or ignore file, or ``scan_root`` when there
        is none.
    """
    (root,) = plan_scan_roots([str(scan_root)])
    with pin_scan_root(root) as pinned:
        return Path(pinned.policy.run_dir)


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
