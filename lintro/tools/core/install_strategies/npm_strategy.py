"""npm/bun install strategy.

Follows the Node package-manager policy in
:mod:`lintro.tools.core.install_strategies.node_project` (#2005): the manager
comes from explicit user choice, then the project's ``packageManager`` field,
then lockfile evidence, then whatever is installed — and inside a Node project
the tool is added as a **dev dependency**, not to a machine-wide prefix.

This deliberately mirrors runtime resolution (#1811), where a project-local
``node_modules/.bin`` install wins: what ``lintro install`` writes is what
``lintro check`` will run.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from lintro.enums.declared_spec_kind import DeclaredSpecKind
from lintro.enums.install_context import InstallContext, PackageManager
from lintro.tools.core.install_hints import is_manual_hint
from lintro.tools.core.install_strategies.base import InstallStrategy
from lintro.tools.core.install_strategies.declared_range import (
    range_admits_at_least,
    range_admits_version,
)
from lintro.tools.core.install_strategies.declared_spec import (
    classify_declared_spec,
    declared_spec_admits,
    describe_opaque_spec,
    exact_version,
)
from lintro.tools.core.install_strategies.environment import InstallEnvironment
from lintro.tools.core.install_strategies.node_project import (
    NODE_MANAGER_COMMANDS,
    NODE_MANAGERS,
    add_dependency_command,
    yarn_refusing_field,
)
from lintro.tools.core.install_strategies.npm_companions import (
    companion_spec,
    installed_companion_version,
    undeclared_companions,
)
from lintro.tools.core.install_strategies.package_names import (
    BREW_FORMULA_NAMES,
    ecosystem_package_name,
)
from lintro.tools.core.install_strategies.registry import register_strategy

if TYPE_CHECKING:
    from lintro.tools.core.manifest_models import CompanionPackage, ManifestTool


@dataclass(frozen=True)
class CompanionRepair:
    """The command that brings an installed tool's companions into place.

    Attributes:
        command: Shell command, or a manual-action message.
        upgrading: Whether a companion is present at another version, so
            the action is an upgrade rather than a first install.
        notes: Why the command runs when that is not plain from it, such as
            a declared companion installed at a version its declaration
            does not allow (#3644).
    """

    command: str
    upgrading: bool
    notes: tuple[str, ...] = ()


class NpmStrategy(InstallStrategy):
    """Install strategy for npm/bun-managed JavaScript packages."""

    def install_type(self) -> str:
        """Return ``'npm'``."""
        return "npm"

    def is_available(self, env: InstallEnvironment) -> bool:
        """Available if any supported Node package manager, or brew, exists."""
        return _has_node_manager(env) or env.has(PackageManager.BREW)

    def check_prerequisites(
        self,
        env: InstallEnvironment,
        tool_name: str,
    ) -> str | None:
        """Return skip reason if no JS package manager is available.

        Args:
            env: The current install environment.
            tool_name: Canonical tool name.

        Returns:
            Skip reason or None.
        """
        if _has_node_manager(env):
            return None
        if env.has(PackageManager.BREW) and tool_name in BREW_FORMULA_NAMES:
            return None
        return "bun/npm not available (install Node.js first)"

    def tool_hint(
        self,
        env: InstallEnvironment,
        tool: ManifestTool,
        *,
        upgrade: bool,
    ) -> str:
        """Generate the install or upgrade command, honouring ``min_version``.

        A declared range is only worth a project install when it can resolve
        to a version lintro accepts, which is the manifest minimum, not the
        recommendation (#2045).

        Args:
            env: The current install environment.
            tool: Manifest entry of the tool.
            upgrade: Whether to plan an upgrade rather than an install.

        Returns:
            Shell command string, or a manual-action message.
        """
        hint = self.upgrade_hint if upgrade else self.install_hint
        return hint(
            env,
            tool.name,
            tool.version,
            tool.install_package,
            tool.install_component,
            min_version=tool.min_version,
            companions=tool.companions,
        )

    def install_hint(
        self,
        env: InstallEnvironment,
        tool_name: str,
        tool_version: str,
        install_package: str | None,
        _install_component: str | None,
        *,
        min_version: str | None = None,
        companions: tuple[CompanionPackage, ...] = (),
    ) -> str:
        """Generate npm install hint.

        The pin guard runs here too, not only on the upgrade path. A package
        that the project *declares* but has not installed (a fresh clone, a
        pruned ``node_modules``) reaches planning as **missing**, so without
        this guard lintro would emit ``npm install -D <pkg>@<recommended>`` and
        rewrite the project's pin — the precise failure #2005 exists to prevent,
        arrived at through the install path rather than the upgrade path.

        A restore installs only what the project declares, so when the
        project declares the tool but not a companion, the companion is added
        at lintro's pin instead, as the upgrade path does (#3621).

        Args:
            env: The current install environment.
            tool_name: Canonical tool name.
            tool_version: Expected version.
            install_package: Package name override.
            _install_component: Unused for npm.
            min_version: Lowest version lintro accepts; a declared range
                must be able to reach it. Defaults to *tool_version*.
            companions: Packages added in the same command, at their pins.

        Returns:
            Shell command string, the manager's install-all command when a
            matching declaration should be restored from the lockfile (a
            dev-dependency add of the undeclared companions when there are
            any), or a manual-action message when the project declares a
            different version.
        """
        pkg = ecosystem_package_name(tool_name, install_package)
        brew_hint = _brew_hint(env, tool_name, verb="install")
        if brew_hint is not None:
            return brew_hint
        conflict = _pin_conflict(
            env,
            pkg,
            tool_version,
            minimum=min_version or tool_version,
            upgrading=False,
            companion_specs=_owned_specs(env, companions),
        )
        if conflict is not None:
            return _restore_with_companions(
                env,
                conflict,
                companions,
                package=pkg,
                upgrading=False,
            )
        return _node_add_command(
            env,
            pkg,
            [f"{pkg}@{tool_version}", *_owned_specs(env, companions)],
            upgrading=False,
        )

    def upgrade_hint(
        self,
        env: InstallEnvironment,
        tool_name: str,
        tool_version: str,
        install_package: str | None,
        _install_component: str | None,
        *,
        min_version: str | None = None,
        companions: tuple[CompanionPackage, ...] = (),
    ) -> str:
        """Generate npm upgrade hint (npm replaces on install).

        A project-local pin is never silently replaced. When the enclosing
        project declares the package at a spec that does not already admit
        lintro's recommendation, this reports the difference and asks for an
        explicit decision rather than emitting a command that would rewrite the
        project's ``package.json`` behind the user's back. ``ToolInstaller``
        routes such "Upgrade ..." strings to the manual list.

        Args:
            env: The current install environment.
            tool_name: Canonical tool name.
            tool_version: Expected version.
            install_package: Package name override.
            _install_component: Unused for npm.
            min_version: Lowest version lintro accepts; a declared range
                must be able to reach it. Defaults to *tool_version*.
            companions: Packages added in the same command, at their pins.

        Returns:
            Shell command string, or a manual-action message when the project
            pins a different version.
        """
        pkg = ecosystem_package_name(tool_name, install_package)
        brew_hint = _brew_hint(env, tool_name, verb="upgrade")
        if brew_hint is not None:
            return brew_hint
        conflict = _pin_conflict(
            env,
            pkg,
            tool_version,
            minimum=min_version or tool_version,
            upgrading=True,
            companion_specs=_owned_specs(env, companions),
        )
        if conflict is not None:
            return conflict
        project = env.node_project
        if (
            companions
            and project is not None
            and not env.installs_globally()
            and project.declared_spec(pkg) is not None
        ):
            # The project declares the tool at lintro's version. A versioned
            # add would rewrite that declaration (``^1.2.3`` becomes
            # ``1.2.3``), so the declared packages are restored from the
            # project's own declaration and only the undeclared companions
            # are added at their pins (#3621).
            manager, _source = env.node_manager()
            return _restore_with_companions(
                env,
                NODE_MANAGER_COMMANDS[manager].install_all,
                companions,
                package=pkg,
                upgrading=True,
            )
        return _node_add_command(
            env,
            pkg,
            [f"{pkg}@{tool_version}", *_owned_specs(env, companions)],
            upgrading=True,
        )

    def pinned_hint(
        self,
        env: InstallEnvironment,
        tool: ManifestTool,
    ) -> str:
        """Generate a Node command that installs exactly ``pkg@<pin>``.

        Node package managers replace the installed version with the one a
        versioned add names, older or newer. Homebrew cannot pin a version,
        so it is never used here; without a Node package manager the answer
        is a manual step. A project declaration that lintro may not rewrite
        is reported as for an upgrade (#2005). The installer handles a
        project that declares the tool before asking for this (#3567).

        Args:
            env: The current install environment.
            tool: Manifest entry of the tool.

        Returns:
            Shell command string, or a manual-action message.
        """
        pkg = ecosystem_package_name(tool.name, tool.install_package)
        if not _has_node_manager(env):
            return (
                f"Install {pkg}@{tool.version} by hand: Homebrew installs "
                f"whatever version its formula ships and no Node package "
                f"manager is on PATH; install Node.js, then run "
                f"`npm install -g {pkg}@{tool.version}`"
            )
        companions = _owned_specs(env, tool.companions)
        conflict = _pin_conflict(
            env,
            pkg,
            tool.version,
            minimum=tool.min_version or tool.version,
            upgrading=True,
            companion_specs=companions,
        )
        if conflict is not None:
            return conflict
        return _node_add_command(
            env,
            pkg,
            [f"{pkg}@{tool.version}", *companions],
            upgrading=True,
        )

    def companion_hint(
        self,
        env: InstallEnvironment,
        tool: ManifestTool,
        *,
        root: Path | None,
    ) -> CompanionRepair | None:
        """Plan the command that brings an installed tool's companions to pin.

        The tool itself is at the version this target should hold. Each
        companion lintro owns in this target (see
        :func:`~lintro.tools.core.install_strategies.npm_companions.undeclared_companions`)
        must be installed at its pin. A companion the project declares must
        be installed at a version its declaration allows; when it is missing
        or outside the declaration, the project's dependencies are restored,
        which never rewrites the declaration (#3621, #3644). A declaration
        whose allowed versions lintro cannot read (``workspace:``, a git URL,
        a dist-tag) is checked for presence only.
        Companion state is read only from *root*, the requested target's
        ``node_modules``. When that is not known every companion lintro owns
        is planned at its pin, which is safe because the add is idempotent.

        Args:
            env: The current install environment.
            tool: Manifest entry of the installed tool.
            root: The requested target's ``node_modules`` directory, or None
                when it could not be determined.

        Returns:
            None when every companion is in place. Otherwise the planned
            repair: the command adds the companions lintro owns, or restores
            the project's dependencies when only a declared companion needs
            it; it may be a manual-action message.
        """
        if not tool.companions:
            return None
        owned = {c.package for c in undeclared_companions(env, tool.companions)}
        to_add: list[str] = []
        restore = False
        upgrading = False
        drifted: list[str] = []
        for companion in tool.companions:
            found = (
                installed_companion_version(companion.package, root)
                if root is not None
                else None
            )
            if companion.package not in owned:
                declared = _declared_spec(env, companion.package)
                if found is None:
                    restore = True
                elif declared is not None and (
                    declared_spec_admits(declared, found) is False
                ):
                    restore = upgrading = True
                    drifted.append(
                        f"{companion.package} {found} is installed but "
                        f"package.json declares {declared}",
                    )
                continue
            if found == companion.version:
                continue
            upgrading = upgrading or found is not None
            to_add.append(companion_spec(companion))
        pkg = ecosystem_package_name(tool.name, tool.install_package)
        if to_add:
            command = _node_add_command(env, pkg, to_add, upgrading=upgrading)
        elif restore:
            manager, _source = env.node_manager()
            refusal = _yarn_refusal(env, package=pkg, what=pkg, upgrading=upgrading)
            command = refusal or NODE_MANAGER_COMMANDS[manager].install_all
        else:
            return None
        if is_manual_hint(command):
            notes = tuple(drifted)
        else:
            notes = tuple(
                f"{why}; `{command}` restores the declared version" for why in drifted
            )
        return CompanionRepair(command=command, upgrading=upgrading, notes=notes)


@dataclass(frozen=True)
class ProjectPin:
    """A project's exact-compatible pin of an npm tool, which lintro keeps.

    Attributes:
        package: npm package name of the tool.
        declared: The spec the project's ``package.json`` declares.
        note: What the plan prints when the pin differs from lintro's
            version, or None when it names lintro's version. The note is
            only about that difference; the installed version is checked
            against the declaration either way (#3644).
    """

    package: str
    declared: str
    note: str | None

    def admits(self, version: str) -> bool:
        """Report whether an installed version is one the declaration allows.

        Args:
            version: The installed version.

        Returns:
            True only when the declaration is known to allow *version*; an
            answer lintro cannot read counts as outside the declaration.
        """
        return declared_spec_admits(self.declared, version) is True


def refused_declaration(env: InstallEnvironment, tool: ManifestTool) -> str | None:
    """Return the refusal for a project declaration lintro will not restore.

    :func:`_pin_conflict` stops a first install when the project declares
    the tool at an exact-compatible version below lintro's minimum, or at a
    range that cannot be shown to reach it. The same declaration has to
    stop an installed tool too, before its installed version is compared
    with lintro's recommendation; otherwise an executable that happens to be
    newer counts as installed and its companions are added to a project
    whose declaration lintro refuses (#3644). The hint is the install-path
    wording, so the outcome does not depend on whether the tool is
    installed or on ``--upgrade``. An opaque declaration (``workspace:``, a
    git URL) is the project's own way to manage the tool and is not refused.

    Args:
        env: The current install environment.
        tool: Manifest entry of the tool.

    Returns:
        The manual-action message, or None when the project does not
        declare the tool, the install is global, or the declaration is one
        lintro restores or leaves to the project.
    """
    if tool.install_type != "npm":
        return None
    pkg = ecosystem_package_name(tool.name, tool.install_package)
    declared = _declared_spec(env, pkg)
    if declared is None or classify_declared_spec(declared) is DeclaredSpecKind.OPAQUE:
        return None
    hint = _pin_conflict(
        env,
        pkg,
        tool.version,
        minimum=tool.min_version or tool.version,
        upgrading=False,
        companion_specs=_owned_specs(env, tool.companions),
    )
    manager, _source = env.node_manager()
    if hint is None or hint == NODE_MANAGER_COMMANDS[manager].install_all:
        return None
    return hint


def project_pin(env: InstallEnvironment, tool: ManifestTool) -> ProjectPin | None:
    """Return the project's pin of the tool, which the installed tool must match.

    The project declares the tool at an exact-compatible spec at or above
    lintro's minimum, so the project's pin wins (#3644): an installed version
    the declaration does not allow is restored, whether it is newer or older
    and whether or not the pin names lintro's own version. When the pin
    names another version than lintro's, the plan also states the
    difference as a note.

    Args:
        env: The current install environment.
        tool: Manifest entry of the tool.

    Returns:
        The pin, or None when the rule does not apply (no Node project, a
        global install, no declaration, a range or opaque spec, or a pin
        below the minimum).
    """
    if tool.install_type != "npm":
        return None
    pkg = ecosystem_package_name(tool.name, tool.install_package)
    declared = _supported_pin(env, pkg, minimum=tool.min_version or tool.version)
    if declared is None:
        return None
    if exact_version(declared) == tool.version:
        return ProjectPin(package=pkg, declared=declared, note=None)
    manager, _source = env.node_manager()
    specs = " ".join([f"{pkg}@{tool.version}", *_owned_specs(env, tool.companions)])
    kept = (
        f"this project declares {pkg} {declared} in package.json and lintro "
        f"recommends {tool.version}; the project's pin is kept."
    )
    if _yarn_refusal(env, package=pkg, what=specs, upgrading=True) is not None:
        # No yarn command is suggested where Yarn 1 would refuse to run it.
        note = (
            f"{kept} To adopt lintro's version, first set the `packageManager` "
            f"field to an exact Yarn 1 version such as `yarn@1.22.22`."
        )
        return ProjectPin(package=pkg, declared=declared, note=note)
    adopt = add_dependency_command(manager=manager, spec=specs, global_install=False)
    note = f"{kept} Run `{adopt}` to adopt lintro's version."
    return ProjectPin(package=pkg, declared=declared, note=note)


def known_bad_declared_hint(
    env: InstallEnvironment,
    tool: ManifestTool,
    pin: ProjectPin,
    installed: str,
) -> str:
    """Explain a project declaration that allows an installed refused release.

    Restoring the project's dependencies would reinstall the refused
    release, and a versioned add can rewrite the declaration, which lintro
    never does on its own (#2005). The user gets the exact command that
    installs lintro's pin instead (#3567).

    Args:
        env: The current install environment.
        tool: Manifest entry of the tool.
        pin: The project's pin, which allows *installed*.
        installed: The installed known-bad version.

    Returns:
        A manual-action message.
    """
    manager, _source = env.node_manager()
    specs = " ".join(
        [f"{pin.package}@{tool.version}", *_owned_specs(env, tool.companions)],
    )
    refusal = _yarn_refusal(
        env,
        package=pin.package,
        what=specs,
        upgrading=False,
        detail=(
            f"package.json declares {pin.declared}, which allows the refused "
            f"{installed}, and lintro does not rewrite a project's declaration: "
            f"once yarn can run, install {tool.version} or change the "
            f"declaration so it excludes {installed}."
        ),
    )
    if refusal is not None:
        return refusal
    adopt = add_dependency_command(manager=manager, spec=specs, global_install=False)
    return (
        f"Install {pin.package}@{tool.version} in the project by hand: "
        f"package.json declares {pin.declared}, which allows the refused "
        f"{installed}, and lintro does not rewrite a project's declaration. "
        f"Run `{adopt}` to install {tool.version}, or change the declaration "
        f"so it excludes {installed}."
    )


def _declared_spec(env: InstallEnvironment, package: str) -> str | None:
    """Return the spec the enclosing project declares for *package*.

    Args:
        env: The current install environment.
        package: npm package name.

    Returns:
        The declared spec, or None for a global install or no declaration.
    """
    project = env.node_project
    if project is None or env.installs_globally():
        return None
    return project.declared_spec(package)


def _project_pin(
    env: InstallEnvironment,
    package: str,
    version: str,
    *,
    minimum: str,
) -> str | None:
    """Return a declared exact pin that lintro keeps although it differs.

    A project install whose ``package.json`` names *package* at an
    exact-compatible spec (``2.0.0``, ``^2.0.0``) for another version than
    *version* keeps that pin when the version is at or above *minimum*
    (#3644). A pin below the minimum is still a conflict: restoring it would
    only end with a version lintro refuses to run, as with a range that
    cannot reach the minimum (#2045).

    Args:
        env: The current install environment.
        package: npm package name.
        version: Version lintro recommends.
        minimum: Lowest version lintro accepts.

    Returns:
        The declared spec, or None when the rule does not apply.
    """
    declared = _supported_pin(env, package, minimum=minimum)
    if declared is None or exact_version(declared) == version:
        return None
    return declared


def _supported_pin(
    env: InstallEnvironment,
    package: str,
    *,
    minimum: str,
) -> str | None:
    """Return a declared exact-compatible pin at or above *minimum*.

    Args:
        env: The current install environment.
        package: npm package name.
        minimum: Lowest version lintro accepts.

    Returns:
        The declared spec, or None for no project install, no declaration,
        a range or opaque spec, or a pin below *minimum*.
    """
    declared = _declared_spec(env, package)
    if declared is None:
        return None
    pinned = exact_version(declared)
    if pinned is None:
        return None
    if range_admits_version(f">={minimum}", pinned) is not True:
        return None
    return declared


def _owned_specs(
    env: InstallEnvironment,
    companions: tuple[CompanionPackage, ...],
) -> list[str]:
    """Return ``package@version`` specs for the companions lintro adds here.

    Args:
        env: The current install environment.
        companions: The tool's companion packages.

    Returns:
        Specs to append to the add command, in manifest order.
    """
    return [companion_spec(c) for c in undeclared_companions(env, companions)]


def _restore_with_companions(
    env: InstallEnvironment,
    hint: str,
    companions: tuple[CompanionPackage, ...],
    *,
    package: str,
    upgrading: bool,
) -> str:
    """Add undeclared companions to a planned restore of the project.

    A project that declares the tool gets the manager's install-all command,
    which never rewrites a pin. When the project does not declare a companion,
    that restore would leave it out, so the companion is added at lintro's pin
    as a dev dependency instead (``npm install -D <companion>@<pin>``), which
    installs the project's declared dependencies in the same run. Any other
    hint is returned unchanged. A restore that Yarn 1 would refuse to run
    becomes the manual hint (:func:`_yarn_refusal`), with or without
    companions.

    Args:
        env: The current install environment.
        hint: The hint :func:`_pin_conflict` returned.
        companions: The tool's companion packages.
        package: npm package name of the tool, for a manual hint.
        upgrading: Whether the caller is planning an upgrade. Only changes
            the wording of a manual hint.

    Returns:
        The hint, the dev-dependency add of the undeclared companions, or a
        manual-action message.
    """
    manager, _source = env.node_manager()
    if hint != NODE_MANAGER_COMMANDS[manager].install_all:
        return hint
    refusal = _yarn_refusal(env, package=package, what=package, upgrading=upgrading)
    if refusal is not None:
        return refusal
    specs = _owned_specs(env, companions)
    if not specs:
        return hint
    return add_dependency_command(
        manager=manager,
        spec=" ".join(specs),
        global_install=False,
    )


def _node_add_command(
    env: InstallEnvironment,
    package: str,
    specs: list[str],
    *,
    upgrading: bool,
) -> str:
    """Build the manager-appropriate add command for a package.

    Yarn Berry (2 and later) removed ``yarn global``, so a global add on a
    Berry project gets a manual hint instead of a command that fails with
    "The 'yarn global' commands have been removed in 2.x" (#2045). Yarn 1
    refuses every command, not only ``yarn global``, under a
    ``packageManager`` field that does not start with ``yarn@0.`` or
    ``yarn@1.`` (``yarn@^1.22.0``), global or project-local, so that hint
    (:func:`_yarn_refusal`) names no yarn command: it asks for an exact
    version in the field instead (#3539).
    ``yarn dlx`` runs a package once; it does not install one, so it is not
    offered as a substitute.

    Args:
        env: The current install environment.
        package: npm package name of the tool, for manual hints.
        specs: ``package@version`` specs to add in one command: the tool
            and its companions, or companions alone.
        upgrading: Whether the caller is planning an upgrade rather than a
            first install. Only changes the wording of a manual hint.

    Returns:
        Shell command string, or a manual-action message.
    """
    manager, _source = env.node_manager()
    spec = " ".join(specs)
    global_install = env.installs_globally()
    project = env.node_project
    if (
        global_install
        and manager is PackageManager.YARN
        and project is not None
        and project.yarn_berry
    ):
        verb = "Upgrade" if upgrading else "Install"
        # The suggested command is project-local, so a package the project
        # declares keeps its own pin (#3621).
        undeclared = [s for s in specs if project.declared_spec(_spec_name(s)) is None]
        local = (
            add_dependency_command(
                manager=manager,
                spec=" ".join(undeclared),
                global_install=False,
            )
            if undeclared
            else NODE_MANAGER_COMMANDS[manager].install_all
        )
        return (
            f"{verb} {package} manually: this project uses Yarn Berry (2 "
            f"or later), which has no global install, so lintro will not "
            f"run `yarn global add`. Run `{local}` to add it to the "
            f"project, or install it globally with another package manager."
        )
    refusal = _yarn_refusal(env, package=package, what=spec, upgrading=upgrading)
    if refusal is not None:
        return refusal
    return add_dependency_command(
        manager=manager,
        spec=spec,
        global_install=global_install,
    )


def _yarn_refusal(
    env: InstallEnvironment,
    *,
    package: str,
    what: str,
    upgrading: bool,
    detail: str | None = None,
) -> str | None:
    """Return the manual hint for a place Yarn 1 refuses to run in.

    Yarn 1.22 checks ``packageManager`` before every command, so under a
    field that does not name its own 0.x or 1.x version (``yarn@^1.22.0``)
    neither ``yarn add --dev`` nor ``yarn install`` nor ``yarn global add``
    can run. Every place that would plan or suggest a yarn command asks this
    first, local and global alike (#3539). The hint names no yarn command: it
    asks for an exact version in the field. A Berry project is never refused
    here; Berry runs under Corepack, and its missing global install is
    handled in :func:`_node_add_command`.

    Yarn looks for the field from the directory the command runs in: the
    project root, or the working directory when there is no project (a global
    install). What it finds there only decides this refusal; it never selects
    a manager or a dependency.

    Args:
        env: The current install environment.
        package: npm package name of the tool, for the message.
        what: What the user would install by hand, for the message.
        upgrading: Whether the caller is planning an upgrade rather than a
            first install. Only changes the wording.
        detail: Sentence appended to the message for context the caller
            would otherwise lose.

    Returns:
        The manual-action message, or None when yarn is not the manager,
        Yarn 1 accepts the field, or the environment skips the check.
    """
    manager, _source = env.node_manager()
    project = env.node_project
    if manager is not PackageManager.YARN or (
        project is not None and project.yarn_berry
    ):
        return None
    try:
        start = project.root if project is not None else Path.cwd()
    except OSError:  # pragma: no cover - the working directory was removed
        return None
    field = yarn_refusing_field(start)
    if field is None:
        return None
    verb = "Upgrade" if upgrading else "Install"
    message = (
        f"{verb} {package} manually: the `packageManager` field (`{field}`), "
        f"which Yarn 1 reads from here, does not name an exact Yarn 1 "
        f"version, so Yarn 1 refuses to run any command here. Set the field "
        f"to an exact version such as `yarn@1.22.22`, or install {what} "
        f"through your own setup."
    )
    return message if detail is None else f"{message} {detail}"


def _spec_name(spec: str) -> str:
    """Return the package name of a ``package@version`` spec.

    Args:
        spec: Spec such as ``@scope/name@1.2.3`` or ``name@1.2.3``.

    Returns:
        The package name.
    """
    return spec.rpartition("@")[0] or spec


def _pin_conflict(
    env: InstallEnvironment,
    package: str,
    version: str,
    *,
    minimum: str,
    upgrading: bool,
    companion_specs: Sequence[str] = (),
) -> str | None:
    """Protect the spec a project declares from being rewritten by lintro.

    Only the *declared* spec is consulted, because that is what the project
    author wrote down and what an install or upgrade command would overwrite.
    The spec is classified by shape (#2045):

    - **Exact-compatible** (``3.9.4``, ``^3.9.4``, ``~3.9.4``, ``=3.9.4``,
      ``v3.9.4``, ``^v3.9.4``, ``3.9.4+build``; one operator and one ``v``
      stripped, build metadata dropped) is compared with lintro's version.
      A different version at or above *minimum* is the project's pin and
      wins (#3644): on the install path the manager's install-all command
      restores it and the plan notes the difference
      (:func:`project_pin`). An installed tool is checked against that pin
      by the installer before any upgrade is planned, so the upgrade path
      still explains the difference instead of offering a restore that
      would change nothing (``lintro doctor`` shows this hint). A version
      below *minimum* is a conflict that needs an explicit decision,
      because restoring it would end with a version lintro refuses to run.
    - **Range** (``>=3.9.4``, ``3.9.x``, ``*``, ``||`` unions) that can
      resolve to *minimum* or later is not a conflict: the project's range
      governs. The install path installs the project's dependencies and lets
      the resolver satisfy it. The upgrade path does not rewrite the range
      either; it asks for a decision. A range whose upper bound is below
      *minimum* (``2.x``, ``<3``), or one whose bounds cannot be read, is a
      conflict and nothing runs: a project install would only end with a
      version lintro rejects.
    - **Opaque** (``workspace:``, ``npm:`` aliases, git and tarball URLs,
      local paths, dist-tags) is never called a conflict. lintro names the
      form and does not override it.

    A declared-but-missing package does not need a versioned add at all. It
    needs the project's own dependencies installed, which restores the
    declared version from the lockfile. ``npm install -D prettier@3.9.4``
    would rewrite ``^3.9.4`` (and turns ``>=3.9.4`` into ``^3.9.4``), so on
    the install path a matching or range declaration returns the manager's
    install-all command. The install plan announces that this installs the
    whole project's dependencies (:func:`whole_project_install_root`). On the
    upgrade path a matching exact declaration is not a conflict and the
    versioned add proceeds.

    Args:
        env: The current install environment.
        package: npm package name.
        version: Version lintro recommends.
        minimum: Lowest version lintro accepts.
        upgrading: Whether the caller is planning an upgrade of an already
            installed tool rather than a first install.
        companion_specs: Specs of the companions lintro adds in this
            project, offered in the adopt command with the tool's own.

    Returns:
        A manual-action message, the manager's install-all command, or None
        when there is no declaration to protect (or an upgrade of a matching
        exact declaration should proceed).
    """
    project = env.node_project
    if project is None or env.prefer_global:
        return None
    declared = project.declared_spec(package)
    if declared is None:
        return None
    manager, _source = env.node_manager()
    restore = NODE_MANAGER_COMMANDS[manager].install_all
    adopt = add_dependency_command(
        manager=manager,
        spec=" ".join([f"{package}@{version}", *companion_specs]),
        global_install=False,
    )
    kind = classify_declared_spec(declared)
    if kind is DeclaredSpecKind.OPAQUE:
        verb = "Upgrade" if upgrading else "Install"
        return (
            f"{verb} {package} through the project: this project manages "
            f"{package} via {describe_opaque_spec(declared)} (`{declared}`) "
            f"in package.json; lintro will not override it."
        )
    # Every message below names a yarn command to run, so where Yarn 1 would
    # refuse to run it the message is the manual hint instead (#3539). A bare
    # ``restore`` is still returned as is: it is the marker callers turn into a
    # plan, and each of them applies the same guard.
    refusal = _yarn_refusal(
        env,
        package=package,
        what=" ".join([f"{package}@{version}", *companion_specs]),
        upgrading=upgrading,
        detail=(
            f"package.json declares {package} {declared}; lintro recommends "
            f"{version} and accepts {minimum} or later."
        ),
    )
    if kind is DeclaredSpecKind.RANGE:
        admits = range_admits_at_least(declared, minimum)
        if admits is not True:
            return refusal or _range_conflict(
                package,
                declared,
                excluded=admits is False,
                version=version,
                minimum=minimum,
                adopt=adopt,
                upgrading=upgrading,
            )
        if not upgrading:
            return restore
        return refusal or (
            f"Upgrade {package} explicitly: this project declares the range "
            f"`{declared}` in package.json, which lintro will not rewrite. "
            f"Update {package} within that range with {manager}, or run "
            f"`{adopt}` to pin lintro's version {version}."
        )
    if exact_version(declared) == version:
        return None if upgrading else restore
    if not upgrading and _project_pin(env, package, version, minimum=minimum):
        return restore
    if refusal is not None:
        return refusal
    difference = (
        f"this project declares {declared} in package.json but lintro "
        f"recommends {version}."
    )
    if upgrading:
        return (
            f"Upgrade {package} explicitly: {difference} "
            f"Run `{adopt}` to adopt lintro's version, or keep the project pin."
        )
    return (
        f"Install {package} from the project: {difference} "
        f"Run `{restore}` to install the version this project pins, or "
        f"`{adopt}` to adopt lintro's instead."
    )


def _range_conflict(
    package: str,
    declared: str,
    *,
    excluded: bool,
    version: str,
    minimum: str,
    adopt: str,
    upgrading: bool,
) -> str:
    """Explain a declared range that cannot be shown to reach lintro's minimum.

    Args:
        package: npm package name.
        declared: The declared range.
        excluded: True when the range's upper bound is below *minimum*; False
            when its bounds could not be read.
        version: Version lintro recommends.
        minimum: Lowest version lintro accepts.
        adopt: Command that pins lintro's version in the project.
        upgrading: Whether the caller is planning an upgrade.

    Returns:
        A manual-action message; nothing is run for it.
    """
    verb = "Upgrade" if upgrading else "Install"
    floor = (
        f"lintro's version {version}"
        if minimum == version
        else f"lintro's minimum {minimum} (lintro recommends {version})"
    )
    reach = (
        "does not admit"
        if excluded
        else "may not admit (lintro cannot read its bounds)"
    )
    return (
        f"{verb} {package} explicitly: this project declares the range "
        f"`{declared}` in package.json, which {reach} {floor}. Run `{adopt}` "
        f"to adopt lintro's version, or widen the range."
    )


def whole_project_install_root(
    env: InstallEnvironment,
    command: str,
) -> Path | None:
    """Return the project root when *command* installs the whole project.

    ``npm install`` (and its bun, pnpm and yarn equivalents) installs every
    dependency the manifest declares, runs install scripts and can update the
    lockfile. :func:`_pin_conflict` plans it for one declared tool, so the
    install plan has to say that it does more than install that tool (#2045).

    Args:
        env: The current install environment.
        command: A planned install command.

    Returns:
        The project root the command runs in, or None when the command is not
        a project-wide install.
    """
    project = env.node_project
    if project is None or env.installs_globally():
        return None
    project_wide = {commands.install_all for commands in NODE_MANAGER_COMMANDS.values()}
    return project.root if command in project_wide else None


def _brew_hint(
    env: InstallEnvironment,
    tool_name: str,
    *,
    verb: str,
) -> str | None:
    """Build a Homebrew command when brew is the right authority here.

    Args:
        env: The current install environment.
        tool_name: Canonical tool name.
        verb: ``"install"`` or ``"upgrade"``.

    Returns:
        Shell command string, or None when brew should not be used.
    """
    brew_pkg = BREW_FORMULA_NAMES.get(tool_name)
    if brew_pkg is None or not env.has(PackageManager.BREW):
        return None
    # Inside a Node project the project's own dependency set is the authority,
    # so a machine-wide formula must not pre-empt it (#2005). The exception is a
    # machine with no Node package manager at all: prerequisites pass on brew
    # alone, so without this a project-local `npm install -D` would be planned
    # on a machine that has no npm and fail with a raw OS error.
    if (
        env.node_project is not None
        and not env.prefer_global
        and _has_node_manager(env)
    ):
        return None
    if _is_homebrew_context(env) or not _has_node_manager(env):
        return f"brew {verb} {brew_pkg}"
    return None


def _has_node_manager(env: InstallEnvironment) -> bool:
    """Report whether any supported Node package manager is installed.

    pnpm and yarn count: a pnpm-only machine can install Node tools perfectly
    well, and previously fell through to the "install Node.js first" skip.

    Args:
        env: The current install environment.

    Returns:
        True when at least one Node package manager is on PATH.
    """
    return any(env.has(manager) for manager in NODE_MANAGERS)


def _is_homebrew_context(env: InstallEnvironment) -> bool:
    """Check if the environment is a Homebrew install with brew available."""
    return env.has(PackageManager.BREW) and env.install_context in (
        InstallContext.HOMEBREW_FULL,
        InstallContext.HOMEBREW_BIN,
    )


register_strategy(NpmStrategy())
