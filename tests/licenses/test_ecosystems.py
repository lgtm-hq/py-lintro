"""Tests for the Python and npm ecosystem adapters."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.config.licenses_config import LicensesConfig
from lintro.licenses.ecosystems import NpmLicenseAdapter, PythonLicenseAdapter
from lintro.licenses.errors import LicenseCollectionError
from lintro.licenses.models import LicenseStatus
from lintro.licenses.policy_engine import LicensePolicyEngine


def test_python_adapter_collects_installed_packages() -> None:
    """The Python adapter reports installed distributions with versions."""
    packages = PythonLicenseAdapter().get_installed_licenses()
    assert_that(packages).is_not_empty()
    names = {p.name.lower() for p in packages}
    # pydantic is a hard runtime dependency of lintro.
    assert_that(names).contains("pydantic")
    for package in packages:
        assert_that(package.ecosystem).is_equal_to("python")
        assert_that(package.version).is_not_empty()


def test_python_adapter_normalizes_known_license() -> None:
    """At least one installed package resolves to a known SPDX id."""
    packages = PythonLicenseAdapter().get_installed_licenses()
    resolved = [p for p in packages if p.license_id is not None]
    assert_that(resolved).is_not_empty()


def test_npm_adapter_reads_node_modules(tmp_path: Path) -> None:
    """The npm adapter reads licenses from node_modules manifests.

    Args:
        tmp_path: Temporary project directory.
    """
    (tmp_path / "package.json").write_text(
        json.dumps({"name": "root", "devDependencies": {"eslint": "1.0.0"}}),
    )
    node_modules = tmp_path / "node_modules"
    (node_modules / "react").mkdir(parents=True)
    (node_modules / "react" / "package.json").write_text(
        json.dumps({"name": "react", "version": "18.2.0", "license": "MIT"}),
    )
    (node_modules / "eslint").mkdir(parents=True)
    (node_modules / "eslint" / "package.json").write_text(
        json.dumps({"name": "eslint", "version": "1.0.0", "license": "MIT"}),
    )

    packages = NpmLicenseAdapter().get_licenses_from_package_json(
        tmp_path / "package.json",
    )
    by_name = {p.name: p for p in packages}
    assert_that(by_name).contains_key("react", "eslint")
    assert_that(by_name["react"].license_id).is_equal_to("MIT")
    assert_that(by_name["react"].is_dev).is_false()
    assert_that(by_name["eslint"].is_dev).is_true()


def test_npm_adapter_scoped_package(tmp_path: Path) -> None:
    """The npm adapter discovers scoped (@scope/name) packages.

    Args:
        tmp_path: Temporary project directory.
    """
    (tmp_path / "package.json").write_text(json.dumps({"name": "root"}))
    scoped = tmp_path / "node_modules" / "@types" / "node"
    scoped.mkdir(parents=True)
    scoped.joinpath("package.json").write_text(
        json.dumps({"name": "@types/node", "version": "20.0.0", "license": "MIT"}),
    )
    packages = NpmLicenseAdapter().get_licenses_from_package_json(
        tmp_path / "package.json",
    )
    assert_that([p.name for p in packages]).contains("@types/node")


def test_npm_adapter_legacy_licenses_array(tmp_path: Path) -> None:
    """The npm adapter supports the legacy licenses array field.

    Args:
        tmp_path: Temporary project directory.
    """
    (tmp_path / "package.json").write_text(json.dumps({"name": "root"}))
    pkg = tmp_path / "node_modules" / "old-pkg"
    pkg.mkdir(parents=True)
    pkg.joinpath("package.json").write_text(
        json.dumps(
            {
                "name": "old-pkg",
                "version": "1.0.0",
                "licenses": [{"type": "Apache-2.0"}],
            },
        ),
    )
    packages = NpmLicenseAdapter().get_licenses_from_package_json(
        tmp_path / "package.json",
    )
    assert_that(packages[0].license_id).is_equal_to("Apache-2.0")


def test_npm_adapter_missing_file_returns_empty(tmp_path: Path) -> None:
    """A missing package.json yields no packages.

    Args:
        tmp_path: Temporary directory without a manifest.
    """
    packages = NpmLicenseAdapter().get_licenses_from_package_json(
        tmp_path / "package.json",
    )
    assert_that(packages).is_empty()


@pytest.mark.parametrize("content", ["", "{", "null", "[]", '"root"', "1", "true"])
def test_npm_adapter_rejects_malformed_root(tmp_path: Path, content: str) -> None:
    """Invalid JSON and non-object roots are typed collection failures.

    Args:
        tmp_path: Temporary project directory.
        content: Malformed root manifest contents.
    """
    manifest = tmp_path / "package.json"
    manifest.write_text(content)

    with pytest.raises(LicenseCollectionError) as caught:
        NpmLicenseAdapter().get_licenses_from_package_json(manifest)

    assert_that(caught.value.ecosystem).is_equal_to("npm")
    assert_that(caught.value.source_file).is_equal_to(manifest)
    assert_that(caught.value.reason).is_not_empty()
    assert_that(str(caught.value)).contains("uncollected", "package.json")


@pytest.mark.parametrize("key", ["dependencies", "devDependencies"])
@pytest.mark.parametrize("value", [None, [], "pkg", 1, False, {"pkg": None}])
def test_npm_adapter_validates_root_dependency_fields(
    tmp_path: Path,
    key: str,
    value: object,
) -> None:
    """Only dependency maps of string specifications can be classified.

    Args:
        tmp_path: Temporary project directory.
        key: Root dependency field consumed by the collector.
        value: Invalid dependency field value.
    """
    manifest = tmp_path / "package.json"
    manifest.write_text(json.dumps({key: value}))

    with pytest.raises(LicenseCollectionError) as caught:
        NpmLicenseAdapter().get_licenses_from_package_json(manifest)

    assert_that(caught.value.reason).contains(key, "must be")


@pytest.mark.parametrize("name", ["@scope", "@scope/", "@/pkg", "@scope/pkg/extra"])
def test_npm_adapter_rejects_unresolvable_scoped_root_dependency(
    tmp_path: Path,
    name: str,
) -> None:
    """Malformed scoped names fail before constructing dependency paths.

    Args:
        tmp_path: Temporary project directory.
        name: A scoped name without a usable scope/package pair.
    """
    manifest = tmp_path / "package.json"
    manifest.write_text(json.dumps({"dependencies": {name: "1.0.0"}}))

    with pytest.raises(LicenseCollectionError) as caught:
        NpmLicenseAdapter().get_licenses_from_package_json(manifest)

    assert_that(caught.value.reason).contains("invalid scoped name", name)


@pytest.mark.parametrize(
    "failure",
    [PermissionError("access denied"), UnicodeError("bad encoding")],
)
def test_npm_adapter_wraps_root_read_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
) -> None:
    """Read failures retain their cause and do not become empty inventories.

    Args:
        tmp_path: Temporary project directory.
        monkeypatch: Fixture for simulating read failures regardless of OS user.
        failure: Error raised while reading the manifest.
    """
    manifest = tmp_path / "package.json"
    manifest.write_text("{}")

    def fail_read(self: Path, **kwargs: object) -> str:
        raise failure

    monkeypatch.setattr(Path, "read_text", fail_read)
    with pytest.raises(LicenseCollectionError) as caught:
        NpmLicenseAdapter().get_licenses_from_package_json(manifest)

    assert_that(caught.value.__cause__).is_same_as(failure)
    assert_that(caught.value.reason).is_equal_to(str(failure))


@pytest.mark.parametrize(
    "content",
    [
        "{}",
        '{"dependencies": {}, "devDependencies": {}}',
        '{"optionalDependencies": {"missing": "1"}}',
        '{"dependencies": {"a": "1"}, "optionalDependencies": {"a": "1"}}',
        '{"unrelated": null, "name": 123}',
    ],
)
def test_npm_adapter_valid_empty_inventory(tmp_path: Path, content: str) -> None:
    """Valid roots that require no installed package have empty inventories.

    Args:
        tmp_path: Temporary project directory.
        content: A valid root, including fields the collector does not consume.
    """
    manifest = tmp_path / "package.json"
    manifest.write_text(content)
    assert_that(
        NpmLicenseAdapter().get_licenses_from_package_json(manifest),
    ).is_empty()


def test_npm_adapter_reports_shadowed_nested_versions(tmp_path: Path) -> None:
    """Nested installs with the same name but different versions are kept.

    Args:
        tmp_path: Temporary project directory.
    """
    (tmp_path / "package.json").write_text(
        json.dumps(
            {
                "name": "root",
                "dependencies": {"parent-pkg": "1.0.0"},
            },
        ),
    )
    parent = tmp_path / "node_modules" / "parent-pkg"
    parent.mkdir(parents=True)
    parent.joinpath("package.json").write_text(
        json.dumps(
            {
                "name": "parent-pkg",
                "version": "1.0.0",
                "license": "MIT",
                "dependencies": {"shared-lib": "1.0.0"},
            },
        ),
    )
    nested = parent / "node_modules" / "shared-lib"
    nested.mkdir(parents=True)
    nested.joinpath("package.json").write_text(
        json.dumps(
            {
                "name": "shared-lib",
                "version": "1.0.0",
                "license": "GPL-3.0",
            },
        ),
    )
    hoisted = tmp_path / "node_modules" / "shared-lib"
    hoisted.mkdir(parents=True)
    hoisted.joinpath("package.json").write_text(
        json.dumps(
            {
                "name": "shared-lib",
                "version": "2.0.0",
                "license": "MIT",
            },
        ),
    )

    packages = NpmLicenseAdapter().get_licenses_from_package_json(
        tmp_path / "package.json",
    )
    shared = [p for p in packages if p.name == "shared-lib"]
    assert_that(shared).is_length(2)
    assert_that({p.version for p in shared}).is_equal_to({"1.0.0", "2.0.0"})


def test_npm_adapter_shadowed_denied_license_fails_policy(tmp_path: Path) -> None:
    """A denied license in a shadowed nested version is still evaluated.

    Args:
        tmp_path: Temporary project directory.
    """
    (tmp_path / "package.json").write_text(
        json.dumps(
            {
                "name": "root",
                "dependencies": {"parent-pkg": "1.0.0"},
            },
        ),
    )
    parent = tmp_path / "node_modules" / "parent-pkg"
    parent.mkdir(parents=True)
    parent.joinpath("package.json").write_text(
        json.dumps(
            {
                "name": "parent-pkg",
                "version": "1.0.0",
                "license": "MIT",
                "dependencies": {"shared-lib": "1.0.0"},
            },
        ),
    )
    nested = parent / "node_modules" / "shared-lib"
    nested.mkdir(parents=True)
    nested.joinpath("package.json").write_text(
        json.dumps(
            {
                "name": "shared-lib",
                "version": "1.0.0",
                "license": "GPL-3.0",
            },
        ),
    )
    hoisted = tmp_path / "node_modules" / "shared-lib"
    hoisted.mkdir(parents=True)
    hoisted.joinpath("package.json").write_text(
        json.dumps(
            {
                "name": "shared-lib",
                "version": "2.0.0",
                "license": "MIT",
            },
        ),
    )

    packages = NpmLicenseAdapter().get_licenses_from_package_json(
        tmp_path / "package.json",
    )
    engine = LicensePolicyEngine(LicensesConfig(policy="permissive"))
    results = engine.evaluate_all(packages)
    denied_names = [r.package.name for r in results if r.status is LicenseStatus.DENIED]
    assert_that(denied_names).contains("shared-lib")


def test_npm_adapter_classifies_transitive_dev_dependencies(tmp_path: Path) -> None:
    """Transitive dependencies of a dev dependency are classified as dev.

    Args:
        tmp_path: Temporary project directory.
    """
    (tmp_path / "package.json").write_text(
        json.dumps(
            {
                "name": "root",
                "devDependencies": {"eslint": "1.0.0"},
            },
        ),
    )
    eslint = tmp_path / "node_modules" / "eslint"
    eslint.mkdir(parents=True)
    eslint.joinpath("package.json").write_text(
        json.dumps(
            {
                "name": "eslint",
                "version": "1.0.0",
                "license": "MIT",
                "dependencies": {"lodash": "4.0.0"},
            },
        ),
    )
    lodash = tmp_path / "node_modules" / "lodash"
    lodash.mkdir(parents=True)
    lodash.joinpath("package.json").write_text(
        json.dumps(
            {
                "name": "lodash",
                "version": "4.0.0",
                "license": "MIT",
            },
        ),
    )

    packages = NpmLicenseAdapter().get_licenses_from_package_json(
        tmp_path / "package.json",
    )
    by_name = {p.name: p for p in packages}
    assert_that(by_name["eslint"].is_dev).is_true()
    assert_that(by_name["lodash"].is_dev).is_true()


def test_npm_adapter_classifies_optional_and_peer_children_of_dev(
    tmp_path: Path,
) -> None:
    """Optional/peer children of a dev dependency inherit dev classification.

    A dev-only tool's ``optionalDependencies`` and ``peerDependencies`` are
    installed under node_modules; they must inherit the parent's dev flag so
    ``ignore_dev_dependencies=True`` does not evaluate them as production.

    Args:
        tmp_path: Temporary project directory.
    """
    (tmp_path / "package.json").write_text(
        json.dumps(
            {
                "name": "root",
                "devDependencies": {"toolkit": "1.0.0"},
            },
        ),
    )
    toolkit = tmp_path / "node_modules" / "toolkit"
    toolkit.mkdir(parents=True)
    toolkit.joinpath("package.json").write_text(
        json.dumps(
            {
                "name": "toolkit",
                "version": "1.0.0",
                "license": "MIT",
                "optionalDependencies": {"opt-child": "1.0.0"},
                "peerDependencies": {"peer-child": "1.0.0"},
                "bundledDependencies": ["bundled-child"],
            },
        ),
    )
    for child in ("opt-child", "peer-child", "bundled-child"):
        child_dir = tmp_path / "node_modules" / child
        child_dir.mkdir(parents=True)
        child_dir.joinpath("package.json").write_text(
            json.dumps(
                {"name": child, "version": "1.0.0", "license": "GPL-3.0-only"},
            ),
        )

    packages = NpmLicenseAdapter().get_licenses_from_package_json(
        tmp_path / "package.json",
    )
    by_name = {p.name: p for p in packages}
    assert_that(by_name["toolkit"].is_dev).is_true()
    assert_that(by_name["opt-child"].is_dev).is_true()
    assert_that(by_name["peer-child"].is_dev).is_true()
    assert_that(by_name["bundled-child"].is_dev).is_true()


def test_npm_adapter_terminates_on_dependency_cycle(tmp_path: Path) -> None:
    """The dev/prod walk terminates on a circular dependency graph.

    npm permits cycles (notably via peer/optional edges). The walk must not
    loop forever; a dev-side cycle ``a -> b -> a`` should classify both as dev.

    Args:
        tmp_path: Temporary project directory.
    """
    (tmp_path / "package.json").write_text(
        json.dumps({"name": "root", "devDependencies": {"a": "1.0.0"}}),
    )
    node_modules = tmp_path / "node_modules"
    for name, peer in (("a", "b"), ("b", "a")):
        pkg = node_modules / name
        pkg.mkdir(parents=True)
        pkg.joinpath("package.json").write_text(
            json.dumps(
                {
                    "name": name,
                    "version": "1.0.0",
                    "license": "MIT",
                    "dependencies": {peer: "1.0.0"},
                },
            ),
        )

    packages = NpmLicenseAdapter().get_licenses_from_package_json(
        tmp_path / "package.json",
    )
    by_name = {p.name: p for p in packages}
    assert_that(by_name["a"].is_dev).is_true()
    assert_that(by_name["b"].is_dev).is_true()


def _install(root: Path, relative: str, content: str) -> Path:
    """Write one manifest below ``node_modules``.

    Args:
        root: Project directory.
        relative: Package directory relative to ``node_modules``.
        content: Manifest contents.

    Returns:
        Path: The written manifest.
    """
    manifest = root / "node_modules" / relative / "package.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(content)
    return manifest


@pytest.mark.parametrize("key", ["dependencies", "devDependencies"])
@pytest.mark.parametrize("name", ["missing", "@scope/missing"])
def test_npm_adapter_reports_uninstalled_dependencies(
    tmp_path: Path,
    key: str,
    name: str,
) -> None:
    """A declared dependency without an install is not an empty inventory.

    Args:
        tmp_path: Temporary project directory.
        key: Dependency field that declares the package.
        name: Declared package name.
    """
    manifest = tmp_path / "package.json"
    manifest.write_text(json.dumps({key: {"present": "1", name: "1"}}))
    _install(tmp_path, "present", '{"name": "present", "license": "MIT"}')

    with pytest.raises(LicenseCollectionError) as caught:
        NpmLicenseAdapter().get_licenses_from_package_json(manifest)

    assert_that(caught.value.source_file).is_equal_to(manifest)
    assert_that(caught.value.reason).contains("not installed: 1", name)


@pytest.mark.parametrize("empty_install", [False, True])
def test_npm_adapter_accepts_uninstalled_ignored_dev_dependencies(
    tmp_path: Path,
    empty_install: bool,
) -> None:
    """A dev-only project has an empty inventory when the policy ignores dev.

    Args:
        tmp_path: Temporary project directory.
        empty_install: Whether an empty ``node_modules`` exists.
    """
    manifest = tmp_path / "package.json"
    manifest.write_text('{"devDependencies": {"b": "1"}}')
    if empty_install:
        (tmp_path / "node_modules").mkdir()

    packages = NpmLicenseAdapter().get_licenses_from_package_json(
        manifest,
        ignore_dev=True,
    )

    assert_that(packages).is_empty()


@pytest.mark.parametrize(
    ("key", "ignore_dev"),
    [("dependencies", True), ("dependencies", False), ("devDependencies", False)],
)
def test_npm_adapter_empty_node_modules_is_not_an_install(
    tmp_path: Path,
    key: str,
    ignore_dev: bool,
) -> None:
    """An empty ``node_modules`` does not hide a dependency the policy covers.

    Args:
        tmp_path: Temporary project directory.
        key: Dependency field that declares the package.
        ignore_dev: Whether the policy ignores development dependencies.
    """
    manifest = tmp_path / "package.json"
    manifest.write_text(json.dumps({key: {"a": "1"}}))
    (tmp_path / "node_modules").mkdir()

    with pytest.raises(LicenseCollectionError, match="not installed: 1"):
        NpmLicenseAdapter().get_licenses_from_package_json(
            manifest,
            ignore_dev=ignore_dev,
        )


def test_npm_adapter_accepts_production_only_install(tmp_path: Path) -> None:
    """Ignored dev dependencies may be absent from an install.

    Args:
        tmp_path: Temporary project directory.
    """
    manifest = tmp_path / "package.json"
    manifest.write_text('{"dependencies": {"a": "1"}, "devDependencies": {"b": "1"}}')
    _install(tmp_path, "a", '{"name": "a", "license": "MIT"}')

    packages = NpmLicenseAdapter().get_licenses_from_package_json(
        manifest,
        ignore_dev=True,
    )

    assert_that([package.name for package in packages]).is_equal_to(["a"])


@pytest.mark.parametrize("content", ["{", "[]", "null", ""])
@pytest.mark.parametrize(
    "package",
    ["pkg", "@scope/pkg", "ok/node_modules/pkg", ".pnpm/pkg@1/node_modules/pkg"],
)
def test_npm_adapter_rejects_malformed_installed_manifest(
    tmp_path: Path,
    content: str,
    package: str,
) -> None:
    """An installed package that cannot be read fails the inventory.

    Args:
        tmp_path: Temporary project directory.
        content: Malformed manifest contents.
        package: Install location relative to ``node_modules``.
    """
    (tmp_path / "package.json").write_text("{}")
    installed = _install(tmp_path, package, content)

    with pytest.raises(LicenseCollectionError) as caught:
        NpmLicenseAdapter().get_licenses_from_package_json(tmp_path / "package.json")

    assert_that(caught.value.source_file).is_equal_to(installed)


def test_npm_adapter_ignores_malformed_fixture_inside_package(tmp_path: Path) -> None:
    """Packages such as ``resolve`` ship deliberately malformed test manifests.

    Args:
        tmp_path: Temporary project directory.
    """
    (tmp_path / "package.json").write_text('{"dependencies": {"resolve": "1"}}')
    _install(tmp_path, "resolve", '{"name": "resolve", "license": "MIT"}')
    _install(tmp_path, "resolve/test/malformed_package_json", "{")

    packages = NpmLicenseAdapter().get_licenses_from_package_json(
        tmp_path / "package.json",
    )

    assert_that([package.name for package in packages]).is_equal_to(["resolve"])


@pytest.mark.parametrize("content", ["{}", '{"name": " "}', '{"name": 1}'])
@pytest.mark.parametrize("package", ["pkg", "@scope/pkg"])
def test_npm_adapter_names_nameless_package_by_directory(
    tmp_path: Path,
    package: str,
    content: str,
) -> None:
    """An installed manifest without a usable name is still evaluated.

    Args:
        tmp_path: Temporary project directory.
        package: Install location, which is also the package name.
        content: Installed manifest contents.
    """
    (tmp_path / "package.json").write_text(json.dumps({"dependencies": {package: "1"}}))
    _install(tmp_path, package, content)

    packages = NpmLicenseAdapter().get_licenses_from_package_json(
        tmp_path / "package.json",
    )

    assert_that([found.name for found in packages]).is_equal_to([package])
    assert_that(packages[0].license_id).is_none()


@pytest.mark.parametrize("version", [None, 123, [], {}, "", " "])
def test_npm_adapter_replaces_unusable_version(
    tmp_path: Path,
    version: object,
) -> None:
    """An installed manifest without a usable version is still evaluated.

    Args:
        tmp_path: Temporary project directory.
        version: Unusable version value.
    """
    (tmp_path / "package.json").write_text('{"dependencies": {"pkg": "1"}}')
    _install(tmp_path, "pkg", json.dumps({"name": "pkg", "version": version}))

    packages = NpmLicenseAdapter().get_licenses_from_package_json(
        tmp_path / "package.json",
    )

    assert_that([found.version for found in packages]).is_equal_to(["unknown"])


def test_npm_adapter_reports_unreadable_install_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A directory below ``node_modules`` that cannot be listed is reported.

    Args:
        tmp_path: Temporary project directory.
        monkeypatch: Simulates the failure regardless of OS user.
    """
    (tmp_path / "package.json").write_text("{}")
    locked = _install(tmp_path, "locked", "{}").parent
    scandir = os.scandir

    def deny(path: str) -> object:
        if Path(path) == locked:
            raise PermissionError(13, "Permission denied", str(path))
        return scandir(path)

    monkeypatch.setattr(os, "scandir", deny)
    with pytest.raises(LicenseCollectionError) as caught:
        NpmLicenseAdapter().get_licenses_from_package_json(tmp_path / "package.json")

    assert_that(caught.value.reason).contains("Permission denied", "locked")
