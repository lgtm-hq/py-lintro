"""npm ecosystem adapter for collecting package licenses.

Reads license information from a project's ``package.json`` and the
``license`` fields of the packages installed for it: those under
``node_modules``, linked packages, and everything their dependencies resolve
to. Operates entirely offline.
"""

from __future__ import annotations

import json
import os
import re
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lintro.licenses.errors import LicenseCollectionError
from lintro.licenses.models import PackageLicense
from lintro.licenses.spdx import normalize_to_spdx

# Manifests of installed packages, relative to the root ``node_modules``:
# hoisted, nested, and in the store of an isolated install,
# ``<store>/<id>/node_modules/<name>``: ``.pnpm`` (pnpm), ``.bun`` (bun) or
# ``.store`` (npm's linked strategy).
# Other ``package.json`` files are package contents (module-type markers, test
# fixtures that may be malformed on purpose), not inventory entries.
_PACKAGE = r"(?:@[^/]+/)?[^@./][^/]*"
_INSTALLED_MANIFEST = re.compile(
    rf"(?:\.(?:pnpm|bun|store)/[^/]+/node_modules/)?(?:{_PACKAGE}/node_modules/)*"
    rf"{_PACKAGE}/package\.json",
)

# A dependency name, safe to join onto a path: npm's URL-safe characters,
# including the uppercase, ``~`` and ``_`` of legacy names. No segment starts
# with ``.``, and the name itself does not start with ``_``.
_NAME_SEGMENT = r"[A-Za-z0-9_~!*'()-][A-Za-z0-9._~!*'()-]*"
_DEPENDENCY_NAME = re.compile(rf"(?!_)(?:@{_NAME_SEGMENT}/)?{_NAME_SEGMENT}")


def _extract_license_field(data: dict[str, Any]) -> str | None:
    """Extract a raw license string from a ``package.json`` mapping.

    Supports the modern ``license`` string field and the legacy
    ``licenses`` array of ``{"type": ...}`` objects.

    Args:
        data: Parsed ``package.json`` contents.

    Returns:
        str | None: A raw license string, or None.
    """
    license_value = data.get("license")
    if isinstance(license_value, str) and license_value.strip():
        return license_value.strip()
    if isinstance(license_value, dict):
        type_value = license_value.get("type")
        if isinstance(type_value, str) and type_value.strip():
            return type_value.strip()

    legacy = data.get("licenses")
    if isinstance(legacy, list):
        for entry in legacy:
            if isinstance(entry, dict):
                type_value = entry.get("type")
                if isinstance(type_value, str) and type_value.strip():
                    return type_value.strip()
    return None


def _manifest_for_dep(node_modules: Path, dep_name: str) -> Path | None:
    """Resolve a dependency manifest under a ``node_modules`` directory.

    Args:
        node_modules: ``node_modules`` directory to search.
        dep_name: Dependency package name, including scoped names.

    Returns:
        Path | None: Path to ``package.json`` when present.
    """
    manifest = node_modules / dep_name / "package.json"
    return manifest if manifest.is_file() else None


def _real_manifest(package_dir: Path) -> Path:
    """Return the manifest path that identifies an installed package.

    Args:
        package_dir: Package directory, possibly reached through a link.

    Returns:
        Path: ``package.json`` below the directory's real path.
    """
    return Path(os.path.realpath(package_dir), "package.json")


def _resolve_dependency_manifest(
    parent_manifest: Path,
    dep_name: str,
) -> Path | None:
    """Resolve a dependency manifest the way Node resolves it from a package.

    Searches the ``node_modules`` of the package and then of each ancestor, so
    a nested install shadows a hoisted one. Starting from the package's real
    path is what finds the dependencies of a linked or store (``.pnpm``)
    install.

    Args:
        parent_manifest: Real path of the parent package's ``package.json``.
        dep_name: Dependency package name.

    Returns:
        Path | None: Real path of the dependency manifest, if installed.
    """
    package_dir = parent_manifest.parent
    for directory in (package_dir, *package_dir.parents):
        if directory.name == "node_modules":
            continue
        manifest = _manifest_for_dep(directory / "node_modules", dep_name)
        if manifest is not None:
            return _real_manifest(manifest.parent)
    return None


def _is_package_name(name: str) -> bool:
    """Tell whether a dependency name is safe to resolve as a path.

    Args:
        name: Key of a dependency map or entry of a bundle list.

    Returns:
        bool: True for a valid ``name`` or ``@scope/name`` without ``..``.
    """
    return ".." not in name and _DEPENDENCY_NAME.fullmatch(name) is not None


