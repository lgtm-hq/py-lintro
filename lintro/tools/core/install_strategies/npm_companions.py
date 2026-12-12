"""Companion npm packages: which ones to add, and what a target already has.

A manifest entry may list companion packages that ``lintro install`` adds with
the tool (#3621): commitlint needs ``@commitlint/config-conventional`` to
``extends``. After an install or an upgrade the tool and every companion must
be present at lintro's pins, except a package the project itself declares,
whose own pin wins.

Planning reads companion state from the ``node_modules`` directory of the
target the install was asked for, and nowhere else: the project's own
``node_modules`` for a project install, the package manager's global package
directory for ``--global``. Where the tool's executable lives says nothing
about that target (the executable on PATH may belong to another target, or be
a wrapper outside any ``node_modules``), so it is not consulted. The global
directory comes from the manager itself (:func:`global_node_modules`); when it
cannot be determined the companions are planned again, because installing a
pinned package is idempotent and guessing is not safe.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess  # nosec B404 - asks a package manager for its global directory, shell=False
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from lintro.enums.install_context import PackageManager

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


#: Seconds to wait for a package manager to name its global directory.
_GLOBAL_ROOT_TIMEOUT_SECONDS = 15

#: ``bun pm ls -g`` heads its tree with ``<global dir> node_modules (N installed)``.
_BUN_LS_HEADER = re.compile(r"^(?P<dir>.+) node_modules \(\d+ installed\)$")


def _first_line_path(output: str) -> Path | None:
    """Return the absolute path a manager printed on its first line.

    Args:
        output: The manager's standard output.

    Returns:
        The path, or None when the first line is not an absolute path.
    """
    lines = output.strip().splitlines()
    if not lines:
        return None
    path = Path(lines[0].strip())
    return path if path.is_absolute() else None


def _yarn_global_modules(output: str) -> Path | None:
    """Return the ``node_modules`` under the directory ``yarn global dir`` names.

    Args:
        output: Standard output of ``yarn global dir``.

    Returns:
        The directory, or None when the output names none.
    """
    path = _first_line_path(output)
    return path / "node_modules" if path is not None else None


def _bun_global_modules(output: str) -> Path | None:
    """Return the ``node_modules`` named in the header of ``bun pm ls -g``.

    bun has no command that prints its global install directory alone; the
    tree listing names it on its first line.

    Args:
        output: Standard output of ``bun pm ls -g``.

    Returns:
        The directory, or None when the header is not in the expected shape.
    """
    lines = output.strip().splitlines()
    match = _BUN_LS_HEADER.match(lines[0].strip()) if lines else None
    if match is None:
        return None
    path = Path(match.group("dir"))
    return path / "node_modules" if path.is_absolute() else None


#: How to ask each manager for its global ``node_modules``: the arguments
#: after the manager's executable, and how to read the answer.
_GLOBAL_ROOT_QUERIES: dict[
    PackageManager,
    tuple[tuple[str, ...], Callable[[str], Path | None]],
] = {
    PackageManager.NPM: (("root", "-g"), _first_line_path),
    PackageManager.PNPM: (("root", "-g"), _first_line_path),
    PackageManager.YARN: (("global", "dir"), _yarn_global_modules),
    PackageManager.BUN: (("pm", "ls", "-g"), _bun_global_modules),
}


def global_node_modules(manager: PackageManager) -> Path | None:
    """Ask *manager* for the ``node_modules`` its global installs go to.

    The answer comes from the manager, not from the executable a run would
    use, so it holds when that executable is a wrapper or a shim, or belongs
    to another target. Callers ask once per plan.

    Args:
        manager: Node package manager whose global directory is wanted.

    Returns:
        The directory, or None when the manager is not on PATH, fails, or
        answers in a shape lintro cannot read.
    """
    query = _GLOBAL_ROOT_QUERIES.get(manager)
    executable = shutil.which(manager)
    if query is None or executable is None:
        return None
    args, parse = query
    try:
        result = (
            subprocess.run(  # nosec B603 - fixed argv resolved from PATH, shell=False
                [executable, *args],
                capture_output=True,
                text=True,
                timeout=_GLOBAL_ROOT_TIMEOUT_SECONDS,
                check=False,
            )
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.debug(f"Could not ask {manager} for its global directory: {exc}")
        return None
    if result.returncode != 0:
        return None
    return parse(result.stdout)


def installed_companion_version(package: str, root: Path) -> str | None:
    """Return the version of *package* installed in the ``node_modules`` *root*.

    Args:
        package: npm package name (``@scope/name`` or ``name``).
        root: The requested target's ``node_modules`` directory.

    Returns:
        The ``version`` from the package's ``package.json``, or None when
        *root* holds no readable one.
    """
    manifest = root.joinpath(*package.split("/"), "package.json")
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    version = data.get("version") if isinstance(data, dict) else None
    return version if isinstance(version, str) and version else None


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
