"""npm ecosystem adapter for collecting package licenses.

Reads license information from a project's ``package.json`` and, when
available, the ``license`` fields of installed packages under
``node_modules``. Operates entirely offline.
"""

from __future__ import annotations

import json
import os
import re
from collections import deque
from pathlib import Path
from typing import Any

from lintro.licenses.errors import LicenseCollectionError
from lintro.licenses.models import PackageLicense
from lintro.licenses.spdx import normalize_to_spdx

# Manifests of installed packages, relative to the root ``node_modules``:
# hoisted, nested, and in a store such as ``.pnpm/<id>/node_modules/<name>``.
# Other ``package.json`` files are package contents (module-type markers, test
# fixtures that may be malformed on purpose), not inventory entries.
_PACKAGE = r"(?:@[^/]+/)?[^@./][^/]*"
_INSTALLED_MANIFEST = re.compile(
    rf"(?:\.[^/]+/[^/]+/node_modules/)?(?:{_PACKAGE}/node_modules/)*"
    rf"{_PACKAGE}/package\.json",
)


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


def _dep_folder(name: str) -> Path:
    """Return the ``node_modules`` relative path for a dependency name.

    Args:
        name: npm package name, including scoped names.

    Returns:
        Path: Relative path segment under ``node_modules``.
    """
    if name.startswith("@"):
        scope, package = name.split("/", 1)
        return Path(scope) / package
    return Path(name)


def _manifest_for_dep(node_modules: Path, dep_name: str) -> Path | None:
    """Resolve a direct dependency manifest under a ``node_modules`` root.

    Args:
        node_modules: ``node_modules`` directory to search.
        dep_name: Dependency package name.

    Returns:
        Path | None: Path to ``package.json`` when present.
    """
    manifest = node_modules / _dep_folder(dep_name) / "package.json"
    return manifest if manifest.is_file() else None


def _resolve_dependency_manifest(
    parent_manifest: Path,
    dep_name: str,
) -> Path | None:
    """Resolve a dependency manifest reachable from an installed package.

    Searches the package's nested ``node_modules`` first, then walks up
    through ancestor ``node_modules`` directories for hoisted installs.

    Args:
        parent_manifest: Path to the parent package's ``package.json``.
        dep_name: Dependency package name.

    Returns:
        Path | None: Resolved dependency manifest, if installed.
    """
    search_roots: list[Path] = []
    seen: set[Path] = set()
    # A package's own nested node_modules shadows any hoisted install, so it
    # must be searched before walking up to ancestor node_modules roots.
    nested_node_modules = parent_manifest.parent / "node_modules"
    search_roots.append(nested_node_modules)
    seen.add(nested_node_modules)
    for ancestor in parent_manifest.parents:
        if ancestor.name == "node_modules" and ancestor not in seen:
            search_roots.append(ancestor)
            seen.add(ancestor)

    for node_modules in search_roots:
        manifest = _manifest_for_dep(node_modules=node_modules, dep_name=dep_name)
        if manifest is not None:
            return manifest
    return None


def _build_dev_prod_map(
    root_data: dict[str, Any],
    node_modules: Path,
) -> dict[Path, bool]:
    """Classify installed manifests as production or development dependencies.

    Walks the installed dependency graph from root ``dependencies`` and
    ``devDependencies``. Transitive ``dependencies``, ``optionalDependencies``,
    ``peerDependencies``, and ``bundled``/``bundleDependencies`` inherit the
    classification of their parent. Production classification wins when a
    package is reachable via both prod and dev paths.

    Args:
        root_data: Parsed root ``package.json`` contents.
        node_modules: Root ``node_modules`` directory.

    Returns:
        dict[Path, bool]: Manifest path to ``is_dev`` flag.
    """
    classification: dict[Path, bool] = {}
    queue: deque[tuple[Path, bool]] = deque()

    for dep_name in root_data.get("dependencies", {}):
        manifest = _manifest_for_dep(node_modules=node_modules, dep_name=dep_name)
        if manifest is not None:
            queue.append((manifest, False))

    for dep_name in root_data.get("devDependencies", {}):
        manifest = _manifest_for_dep(node_modules=node_modules, dep_name=dep_name)
        if manifest is not None:
            queue.append((manifest, True))

    while queue:
        manifest, is_dev = queue.popleft()
        # Process each node at most twice: once when first seen, and once more
        # only to downgrade dev -> prod. npm permits circular dependencies
        # (notably via peer/optional edges), so without this guard a dev-side
        # cycle (A -> B -> A) would re-enqueue forever and acyclic diamonds
        # would re-process exponentially.
        if manifest in classification:
            if not classification[manifest]:
                # Already finalized as production; nothing more to do.
                continue
            if is_dev:
                # Already dev and re-seen as dev; do not reprocess.
                continue
            # Downgrade dev -> prod, then reprocess children as production.
            classification[manifest] = False
        else:
            classification[manifest] = is_dev

        data = _read_manifest(manifest)
        parent_is_dev = classification[manifest]
        # Follow every edge that installs a nested package, not just runtime
        # ``dependencies``. An ``optionalDependencies``, ``peerDependencies``,
        # or ``bundled``/``bundleDependencies`` child of a dev-only tool is
        # installed under node_modules and must inherit its parent's dev
        # classification; otherwise it falls back to production and
        # ``ignore_dev_dependencies=True`` would still evaluate (and can fail)
        # a dev-only package against the deny policy.
        child_dep_names: set[str] = set()
        for mapping_key in (
            "dependencies",
            "optionalDependencies",
            "peerDependencies",
        ):
            mapping = data.get(mapping_key)
            if isinstance(mapping, dict):
                child_dep_names.update(str(name) for name in mapping)
        # ``bundledDependencies``/``bundleDependencies`` are a list of names.
        for bundled_key in ("bundledDependencies", "bundleDependencies"):
            bundled = data.get(bundled_key)
            if isinstance(bundled, list):
                child_dep_names.update(str(name) for name in bundled)
        for dep_name in child_dep_names:
            child_manifest = _resolve_dependency_manifest(
                parent_manifest=manifest,
                dep_name=dep_name,
            )
            if child_manifest is not None:
                queue.append((child_manifest, parent_is_dev))

    return classification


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

    for key in ("dependencies", "devDependencies"):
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
            scope, _, package = name.partition("/")
            if name.startswith("@") and (
                name.count("/") != 1 or len(scope) <= 1 or not package
            ):
                raise LicenseCollectionError(
                    "npm",
                    path,
                    f"{key} contains an invalid scoped name: {name!r}",
                )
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
    optional = root_data.get("optionalDependencies")
    if isinstance(optional, dict):
        declared.difference_update(optional)
    return sorted(
        name
        for name in declared
        if _manifest_for_dep(node_modules=node_modules, dep_name=name) is None
    )


