"""Where Trivy runs and which of the user's own files it reads.

lintro scans exactly the directories the user named, under one rule: a Trivy
scan input may not contain a symlink component. Relative inputs are taken
from the real invocation directory (``os.getcwd()``; ``$PWD`` is never read)
and absolute ones from ``/`` exactly as typed, with only a leading root-owned
``/tmp``, ``/var`` or ``/etc`` link replaced by its real path. Several inputs
are scanned one directory each, never widened to a common ancestor, and
findings are reported under the path the user typed.

Trivy runs as the user would run it by hand: from the directory that holds
their Trivy config, with the scan directory as a relative target. That
policy root is the nearest directory at or above the scan directory, up to
the project root, holding ``trivy.yaml``, ``.trivy.yaml`` or
``.trivyignore``; with none, it is the scan directory itself and the target
is ``.``. Trivy reads its config, ignore file and everything they reference
itself, from its working directory. lintro adds only ``--config .trivy.yaml``
when that is the config present, since Trivy looks for ``trivy.yaml`` alone.
The search stops at the project root, so a policy file in a far ancestor
such as ``/tmp`` or ``/`` is never used.

Every directory is held by descriptor, never looked up again by name. An
input is opened one component at a time from ``/``, each component relative
to the directory before it and with ``O_NOFOLLOW``, so the walk itself is the
no-symlink rule. Right before Trivy starts, that walk is repeated from ``/``
through the policy root down to the scan directory, and every directory must
have the device and inode the first walk recorded. Trivy is started inside
the held policy root (``fchdir``, see :mod:`lintro.utils.fd_exec`). After it
exits, the target is looked up again from the held policy root and must still
be the held scan directory, or the scan is incomplete. lintro reads the
ignore file itself, through the held policy root, only to report what it
suppressed.

Guarantee: Trivy runs in the policy root validated when the run started,
whatever happens to names above it. Someone who can rename or modify things
inside that project tree during the scan is out of scope: they could equally
edit ``trivy.yaml`` or ``.trivyignore``.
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
    identity_below,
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
        run_dir: The policy root, where Trivy runs: the nearest directory at
            or above the scan directory holding a policy file, else the scan
            directory.
        run_index: Its index among the held directories from ``/``.
        config: The Trivy config file there, if any.
        ignorefile: The ignore file Trivy applies.
        problem: Why the scan cannot run with this policy, else None.
    """

    run_dir: str
    run_index: int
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


#: Environment variable that names Trivy's ignore file, ahead of the config.
_IGNOREFILE_ENV: str = "TRIVY_IGNOREFILE"


def _configured_ignorefile(config: Found | None) -> str | None:
    """Return the ignore file an explicit setting names, if any.

    ``TRIVY_IGNOREFILE`` wins over the config's ``ignorefile`` key, as in
    Trivy itself.

    Args:
        config: The config as read, or None without one.

    Returns:
        The explicitly named file, even when that is ``.trivyignore``, or
        None when nothing names one.
    """
    from_env = os.environ.get(_IGNOREFILE_ENV)
    if from_env:
        return from_env
    if config is None:
        return None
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
    found_config: Found | None = None
    refused: str | None = None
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
        found_config = candidate
        if not is_within(candidate.real, boundary):
            refused = f"{config.path} leads outside {boundary}, to {candidate.real}"
        break
    explicit = _configured_ignorefile(found_config)
    name = explicit or DEFAULT_IGNOREFILE
    named = Path(name) if os.path.isabs(name) else Path(run_dir, name)
    ignore = _lookup(run, name)
    if refused is None and not is_within(ignore.real, boundary):
        refused = f"{named} leads outside {boundary}, to {ignore.real}"
    problem = ignore.problem
    if problem is None and ignore.data is None and explicit is not None:
        problem = f"the ignore file {named} that the Trivy settings name is missing"
    return Policy(
        run_dir=run_dir,
        run_index=run,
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


def policy_arguments(policy: Policy) -> list[str]:
    """Return the only policy flag lintro adds to Trivy's command.

    Trivy runs in the policy root and finds ``trivy.yaml``, the ignore file
    and what they reference there itself. It does not look for
    ``.trivy.yaml``, so that file is named, relative to the policy root.

    Args:
        policy: The policy read for the scan.

    Returns:
        ``--config .trivy.yaml`` when that is the config, else nothing.
    """
    config = policy.config
    if config is None or config.name == CONFIG_NAMES[0]:
        return []
    return ["--config", config.name]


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
        policy_fd: Descriptor of the policy root; Trivy starts inside it.
        scan_fd: Descriptor of the scan directory.
        target: The scan directory relative to the policy root, ``.`` when
            they are the same.
        policy: The policy read through the held directories.
    """

    root: ScanRoot
    policy_fd: int
    scan_fd: int
    target: str
    policy: Policy

    def scan_unchanged(self) -> bool:
        """Return whether the target still leads to the held scan directory.

        Returns:
            True when ``target``, looked up from the held policy root without
            following a symlink, is the directory held as the scan directory.
        """
        found = identity_below((self.policy.run_dir, self.policy_fd), self.target)
        return found == identity_of(os.fstat(self.scan_fd))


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
    ``O_NOFOLLOW``, through its policy root, and every directory must have
    the identity planning saw. Both descriptors stay open until the block
    ends, so a process started inside the policy root runs there whatever
    happens to names above it.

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
        run = policy.run_index
        yield PinnedRoot(
            root=root,
            policy_fd=stack[run][1],
            scan_fd=stack[-1][1],
            target=os.path.relpath(stack[-1][0], stack[run][0]),
            policy=policy,
        )


def scan_argument(target: str) -> str:
    """Return the scan target as Trivy's command line names it.

    ``os.path.relpath`` drops the ``./`` that keeps a relative name such as
    ``--help`` from reading as an option; it is put back. The command also
    places ``--`` before it.

    Args:
        target: The scan directory relative to the policy root.

    Returns:
        ``target`` itself when absolute or already ``.``-led, else ``./`` and it.
    """
    if os.path.isabs(target) or target == "." or target.startswith(("./", "../")):
        return target
    return f"./{target}"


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