def _check_package_name(name: str, key: str, path: Path) -> None:
    """Reject a dependency name that does not name a package.

    Args:
        name: Declared dependency name.
        key: Manifest field that declares it.
        path: Declaring manifest.

    Raises:
        LicenseCollectionError: The name could resolve outside an install
            location.
    """
    if not _is_package_name(name):
        kind = "scoped" if name.startswith("@") else "package"
        raise LicenseCollectionError(
            "npm",
            path,
            f"{key} contains an invalid {kind} name: {name!r}",
        )


def _dependency_map(data: dict[str, Any], key: str, path: Path) -> dict[str, str]:
    """Return a validated dependency map of a manifest.

    Args:
        data: Parsed manifest.
        key: Dependency field to read.
        path: Manifest the data came from.

    Returns:
        dict[str, str]: Dependency name to version specifier.

    Raises:
        LicenseCollectionError: The field is not an object of package names to
            strings.
    """
    mapping = data.get(key, {})
    if not isinstance(mapping, dict):
        raise LicenseCollectionError("npm", path, f"{key} must be a JSON object")
    for name, spec in mapping.items():
        if not isinstance(spec, str):
            raise LicenseCollectionError(
                "npm",
                path,
                f"{key}[{name!r}] must be a string",
            )
        _check_package_name(name, key, path)
    return mapping


def _child_dependencies(data: dict[str, Any], path: Path) -> dict[str, bool]:
    """Name the packages an installed manifest can pull in.

    ``dependencies`` must be installed unless ``optionalDependencies`` names
    them too. Optional, peer and bundled entries are followed when installed
    but may be absent, since package managers differ on installing peers.

    Args:
        data: Parsed manifest of an installed package.
        path: Manifest the data came from.

    Returns:
        dict[str, bool]: Dependency name to whether it must be installed.

    Raises:
        LicenseCollectionError: A dependency field is malformed.
    """
    children: dict[str, bool] = {}
    # Later keys win, so an optional entry overrides a required one.
    for key in ("peerDependencies", "dependencies", "optionalDependencies"):
        # ``null`` and ``[]`` in a published package name nothing.
        if data.get(key) in (None, []):
            continue
        mapping = _dependency_map(data, key, path)
        children.update(dict.fromkeys(mapping, key == "dependencies"))
    for key in ("bundledDependencies", "bundleDependencies"):
        # A boolean bundles the ``dependencies`` already read above, and
        # ``null`` bundles nothing.
        bundled = data.get(key)
        if bundled is None or isinstance(bundled, bool):
            continue
        if not isinstance(bundled, list) or not all(
            isinstance(name, str) for name in bundled
        ):
            raise LicenseCollectionError(
                "npm",
                path,
                f"{key} must be a boolean or an array of names",
            )
        for name in bundled:
            _check_package_name(name, key, path)
            children.setdefault(name, False)
    return children


@dataclass
class _DependencyGraph:
    """Installed packages reached by following dependency edges.

    Attributes:
        is_dev: Manifest path to development-dependency flag.
        names: Manifest path to the name it was first required by.
        missing: Manifest path to its required but uninstalled dependencies.
    """

    is_dev: dict[Path, bool] = field(default_factory=dict)
    names: dict[Path, str] = field(default_factory=dict)
    missing: dict[Path, list[str]] = field(default_factory=dict)

    def walk(self, seeds: Iterable[tuple[str, Path, bool]]) -> None:
        """Follow dependency edges from the given packages.

        Children inherit the classification of their parent. Production
        classification wins when a package is reachable via both prod and dev
        paths.

        Args:
            seeds: ``(name, manifest, is_dev)`` for each starting package.
        """
        queue = deque(seeds)
        while queue:
            name, manifest, is_dev = queue.popleft()
            # Process each node at most twice: once when first seen, and once
            # more only to downgrade dev -> prod. npm permits circular
            # dependencies (notably via peer/optional edges), so without this
            # guard a dev-side cycle (A -> B -> A) would re-enqueue forever and
            # acyclic diamonds would re-process exponentially.
            if manifest in self.is_dev and (is_dev or not self.is_dev[manifest]):
                continue
            self.is_dev[manifest] = is_dev
            self.names.setdefault(manifest, name)

            missing: list[str] = []
            children = _child_dependencies(_read_manifest(manifest), manifest)
            for dep_name, required in children.items():
                child = _resolve_dependency_manifest(manifest, dep_name)
                if child is not None:
                    queue.append((dep_name, child, is_dev))
                elif required:
                    missing.append(dep_name)
            self.missing[manifest] = missing

    def missing_edges(self, *, ignore_dev: bool) -> list[str]:
        """Describe required dependencies that are not installed.

        Args:
            ignore_dev: Whether the policy ignores development dependencies,
                and therefore what they require.

        Returns:
            list[str]: Sorted ``parent -> dependency`` descriptions.
        """
        return sorted(
            f"{self.names[manifest]} -> {dep_name}"
            for manifest, dep_names in self.missing.items()
            if not (ignore_dev and self.is_dev[manifest])
            for dep_name in dep_names
        )


