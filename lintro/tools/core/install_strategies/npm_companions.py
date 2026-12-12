"""Companion npm packages: which ones to add, and what a target already has.

A manifest entry may list companion packages that ``lintro install`` adds with
the tool (#3621): commitlint needs ``@commitlint/config-conventional`` to
``extends``. After an install or an upgrade the tool and every companion must
be present at lintro's pins, except a package the project itself declares,
whose own pin wins.

Planning reads companion state from disk instead of asking a package manager:
a companion counts as installed when its ``package.json`` sits in a
``node_modules`` directory that Node would search, either the project's own
(for a project install) or one above the real path of the installed tool. The
second rule covers npm (``<prefix>/lib/node_modules``), bun
(``~/.bun/install/global/node_modules``) and pnpm global layouts alike,
because each links the tool's executable into the ``node_modules`` tree that
also holds its globally installed siblings.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lintro.tools.core.install_strategies.environment import InstallEnvironment
    from lintro.tools.core.manifest_models import CompanionPackage, ManifestTool


def companion_spec(companion: CompanionPackage) -> str:
    """Return the ``package@version`` spec that installs a companion at its pin.

    Args:
        companion: The companion package.

    Returns:
        The install spec.
    """
    return f"{companion.package}@{companion.version}"


def undeclared_companions(
    env: InstallEnvironment,
    companions: Iterable[CompanionPackage],
) -> tuple[CompanionPackage, ...]:
    """Return the companions lintro owns the pin of in this target.

    A global install owns every companion: nothing else owns the global
    prefix. A project install leaves out each companion the project already
    declares, so the project's own pin wins and its ``package.json`` entry is
    never rewritten.

    Args:
        env: The current install environment.
        companions: The tool's companion packages.

    Returns:
        The companions lintro may add at its pins, in manifest order.
    """
    project = env.node_project
    if env.installs_globally() or project is None:
        return tuple(companions)
    return tuple(c for c in companions if project.declared_spec(c.package) is None)


def companion_search_roots(
    env: InstallEnvironment,
    executable: Path | None,
) -> tuple[Path, ...]:
    """Return the ``node_modules`` directories that can hold a tool's companions.

    For a project install the project's ``node_modules`` comes first. Then
    come the ``node_modules`` ancestors of the installed tool's real path,
    nearest first, which is where Node itself looks for a package next to
    the tool.

    Args:
        env: The current install environment.
        executable: Path of the installed tool's executable, or None when it
            is not known.

    Returns:
        Candidate directories, without duplicates.
    """
    roots: list[Path] = []
    project = env.node_project
    if project is not None and not env.installs_globally():
        roots.append(project.root / "node_modules")
    if executable is not None:
        try:
            real = executable.resolve()
        except OSError:
            real = executable
        roots.extend(parent for parent in real.parents if parent.name == "node_modules")
    return tuple(dict.fromkeys(roots))


def installed_companion_version(
    package: str,
    roots: Iterable[Path],
) -> str | None:
    """Return the version of *package* found in the first root that holds it.

    Args:
        package: npm package name (``@scope/name`` or ``name``).
        roots: ``node_modules`` directories to search, in order.

    Returns:
        The ``version`` from the package's ``package.json``, or None when no
        root holds a readable one.
    """
    for root in roots:
        manifest = root.joinpath(*package.split("/"), "package.json")
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        version = data.get("version") if isinstance(data, dict) else None
        if isinstance(version, str) and version:
            return version
    return None


def package_json_additions(
    env: InstallEnvironment,
    tool: ManifestTool,
    command: str,
) -> tuple[str, ...]:
    """Return the companion specs *command* adds to the project's package.json.

    Args:
        env: The current install environment.
        tool: Tool the command was planned for.
        command: The planned command.

    Returns:
        Companion specs that the command passes to a project dev-dependency
        add, in manifest order; empty for a global install.
    """
    if env.installs_globally() or not tool.companions:
        return ()
    try:
        argv = set(shlex.split(command))
    except ValueError:
        return ()
    return tuple(
        spec
        for spec in map(companion_spec, undeclared_companions(env, tool.companions))
        if spec in argv
    )
