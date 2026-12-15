"""Node.js project detection and package-manager selection policy.

``lintro install`` used to pick bun whenever bun happened to be on ``PATH`` and
then emit a **global** ``bun add -g`` regardless of what the project said. In an
npm-first repository with a ``package-lock.json`` that produces two authorities:
direct project commands and editors use the local dependency, while lintro
installs (and, before #1811, sometimes execution) use a global one (#2005).

This module centralises the two decisions that fixes that:

1. **Which manager** — explicit user choice, then the ``packageManager`` field,
   then lockfile evidence, then whatever is installed.
2. **Where** — a project-local dev dependency whenever there is a project
   manifest; global only on explicit request or with no manifest at all.

It also reads the *declared* dependency version so the installer can refuse to
silently replace a project's pin with lintro's manifest recommendation.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from lintro.enums.install_context import PackageManager
from lintro.enums.node_manager_source import NodeManagerSource
from lintro.models.core.node_manager_commands import NodeManagerCommands
from lintro.tools.core.install_strategies.declared_range import range_lowest_major

#: Lockfile name to the manager that writes it. Ordered most-specific first so
#: a repository mid-migration (two lockfiles present) resolves deterministically
#: rather than by directory-listing order.
LOCKFILE_MANAGERS: tuple[tuple[str, PackageManager], ...] = (
    ("bun.lock", PackageManager.BUN),
    ("bun.lockb", PackageManager.BUN),
    ("pnpm-lock.yaml", PackageManager.PNPM),
    ("yarn.lock", PackageManager.YARN),
    ("package-lock.json", PackageManager.NPM),
    ("npm-shrinkwrap.json", PackageManager.NPM),
)

#: Managers lintro will fall back to when the project says nothing, in
#: preference order. bun stays first because it is the faster installer; npm
#: next because it is the default Node toolchain. pnpm and yarn follow so a
#: machine that only has those still gets a command it can run, rather than a
#: hardcoded ``npm install`` that then fails with an OS error. This is the
#: *only* branch where lintro's own preference is allowed to decide.
FALLBACK_MANAGER_ORDER: tuple[PackageManager, ...] = (
    PackageManager.BUN,
    PackageManager.NPM,
    PackageManager.PNPM,
    PackageManager.YARN,
)

#: Every Node package manager lintro can drive, with all of its command
#: spellings in one place. ``brew`` and friends are deliberately absent: they
#: have no notion of a project-local dependency.
NODE_MANAGER_COMMANDS: dict[PackageManager, NodeManagerCommands] = {
    PackageManager.BUN: NodeManagerCommands(
        dev_add="bun add -D",
        global_add="bun add -g",
        install_all="bun install",
    ),
    PackageManager.NPM: NodeManagerCommands(
        dev_add="npm install -D",
        global_add="npm install -g",
        install_all="npm install",
    ),
    PackageManager.PNPM: NodeManagerCommands(
        dev_add="pnpm add -D",
        global_add="pnpm add -g",
        install_all="pnpm install",
    ),
    PackageManager.YARN: NodeManagerCommands(
        # Yarn Berry dropped the `-D` short flag; `--dev` works on both.
        dev_add="yarn add --dev",
        # Yarn Classic only: Berry removed `yarn global`, so the npm strategy
        # refuses the global path on a Berry project (NodeProject.yarn_berry).
        global_add="yarn global add",
        install_all="yarn install",
    ),
}

#: ``packageManager`` values under which Yarn 1 still runs any command.
#: Yarn 1.22 checks the nearest field against exactly this pattern before
#: every command (``yarn add`` and ``yarn install`` as much as ``yarn
#: global``) and otherwise exits with "This project's package.json defines
#: packageManager: yarn@^1.22.0. However the current global version of Yarn is
#: 1.22.22", so ``yarn@1.22.22`` and ``yarn@1.x`` pass while ``yarn@1``,
#: ``yarn@^1.22.0`` and ``yarn@>=1`` do not (#2045, #3539).
_YARN_CLASSIC_FIELD = re.compile(r"yarn@[01]\.")

#: Environment variables that make Yarn 1.22 skip that check when set to a
#: non-empty value (Corepack sets ``COREPACK_ROOT`` for the Yarn it launches).
YARN_COREPACK_CHECK_SKIP_VARS: tuple[str, ...] = (
    "COREPACK_ROOT",
    "SKIP_YARN_COREPACK_CHECK",
)

#: Derived so it can never disagree with the command table above.
NODE_MANAGERS: frozenset[PackageManager] = frozenset(NODE_MANAGER_COMMANDS)

#: ``package.json`` dependency tables searched for an existing declaration,
#: in the order a tool would normally be declared.
DEPENDENCY_TABLES: tuple[str, ...] = (
    "devDependencies",
    "dependencies",
    "optionalDependencies",
)


@dataclass(frozen=True)
class NodeProject:
    """A Node.js project discovered by walking up from a starting directory.

    Attributes:
        root: Directory containing the ``package.json``.
        declared_manager: Manager named by the ``packageManager`` field, or
            None when the field is absent or unparseable.
        lockfile_manager: Manager implied by a lockfile in ``root``, or None.
        dependencies: Merged declared dependency specs, package name to spec
            (e.g. ``{"prettier": "^3.4.0"}``).
        yarn_berry: Whether the project uses Yarn 2 or later: the nearest
            ``packageManager`` field names ``yarn@2`` or above (a version,
            a range whose lowest major is 2 or more, or the ``berry``,
            ``stable`` or ``canary`` tag), or, with no yarn version
            declared, a ``.yarnrc.yml`` sits in the project root or an
            ancestor inside the search boundary.
        package_manager_field: Raw nearest ``packageManager`` value that
            named a known manager, or None.
    """

    root: Path
    declared_manager: PackageManager | None
    lockfile_manager: PackageManager | None
    dependencies: dict[str, str]
    yarn_berry: bool = False
    package_manager_field: str | None = None

    @property
    def yarn_classic_refuses_to_run(self) -> bool:
        """Report whether Yarn 1 would refuse to run any command here.

        This is the single answer for every command lintro could plan with
        Yarn 1 in a project: ``yarn global add``, ``yarn add --dev`` and
        ``yarn install`` alike. The upward lookup runs only when this is
        asked, so a project that does not use Yarn never walks its ancestors
        (see :func:`yarn_refusing_field`).

        Returns:
            True when Yarn 1 would check a ``packageManager`` field that does
            not name a 0.x or 1.x version the way it requires
            (``yarn@1.22.22``, ``yarn@1.x``), and the environment does not
            turn that check off.
        """
        return yarn_refusing_field(self.root) is not None

    def declared_spec(self, package: str) -> str | None:
        """Return the version spec this project declares for *package*.

        Args:
            package: npm package name.

        Returns:
            The declared spec (e.g. ``"^3.4.0"``), or None when the project does
            not declare the package.
        """
        return self.dependencies.get(package)


def _yarn_corepack_check_skipped() -> bool:
    """Report whether the environment turns off Yarn 1's ``packageManager`` check.

    Returns:
        True when ``COREPACK_ROOT`` or ``SKIP_YARN_COREPACK_CHECK`` is set to
        a non-empty value; Yarn tests them for truthiness, so an empty one
        does not skip the check.
    """
    return any(os.environ.get(name) for name in YARN_COREPACK_CHECK_SKIP_VARS)


def _yarn_search_dirs(directory: Path) -> tuple[Path, ...]:
    """Return the directories Yarn 1 reads ``package.json`` from, nearest first.

    Args:
        directory: Directory the yarn command runs in.

    Returns:
        *directory* followed by every ancestor up to the filesystem root.
    """
    return (directory, *directory.parents)


def _yarn_check_field(directory: Path) -> str | None:
    """Find the ``packageManager`` value Yarn 1 checks from *directory*.

    Mirrors Yarn 1.22's own lookup: the nearest ``package.json`` whose
    ``packageManager`` is a string, walking up to the filesystem root. A
    manifest Yarn cannot stat, read or parse is skipped, exactly as Yarn
    skips it (its read sits in a ``try``); the same user runs both, so
    lintro sees what Yarn would see. It does not stop at ``.git`` or
    ``$HOME``, unlike :func:`search_chain`, because Yarn does not.

    Args:
        directory: Directory the yarn command runs in.

    Returns:
        The field value, or None when no readable manifest on the way up
        has one.
    """
    for candidate in _yarn_search_dirs(directory):
        manifest_path = candidate / "package.json"
        try:
            if not manifest_path.is_file():
                continue
            field = _read_manifest(manifest_path).get("packageManager")
        except OSError as exc:
            logger.debug(f"Skipping {manifest_path} for the yarn check: {exc}")
            continue
        if isinstance(field, str):
            return field
    return None


def yarn_refusing_field(directory: Path) -> str | None:
    """Return the ``packageManager`` field that makes Yarn 1 refuse to run.

    Every command Yarn 1.22 runs in *directory* is refused when the nearest
    ``packageManager`` field it finds does not start ``yarn@0.`` or
    ``yarn@1.``, unless ``COREPACK_ROOT`` or ``SKIP_YARN_COREPACK_CHECK`` is
    set to a non-empty value. The lookup reaches the filesystem root, past the
    ``.git`` / ``$HOME`` boundary that bounds every other lookup, and is only
    ever used to stop lintro from planning a command Yarn would refuse: the
    field it finds never selects a manager, a project or a dependency (#3539).

    Args:
        directory: Directory the yarn command runs in.

    Returns:
        The refused field, or None when Yarn accepts the directory, there is
        no field, or the environment skips the check.
    """
    if _yarn_corepack_check_skipped():
        return None
    field = _yarn_check_field(directory)
    if field is None or _YARN_CLASSIC_FIELD.match(field) is not None:
        return None
    return field


def _parse_package_manager_field(value: object) -> PackageManager | None:
    """Parse a ``packageManager`` field value into a known manager.

    The field is a Corepack spec such as ``pnpm@9.1.0+sha512...``; only the name
    before the first ``@`` identifies the manager.

    Args:
        value: Raw JSON value of the ``packageManager`` key.

    Returns:
        The named manager, or None when absent or unrecognised.
    """
    if not isinstance(value, str) or not value:
        return None
    name = value.split("@", 1)[0].strip().lower()
    try:
        manager = PackageManager(name)
    except ValueError:
        logger.debug(f"Unrecognised packageManager field: {value!r}")
        return None
    return manager if manager in NODE_MANAGERS else None


def _read_dependencies(manifest: dict[str, object]) -> dict[str, str]:
    """Collect declared dependency specs from a parsed ``package.json``.

    Args:
        manifest: Parsed ``package.json`` object.

    Returns:
        Mapping of package name to declared spec. Earlier tables in
        :data:`DEPENDENCY_TABLES` win, so a devDependency is not masked by a
        duplicate entry in another table.
    """
    collected: dict[str, str] = {}
    for table in DEPENDENCY_TABLES:
        entries = manifest.get(table)
        if not isinstance(entries, dict):
            continue
        for name, spec in entries.items():
            if isinstance(name, str) and isinstance(spec, str):
                collected.setdefault(name, spec)
    return collected


def search_chain(origin: Path) -> tuple[Path, ...]:
    """Return the directories to search, stopped at a project boundary.

    An unbounded walk to the filesystem root is dangerous here in a way it is
    not for read-only lookups: a stray ``package.json`` in ``$HOME`` would make
    lintro believe it is inside a Node project, switch from a global install to
    ``npm install -D``, and write a dev dependency into an unrelated manifest.
    A ``~/package-lock.json`` could likewise decide the manager for a project
    that has none, and a planted ``node_modules/.bin`` above a project could
    run in place of its own tools.

    The boundary, in order:

    1. The first directory containing a ``.git`` entry, inclusive: a repository
       root is a legitimate project root.
    2. ``$HOME``, exclusive, unless the walk starts there.
    3. When the walk meets neither (a downloaded project in ``/tmp``, a ``/code``
       container mount), the nearest ``package.json``, inclusive, exactly as
       before #2040. An ancestor's ``workspaces`` declaration is deliberately
       not trusted here: nothing vouches for a manifest above an unrooted
       project, and ``"workspaces": ["**"]`` would claim any directory. With no
       manifest at all the whole chain is returned, also as before.

    Intermediate ``package.json`` files do not stop the walk under rules 1 and
    2, because npm, yarn and pnpm workspaces hoist a member's bins to the
    workspace root. A hoisted workspace in practice lives in a repository or
    under ``$HOME``; one with neither (an unpacked tarball outside ``$HOME``)
    resolves only from its nearest manifest.

    This is the single project boundary for Node.js tooling: runtime bin
    resolution,
    :func:`~lintro.tools.core.command_builders.find_local_node_binary`,
    searches exactly this chain, so a hoisted workspace bin that install
    planning can see is also the one that runs (#2040).

    Args:
        origin: Directory to search from.

    Returns:
        The origin followed by its ancestors, up to and including the boundary.
    """
    try:
        home = Path.home().resolve()
    except (OSError, RuntimeError):  # pragma: no cover - no home on this host
        home = None
    chain: list[Path] = []
    for directory in (origin, *origin.parents):
        # ``$HOME`` itself is excluded once the walk has left it: a stray
        # ``~/package.json`` is exactly the unrelated manifest this boundary
        # exists to avoid, and it is never the project root of something
        # nested below it. Starting *in* ``$HOME`` is a different matter — that
        # is a deliberate cwd, so the manifest there is the one meant.
        if directory == home and chain:
            return tuple(chain)
        chain.append(directory)
        # ``.git`` is a directory in a normal clone and a file in a worktree or
        # submodule, so existence is the right test.
        if (directory / ".git").exists() or directory == home:
            return tuple(chain)
    return _bound_to_project(tuple(chain))


def _bound_to_project(chain: tuple[Path, ...]) -> tuple[Path, ...]:
    """Cut a walk that met no ``.git`` or ``$HOME`` at the nearest manifest.

    Args:
        chain: The origin followed by every ancestor up to the filesystem root.

    Returns:
        *chain* up to and including the nearest directory with a
        ``package.json``, or unchanged when there is none.
    """
    for index, directory in enumerate(chain):
        if (directory / "package.json").is_file():
            return chain[: index + 1]
    return chain


def detect_node_project(start: Path | None = None) -> NodeProject | None:
    """Find the nearest enclosing Node.js project.

    Walks up from *start* so running lintro in a subdirectory still finds the
    project manifest, matching how the runtime resolves ``node_modules/.bin``
    (#1811) — install planning and execution must agree on which project they
    are talking about.

    Args:
        start: Directory to search from. Defaults to the process working
            directory.

    Returns:
        The discovered project, or None when no ``package.json`` is found.
    """
    origin = (start or Path.cwd()).resolve()
    chain = search_chain(origin)
    for index, directory in enumerate(chain):
        manifest_path = directory / "package.json"
        if not manifest_path.is_file():
            continue
        manifest = _read_manifest(manifest_path)
        # A workspace package usually has no lockfile and no packageManager
        # field of its own — both live at the repository root. Keep walking for
        # that evidence so a nested manifest does not silently downgrade the
        # decision to "whichever manager is installed".
        evidence = chain[index:]
        declared_manager, lockfile_manager, declared_field = _ancestor_manager_evidence(
            evidence,
            manifest,
        )
        return NodeProject(
            root=directory,
            declared_manager=declared_manager,
            lockfile_manager=lockfile_manager,
            dependencies=_read_dependencies(manifest),
            yarn_berry=_is_yarn_berry(declared_field, evidence),
            package_manager_field=declared_field,
        )
    return None


#: Yarn release channels that resolve to Yarn 2 or later.
_BERRY_TAGS: frozenset[str] = frozenset({"berry", "stable", "canary"})


def _is_yarn_berry(declared_field: str | None, directories: tuple[Path, ...]) -> bool:
    """Decide whether a project uses Yarn 2 or later.

    A ``packageManager`` field naming a yarn version is authoritative in both
    directions, so ``yarn@1.22.22`` stays Classic even beside a stray
    ``.yarnrc.yml``. Otherwise a ``.yarnrc.yml``, the configuration file only
    Berry reads (Classic reads ``.yarnrc``), marks the project as Berry.

    Args:
        declared_field: Raw ``packageManager`` value that chose the declared
            manager, or None.
        directories: Project root followed by its ancestors inside the search
            boundary, nearest first.

    Returns:
        True when the project uses Yarn Berry.
    """
    if declared_field is not None:
        name, _, version = declared_field.partition("@")
        if name.strip().lower() == PackageManager.YARN:
            berry = _yarn_version_is_berry(version.strip())
            if berry is not None:
                return berry
    return any((directory / ".yarnrc.yml").is_file() for directory in directories)


def _yarn_version_is_berry(version: str) -> bool | None:
    """Read the yarn generation a ``packageManager`` version names.

    Corepack accepts only an exact version here, but the field is still
    written by hand. Yarn 1 refuses to run ``yarn global`` under any
    ``packageManager`` that does not name its own version ("This project's
    package.json defines packageManager: yarn@berry. However the current
    global version of Yarn is 1.22.22"), so the tags ``berry``, ``stable``
    and ``canary`` and ranges whose lowest major is 2 or more all mean
    ``yarn global add`` cannot work and count as Berry.

    Args:
        version: Text after ``yarn@``, possibly with a ``+sha...`` hash.

    Returns:
        True for Berry, False for Classic, None when the text says neither.
    """
    lowered = version.lower()
    if lowered in _BERRY_TAGS:
        return True
    major = range_lowest_major(lowered)
    return None if major is None else major >= 2


def _read_manifest(manifest_path: Path) -> dict[str, object]:
    """Parse a ``package.json``, tolerating unreadable or malformed files.

    A manifest that cannot be parsed still marks a project root; it just
    contributes no metadata.

    Args:
        manifest_path: Path to the ``package.json``.

    Returns:
        Parsed manifest object, or an empty dict.
    """
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.debug(f"Could not read {manifest_path}: {exc}")
        return {}
    return manifest if isinstance(manifest, dict) else {}


def _ancestor_manager_evidence(
    directories: tuple[Path, ...],
    manifest: dict[str, object],
) -> tuple[PackageManager | None, PackageManager | None, str | None]:
    """Collect manager evidence from a project and its ancestors.

    The nearest evidence of each kind wins, so a workspace package that *does*
    declare its own ``packageManager`` still overrides the repository root.
    *directories* comes from :func:`search_chain`, so evidence is never read
    above the ``.git`` / ``$HOME`` boundary (#2040, #2045).

    Args:
        directories: Project root followed by its ancestors, nearest first.
        manifest: Parsed manifest of the project root.

    Returns:
        Tuple of the declared manager, the lockfile manager and the raw
        ``packageManager`` value that named the declared manager; any of them
        may be None.
    """
    raw = manifest.get("packageManager")
    declared = _parse_package_manager_field(raw)
    lockfile = _lockfile_manager(directories[0])
    for directory in directories[1:]:
        if declared is not None and lockfile is not None:
            break
        if declared is None and (directory / "package.json").is_file():
            raw = _read_manifest(directory / "package.json").get("packageManager")
            declared = _parse_package_manager_field(raw)
        if lockfile is None:
            lockfile = _lockfile_manager(directory)
    declared_field = raw if declared is not None and isinstance(raw, str) else None
    return declared, lockfile, declared_field


def _lockfile_manager(root: Path) -> PackageManager | None:
    """Identify the manager from lockfiles present in *root*.

    Args:
        root: Project root directory.

    Returns:
        The manager whose lockfile is present, or None.
    """
    for filename, manager in LOCKFILE_MANAGERS:
        if (root / filename).exists():
            return manager
    return None


def select_node_manager(
    *,
    available: frozenset[PackageManager],
    project: NodeProject | None,
    explicit: PackageManager | None = None,
) -> tuple[PackageManager, NodeManagerSource]:
    """Choose the Node.js package manager to install with.

    Priority is explicit user choice, then the project's ``packageManager``
    metadata, then lockfile evidence, then whatever is installed. Availability
    does **not** veto the first three: telling a user with only bun installed to
    run ``npm install -D`` in their npm-locked project is more useful than
    quietly writing a ``bun.lock`` into it.

    Args:
        available: Managers found on ``PATH``.
        project: Discovered Node project, or None outside one.
        explicit: Manager the user named on the command line.

    Returns:
        Tuple of the chosen manager and why it was chosen.
    """
    if explicit is not None:
        return explicit, NodeManagerSource.EXPLICIT
    if project is not None:
        if project.declared_manager is not None:
            return project.declared_manager, NodeManagerSource.PACKAGE_MANAGER_FIELD
        if project.lockfile_manager is not None:
            return project.lockfile_manager, NodeManagerSource.LOCKFILE
    for manager in FALLBACK_MANAGER_ORDER:
        if manager in available:
            return manager, NodeManagerSource.AVAILABLE_FALLBACK
    return PackageManager.NPM, NodeManagerSource.AVAILABLE_FALLBACK


def add_dependency_command(
    *,
    manager: PackageManager,
    spec: str,
    global_install: bool,
) -> str:
    """Build the add-a-dependency command for a manager.

    Args:
        manager: Package manager to use.
        spec: ``package@version`` spec to install.
        global_install: Install globally rather than as a project dev
            dependency.

    Returns:
        Shell command string.
    """
    commands = NODE_MANAGER_COMMANDS[manager]
    prefix = commands.global_add if global_install else commands.dev_add
    return f"{prefix} {spec}"