def _build_dependency_graph(
    root_data: dict[str, Any],
    node_modules: Path,
    linked: dict[Path, str],
) -> _DependencyGraph:
    """Walk the installed dependency graph of a project.

    Starts from the root's ``dependencies``, ``peerDependencies``,
    ``optionalDependencies`` and ``devDependencies``, then from linked packages
    the root does not reach, such as undeclared workspaces, which count as
    production, as do undeclared links in the root ``node_modules``. A peer is a
    production requirement, also when the root lists it as a development
    dependency to install it.

    Args:
        root_data: Parsed root ``package.json`` contents.
        node_modules: Root ``node_modules`` directory.
        linked: Manifest path to name of each linked package or root link.

    Returns:
        _DependencyGraph: The reached packages and their broken edges.
    """
    graph = _DependencyGraph()
    seeds: list[tuple[str, Path, bool]] = []
    # Production fields come first. An uninstalled entry seeds nothing.
    for key in (
        "dependencies",
        "peerDependencies",
        "optionalDependencies",
        "devDependencies",
    ):
        for dep_name in root_data.get(key, {}):
            manifest = _manifest_for_dep(node_modules=node_modules, dep_name=dep_name)
            if manifest is not None:
                is_dev = key == "devDependencies"
                seeds.append((dep_name, _real_manifest(manifest.parent), is_dev))
    graph.walk(seeds)
    graph.walk(
        [
            (name, manifest, False)
            for manifest, name in linked.items()
            if manifest not in graph.is_dev
        ],
    )
    return graph