def _find_manifests(node_modules: Path) -> list[Path]:
    """Find every ``package.json`` below ``node_modules``.

    Args:
        node_modules: Root ``node_modules`` directory.

    Returns:
        list[Path]: Sorted manifest paths; empty when nothing is installed.
    """

    def fail(error: OSError) -> None:
        """Propagate an unreadable directory instead of skipping it.

        Args:
            error: Error raised while listing a directory.

        Raises:
            error: The original error.
        """
        raise error

    if not node_modules.is_dir():
        return []
    return sorted(
        Path(directory, "package.json")
        for directory, _, files in os.walk(node_modules, onerror=fail)
        if "package.json" in files
    )


class NpmLicenseAdapter:
    """Collect license information for npm packages."""

    ecosystem = "npm"

    def get_licenses_from_package_json(
        self,
        path: Path,
        *,
        ignore_dev: bool = False,
    ) -> list[PackageLicense]:
        """Collect licenses from a ``package.json`` and its ``node_modules``.

        Args:
            path: Path to a ``package.json`` file.
            ignore_dev: Whether the policy ignores development dependencies,
                so a production-only install is a complete inventory.

        Returns:
            list[PackageLicense]: Discovered package licenses. Empty when the
                file does not exist or declares and installs no packages.

        Raises:
            LicenseCollectionError: A manifest or directory is unreadable or
                malformed, or a declared dependency is not installed.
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
            packages = self._collect_node_modules(
                node_modules=node_modules,
                dev_prod_map=_build_dev_prod_map(
                    root_data=root_data,
                    node_modules=node_modules,
                ),
                source=str(path),
            )
        except OSError as error:
            raise LicenseCollectionError(self.ecosystem, path, str(error)) from error

        return sorted(packages, key=lambda p: p.name.lower())

    def _collect_node_modules(
        self,
        node_modules: Path,
        *,
        dev_prod_map: dict[Path, bool],
        source: str,
    ) -> list[PackageLicense]:
        """Collect licenses from installed packages under ``node_modules``.

        Walks nested ``node_modules`` trees (including scoped packages) so
        transitive installs are not skipped.

        Args:
            node_modules: Path to the ``node_modules`` directory.
            dev_prod_map: Manifest path to development-dependency flag.
            source: Source file label recorded on each package.

        Returns:
            list[PackageLicense]: One entry per package manifest found.

        Raises:
            LicenseCollectionError: An installed package's manifest is
                unreadable or malformed.
        """
        results: list[PackageLicense] = []
        seen: set[tuple[str, str, str]] = set()
        for manifest in _find_manifests(node_modules):
            relative = manifest.relative_to(node_modules).as_posix()
            installed = _INSTALLED_MANIFEST.fullmatch(relative) is not None
            try:
                data = _read_manifest(manifest)
            except LicenseCollectionError:
                if installed:
                    raise
                continue
            name = data.get("name")
            if not isinstance(name, str) or not name.strip():
                if not installed:
                    continue
                # Its install directory still names a package without a name.
                directory = relative.removesuffix("/package.json")
                name = directory.rpartition("node_modules/")[2]
            version = data.get("version")
            if not isinstance(version, str) or not version.strip():
                version = "unknown"
            install_path = str(manifest.parent)
            dedupe_key = (name, version, install_path)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            raw = _extract_license_field(data)
            is_dev = dev_prod_map.get(manifest, False)
            results.append(
                PackageLicense(
                    name=name,
                    version=version,
                    license_id=normalize_to_spdx(raw),
                    license_name=raw,
                    source_file=source,
                    ecosystem=self.ecosystem,
                    is_dev=is_dev,
                ),
            )
        return results