def _read_manifest(path: Path) -> dict[str, Any]:
    """Read a ``package.json`` whose contents the inventory depends on.

    Args:
        path: Manifest to read.

    Returns:
        dict[str, Any]: The manifest's JSON object.

    Raises:
        LicenseCollectionError: The manifest is unreadable or malformed.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError) as error:
        raise LicenseCollectionError("npm", path, str(error)) from error
    if not isinstance(data, dict):
        raise LicenseCollectionError("npm", path, "manifest must be a JSON object")
    return data


def _read_root_manifest(path: Path) -> dict[str, Any] | None:
    """Read and validate the root fields used to classify dependencies.

    Args:
        path: Root ``package.json`` path.

    Returns:
        dict[str, Any] | None: Root mapping, or None for an absent manifest.

    Raises:
        LicenseCollectionError: The manifest is unreadable or malformed.
    """
    try:
        data = _read_manifest(path)
    except LicenseCollectionError as error:
        if isinstance(error.__cause__, FileNotFoundError) and not path.is_symlink():
            return None
        raise

    for key in (
        "dependencies",
        "devDependencies",
        "optionalDependencies",
        "peerDependencies",
    ):
        if key in data:
            data[key] = _dependency_map(data, key, path)
    return data


def _missing_dependencies(
    root_data: dict[str, Any],
    node_modules: Path,
    *,
    ignore_dev: bool,
) -> list[str]:
    """Name declared dependencies that have no installed manifest.

    Optional dependencies may legitimately be absent. So may development
    dependencies the policy ignores, as after ``npm ci --omit=dev``.

    Args:
        root_data: Validated root ``package.json`` contents.
        node_modules: Root ``node_modules`` directory.
        ignore_dev: Whether the policy ignores development dependencies.

    Returns:
        list[str]: Sorted names of the missing dependencies.
    """
    declared = set(root_data.get("dependencies", {}))
    if not ignore_dev:
        declared.update(root_data.get("devDependencies", {}))
    declared.difference_update(root_data.get("optionalDependencies", {}))
    return sorted(
        name
        for name in declared
        if _manifest_for_dep(node_modules=node_modules, dep_name=name) is None
    )


def _install_name(node_modules: Path, package_dir: Path) -> str | None:
    """Return the package name an install location stands for.

    Args:
        node_modules: Root ``node_modules`` directory.
        package_dir: Directory below it.

    Returns:
        str | None: The name its path gives the package, or None when the
            directory is not an install location.
    """
    relative = (package_dir / "package.json").relative_to(node_modules).as_posix()
    if _INSTALLED_MANIFEST.fullmatch(relative) is None:
        return None
    return relative.removesuffix("/package.json").rpartition("/node_modules/")[2]


def _find_installed(
    node_modules: Path,
) -> tuple[dict[Path, str], dict[Path, str]]:
    """Find the packages installed in or linked into ``node_modules``.

    A linked package is one whose install location is a link to a directory
    that is not itself an install location, as for a workspace or a ``file:``
    dependency. Other links point at packages the walk already lists, so only
    those in the root ``node_modules`` are kept, to have their dependencies
    followed. The links between the packages of a store are not.

    Args:
        node_modules: Root ``node_modules`` directory.

    Returns:
        tuple[dict[Path, str], dict[Path, str]]: Manifest path to install name,
            for packages at install locations, and for linked packages and
            root links.
    """

    def fail(error: OSError) -> None:
        """Propagate an unreadable directory instead of skipping it.

        Args:
            error: Error raised while listing a directory.

        Raises:
            error: The original error.
        """
        raise error

    installed: dict[Path, str] = {}
    linked: dict[Path, str] = {}
    if not node_modules.is_dir():
        return installed, linked

    store = Path(os.path.realpath(node_modules))
    for directory, directories, files in os.walk(node_modules, onerror=fail):
        directories.sort()
        if "package.json" in files:
            name = _install_name(node_modules, Path(directory))
            if name is not None:
                installed[_real_manifest(Path(directory))] = name
        for child in directories:
            path = Path(directory, child)
            if not path.is_symlink():
                continue
            name = _install_name(node_modules, path)
            manifest = _real_manifest(path)
            if name is None or not manifest.is_file():
                continue
            if (
                name == path.relative_to(node_modules).as_posix()
                or not manifest.is_relative_to(store)
                or _install_name(store, manifest.parent) is None
            ):
                linked[manifest] = name
    return installed, linked


class NpmLicenseAdapter:
    """Collect license information for npm packages."""

    ecosystem = "npm"

    def get_licenses_from_package_json(
        self,
        path: Path,
        *,
        ignore_dev: bool = False,
    ) -> list[PackageLicense]:
        """Collect licenses from a ``package.json`` and its installed packages.

        Args:
            path: Path to a ``package.json`` file.
            ignore_dev: Whether the policy ignores development dependencies,
                so a production-only install is a complete inventory.

        Returns:
            list[PackageLicense]: Discovered package licenses. Empty when the
                file does not exist or declares and installs no packages.

        Raises:
            LicenseCollectionError: A manifest or directory is unreadable or
                malformed, or a declared or required transitive dependency is
                not installed.
        """
        root_data = _read_root_manifest(path)
        if root_data is None:
            return []

        node_modules = path.parent / "node_modules"
        try:
            missing = _missing_dependencies(
                root_data,
                node_modules,
                ignore_dev=ignore_dev,
            )
            if missing:
                raise LicenseCollectionError(
                    self.ecosystem,
                    path,
                    f"declared dependencies not installed: {len(missing)} "
                    f"(first: {missing[0]})",
                )
            installed, linked = _find_installed(node_modules)
            graph = _build_dependency_graph(
                root_data=root_data,
                node_modules=node_modules,
                linked=linked,
            )
            broken = graph.missing_edges(ignore_dev=ignore_dev)
            if broken:
                raise LicenseCollectionError(
                    self.ecosystem,
                    path,
                    f"required transitive dependencies not installed: {len(broken)} "
                    f"(first: {broken[0]})",
                )
            # The graph adds what linked and store packages resolve to
            # outside the walked ``node_modules``.
            manifests = {**graph.names, **linked, **installed}
            # A project that links itself is not its own dependency.
            manifests.pop(_real_manifest(path.parent), None)
            packages = self._collect_packages(
                manifests,
                dev_prod_map=graph.is_dev,
                source=str(path),
            )
        except OSError as error:
            raise LicenseCollectionError(self.ecosystem, path, str(error)) from error

        return sorted(packages, key=lambda p: p.name.lower())

    def _collect_packages(
        self,
        manifests: dict[Path, str],
        *,
        dev_prod_map: dict[Path, bool],
        source: str,
    ) -> list[PackageLicense]:
        """Collect the licenses of installed packages.

        Args:
            manifests: Manifest path to install name for each package.
            dev_prod_map: Manifest path to development-dependency flag.
            source: Source file label recorded on each package.

        Returns:
            list[PackageLicense]: One entry per package.
        """
        results: list[PackageLicense] = []
        for manifest, install_name in sorted(manifests.items()):
            data = _read_manifest(manifest)
            name = data.get("name")
            if not isinstance(name, str) or not name.strip():
                # Its install location still names a package without a name.
                name = install_name
            version = data.get("version")
            if not isinstance(version, str) or not version.strip():
                version = "unknown"
            raw = _extract_license_field(data)
            results.append(
                PackageLicense(
                    name=name,
                    version=version,
                    license_id=normalize_to_spdx(raw),
                    license_name=raw,
                    source_file=source,
                    ecosystem=self.ecosystem,
                    is_dev=dev_prod_map.get(manifest, False),
                ),
            )
        return results
