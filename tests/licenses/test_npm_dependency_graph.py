"""Tests for linked packages and dependency edges in the npm license adapter."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli_utils.commands.licenses import licenses_command
from lintro.licenses.ecosystems import NpmLicenseAdapter
from lintro.licenses.errors import LicenseCollectionError
from lintro.licenses.models import PackageLicense


def _package(directory: Path, **fields: object) -> Path:
    """Write a package manifest.

    Args:
        directory: Package directory.
        **fields: Manifest fields; ``version`` and ``license`` have defaults.

    Returns:
        Path: The package directory.
    """
    directory.mkdir(parents=True, exist_ok=True)
    manifest = {"version": "1.0.0", "license": "MIT", **fields}
    (directory / "package.json").write_text(json.dumps(manifest))
    return directory


def _link(location: Path, target: Path) -> None:
    """Link an install location to a package directory.

    Args:
        location: Path of the link to create.
        target: Directory the link points to.
    """
    location.parent.mkdir(parents=True, exist_ok=True)
    location.symlink_to(target, target_is_directory=True)


def _collect(project: Path, *, ignore_dev: bool = True) -> list[PackageLicense]:
    """Collect the npm inventory of a project.

    Args:
        project: Project directory.
        ignore_dev: Whether the policy ignores development dependencies.

    Returns:
        list[PackageLicense]: Collected packages.
    """
    return NpmLicenseAdapter().get_licenses_from_package_json(
        project / "package.json",
        ignore_dev=ignore_dev,
    )


@pytest.mark.parametrize("declared", [True, False])
@pytest.mark.parametrize("name", ["linked", "@scope/linked"])
def test_linked_package_is_inventoried(
    tmp_path: Path,
    name: str,
    declared: bool,
) -> None:
    """A ``file:`` dependency or workspace outside ``node_modules`` is listed.

    Args:
        tmp_path: Temporary directory.
        name: Linked package name.
        declared: Whether the root declares it, unlike a bare workspace.
    """
    project = _package(
        tmp_path / "app",
        dependencies={name: "file:../lib"} if declared else {},
    )
    _link(
        project / "node_modules" / name,
        _package(tmp_path / "lib", name=name, license="GPL-3.0-only"),
    )

    packages = _collect(project)

    assert_that([(p.name, p.license_id, p.is_dev) for p in packages]).is_equal_to(
        [(name, "GPL-3.0-only", False)],
    )


@pytest.mark.parametrize("location", ["lib", "app"])
def test_linked_package_dependencies_are_inventoried(
    tmp_path: Path,
    location: str,
) -> None:
    """A linked package's dependencies count, wherever they are installed.

    Args:
        tmp_path: Temporary directory.
        location: Project that holds the dependency's ``node_modules``.
    """
    project = _package(tmp_path / "app", dependencies={"lib": "workspace:*"})
    lib = _package(project / "packages" / "lib", dependencies={"deep": "1"})
    _link(project / "node_modules" / "lib", lib)
    owner = lib if location == "lib" else project
    _package(owner / "node_modules" / "deep", name="deep", license="GPL-3.0-only")

    packages = _collect(project)

    assert_that([p.name for p in packages]).is_equal_to(["deep", "lib"])


def test_linked_package_outside_project_keeps_its_extras_out(tmp_path: Path) -> None:
    """Only what a linked package depends on is read from its own install.

    Args:
        tmp_path: Temporary directory.
    """
    project = _package(tmp_path / "app", dependencies={"lib": "file:../lib"})
    lib = _package(tmp_path / "lib", name="lib", dependencies={"used": "1"})
    _package(lib / "node_modules" / "used", name="used")
    _package(lib / "node_modules" / "its-dev-tool", name="its-dev-tool")
    _link(project / "node_modules" / "lib", lib)

    packages = _collect(project)

    assert_that([p.name for p in packages]).is_equal_to(["lib", "used"])


def test_linked_package_with_uninstalled_dependency_is_incomplete(
    tmp_path: Path,
) -> None:
    """A required dependency of a linked package must be installed.

    Args:
        tmp_path: Temporary directory.
    """
    project = _package(tmp_path / "app")
    lib = _package(tmp_path / "lib", dependencies={"gone": "1"})
    _link(project / "node_modules" / "lib", lib)

    with pytest.raises(LicenseCollectionError, match="lib -> gone"):
        _collect(project)


def test_project_linking_itself_is_not_a_dependency(tmp_path: Path) -> None:
    """A self-referencing ``file:.`` link does not list the project.

    Args:
        tmp_path: Temporary directory.
    """
    project = _package(tmp_path / "app", name="app", dependencies={"app": "file:."})
    _link(project / "node_modules" / "app", project)

    assert_that(_collect(project)).is_empty()


@pytest.mark.parametrize("hoisted", [False, True])
def test_store_install_follows_links_between_packages(
    tmp_path: Path,
    hoisted: bool,
) -> None:
    """A ``.pnpm`` layout resolves transitive edges from the real path.

    Args:
        tmp_path: Temporary directory.
        hoisted: Whether an undeclared root link also points at the dependency,
            which leaves it a development dependency.
    """
    project = _package(tmp_path / "app", devDependencies={"tool": "1"})
    store = project / "node_modules" / ".pnpm"
    tool = _package(
        store / "tool@1" / "node_modules" / "tool",
        name="tool",
        dependencies={"helper": "1"},
    )
    helper = _package(store / "helper@1" / "node_modules" / "helper", name="helper")
    _link(store / "tool@1" / "node_modules" / "helper", helper)
    _link(project / "node_modules" / "tool", tool)
    if hoisted:
        _link(project / "node_modules" / "helper", helper)

    packages = _collect(project, ignore_dev=False)

    assert_that([(p.name, p.is_dev) for p in packages]).is_equal_to(
        [("helper", True), ("tool", True)],
    )


def test_missing_transitive_dependency_is_incomplete(tmp_path: Path) -> None:
    """A required edge deep in the graph cannot be silently dropped.

    Args:
        tmp_path: Temporary directory.
    """
    project = _package(tmp_path, dependencies={"a": "1"})
    _package(project / "node_modules" / "a", dependencies={"b": "1"})
    _package(project / "node_modules" / "b", dependencies={"@scope/gone": "1"})

    with pytest.raises(LicenseCollectionError) as caught:
        _collect(project)

    assert_that(caught.value.source_file).is_equal_to(project / "package.json")
    assert_that(caught.value.reason).contains(
        "required transitive dependencies not installed: 1",
        "b -> @scope/gone",
    )


def test_installed_optional_dependency_requires_its_dependencies(
    tmp_path: Path,
) -> None:
    """An installed root optional dependency is validated like any other.

    Args:
        tmp_path: Temporary directory.
    """
    project = _package(tmp_path, optionalDependencies={"extra": "1"})
    _package(project / "node_modules" / "extra", dependencies={"gone": "1"})

    with pytest.raises(LicenseCollectionError, match="extra -> gone"):
        _collect(project)


@pytest.mark.parametrize(
    "fields",
    [
        {"optionalDependencies": {"absent": "1"}},
        {"dependencies": {"absent": "1"}, "optionalDependencies": {"absent": "1"}},
        {"peerDependencies": {"absent": "1"}},
        {
            "peerDependencies": {"absent": "1"},
            "peerDependenciesMeta": {"absent": {"optional": True}},
        },
        {"devDependencies": {"absent": "1"}},
    ],
)
def test_edges_that_may_be_absent_keep_the_inventory(
    tmp_path: Path,
    fields: dict[str, object],
) -> None:
    """Optional, peer and a dependency's own dev edges need not be installed.

    Args:
        tmp_path: Temporary directory.
        fields: Manifest fields of the installed package.
    """
    project = _package(tmp_path, dependencies={"a": "1"})
    _package(project / "node_modules" / "a", name="a", **fields)

    assert_that([p.name for p in _collect(project)]).is_equal_to(["a"])


@pytest.mark.parametrize(
    ("root_key", "ignore_dev", "complete"),
    [
        ("devDependencies", True, True),
        ("devDependencies", False, False),
        ("dependencies", True, False),
    ],
)
def test_missing_edge_follows_dev_policy(
    tmp_path: Path,
    root_key: str,
    ignore_dev: bool,
    complete: bool,
) -> None:
    """A broken subtree matters only when the policy evaluates it.

    Args:
        tmp_path: Temporary directory.
        root_key: Root field declaring the parent.
        ignore_dev: Whether the policy ignores development dependencies.
        complete: Whether the inventory should be collected.
    """
    project = _package(tmp_path, **{root_key: {"a": "1"}})
    _package(project / "node_modules" / "a", dependencies={"gone": "1"})

    if complete:
        assert_that(_collect(project, ignore_dev=ignore_dev)).is_length(1)
    else:
        with pytest.raises(LicenseCollectionError, match="a -> gone"):
            _collect(project, ignore_dev=ignore_dev)


def test_missing_edge_reached_by_dev_and_production_is_incomplete(
    tmp_path: Path,
) -> None:
    """Production classification wins before missing edges are judged.

    Args:
        tmp_path: Temporary directory.
    """
    project = _package(tmp_path, dependencies={"a": "1"}, devDependencies={"b": "1"})
    _package(project / "node_modules" / "a", dependencies={"b": "1"})
    _package(project / "node_modules" / "b", dependencies={"gone": "1"})

    with pytest.raises(LicenseCollectionError, match="b -> gone"):
        _collect(project)


def test_fixture_manifests_inside_a_package_are_not_inventoried(
    tmp_path: Path,
) -> None:
    """A named test fixture is package content, not an installed package.

    Args:
        tmp_path: Temporary directory.
    """
    project = _package(tmp_path, dependencies={"a": "1"})
    installed = _package(project / "node_modules" / "a", name="a")
    for fixture in ("test/fixture", "test/resolver/node_modules/fake", "sub"):
        _package(installed / fixture, name="fixture", license="GPL-3.0-only")

    assert_that([p.name for p in _collect(project)]).is_equal_to(["a"])


@pytest.mark.parametrize(
    ("dependency", "expected"),
    [("linked", "linked,1.0.0,GPL-3.0-only,npm,denied"), ("gone", "a -> gone")],
)
def test_licenses_check_fails_on_linked_or_missing_dependency(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dependency: str,
    expected: str,
) -> None:
    """``licenses --check`` no longer passes either silent omission.

    Args:
        tmp_path: Temporary directory.
        monkeypatch: Fixture for changing the working directory.
        dependency: Whether to add a denied link or a missing edge.
        expected: Text the report must contain.
    """
    project = _package(tmp_path / "app", dependencies={"a": "1"})
    installed = _package(project / "node_modules" / "a", name="a")
    if dependency == "gone":
        _package(installed, name="a", dependencies={"gone": "1"})
    else:
        lib = _package(tmp_path / "lib", name="linked", license="GPL-3.0-only")
        _link(project / "node_modules" / "linked", lib)
    monkeypatch.chdir(project)

    result = CliRunner().invoke(
        licenses_command,
        ["--lang", "npm", "--check", "--format", "csv"],
    )

    assert_that(result.exit_code).is_equal_to(1)
    assert_that(result.output).contains(expected)


def _install(project: Path, name: str, *, layout: str, **fields: object) -> Path:
    """Install a root-level package in a hoisted or isolated layout.

    Args:
        project: Project directory.
        name: Package name.
        layout: ``hoisted``, or the store directory of an isolated install.
        **fields: Manifest fields.

    Returns:
        Path: The package's real directory.
    """
    location = project / "node_modules" / name
    if layout == "hoisted":
        return _package(location, name=name, **fields)
    target = _package(
        project / "node_modules" / layout / f"{name}@1" / "node_modules" / name,
        name=name,
        **fields,
    )
    _link(location, target)
    return target


@pytest.mark.parametrize("layout", ["hoisted", ".bun", ".pnpm", ".store"])
def test_installed_root_peer_is_a_production_dependency(
    tmp_path: Path,
    layout: str,
) -> None:
    """A root peer a dev tool also requires is not dropped as development.

    Args:
        tmp_path: Temporary directory.
        layout: Install layout.
    """
    project = _package(
        tmp_path,
        peerDependencies={"peer": "1"},
        devDependencies={"peer": "1", "tool": "1"},
    )
    _install(project, "peer", layout=layout, license="GPL-3.0-only")
    _install(project, "tool", layout=layout, peerDependencies={"peer": "1"})

    packages = _collect(project, ignore_dev=False)

    assert_that([(p.name, p.license_id, p.is_dev) for p in packages]).is_equal_to(
        [("peer", "GPL-3.0-only", False), ("tool", "MIT", True)],
    )


@pytest.mark.parametrize("layout", ["hoisted", ".bun"])
def test_installed_root_peer_requires_its_dependencies(
    tmp_path: Path,
    layout: str,
) -> None:
    """A missing required child of an installed root peer is not passed over.

    Args:
        tmp_path: Temporary directory.
        layout: Install layout.
    """
    project = _package(tmp_path, peerDependencies={"peer": "1"})
    _install(project, "peer", layout=layout, dependencies={"gone": "1"})

    with pytest.raises(LicenseCollectionError, match="peer -> gone"):
        _collect(project)


@pytest.mark.parametrize("optional", [True, False])
def test_uninstalled_root_peer_keeps_the_inventory(
    tmp_path: Path,
    optional: bool,
) -> None:
    """A root peer that is not installed does not fail the collection.

    Args:
        tmp_path: Temporary directory.
        optional: Whether the peer is marked optional.
    """
    project = _package(
        tmp_path,
        peerDependencies={"absent": "1"},
        peerDependenciesMeta={"absent": {"optional": optional}},
    )

    assert_that(_collect(project)).is_empty()


@pytest.mark.parametrize(
    "target",
    ["node_modules/.local/linked", ".local/linked", "node_modules/a/test/linked"],
)
def test_undeclared_link_to_an_unlisted_directory_is_inventoried(
    tmp_path: Path,
    target: str,
) -> None:
    """A link is followed even when its target is not an install location.

    Args:
        tmp_path: Temporary directory.
        target: Link target, relative to the project.
    """
    project = _package(tmp_path, dependencies={"a": "1"})
    _package(project / "node_modules" / "a", name="a")
    lib = _package(
        project / target,
        name="linked",
        license="GPL-3.0-only",
        dependencies={"deep": "1"},
    )
    _package(project / "node_modules" / "deep", name="deep")
    _link(project / "node_modules" / "linked", lib)

    packages = _collect(project)

    assert_that([(p.name, p.license_id) for p in packages]).is_equal_to(
        [("a", "MIT"), ("deep", "MIT"), ("linked", "GPL-3.0-only")],
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"dependencies": ["gone"]},
        {"dependencies": "gone"},
        {"dependencies": {"gone": 1}},
        {"optionalDependencies": ["gone"]},
        {"peerDependencies": ["gone"]},
        {"bundleDependencies": {"gone": "1"}},
        {"bundledDependencies": [1]},
    ],
)
@pytest.mark.parametrize("location", ["installed", "linked"])
def test_malformed_dependency_field_is_an_invalid_manifest(
    tmp_path: Path,
    fields: dict[str, object],
    location: str,
) -> None:
    """A field that cannot be read cannot silently drop its children.

    Args:
        tmp_path: Temporary directory.
        fields: Malformed manifest fields.
        location: Where the declaring package lives.
    """
    project = _package(tmp_path / "app", dependencies={"a": "1"})
    directory = project / "node_modules" / "a"
    if location == "linked":
        _link(directory, _package(tmp_path / "a", **fields))
    else:
        _package(directory, **fields)

    with pytest.raises(LicenseCollectionError) as caught:
        _collect(project)

    assert_that(caught.value.reason).contains(next(iter(fields)))


@pytest.mark.parametrize(
    "fields",
    [
        {"dependencies": []},
        {"dependencies": None},
        {"bundleDependencies": True},
        {"bundledDependencies": False},
        {"bundleDependencies": None},
        {"bundledDependencies": None},
    ],
)
def test_harmless_dependency_field_forms_are_accepted(
    tmp_path: Path,
    fields: dict[str, object],
) -> None:
    """Forms that name no extra package do not fail the collection.

    Args:
        tmp_path: Temporary directory.
        fields: Manifest fields of the installed package.
    """
    project = _package(tmp_path, dependencies={"a": "1"})
    _package(project / "node_modules" / "a", name="a", **fields)

    assert_that([p.name for p in _collect(project)]).is_equal_to(["a"])


@pytest.mark.parametrize(
    "name",
    [
        "../fixture",
        "a/../../fixture",
        "..",
        ".",
        "",
        "/abs",
        "trailing/",
        "a//b",
        "a/b",
        "a\\b",
        "@scope/..",
        "@scope/name/extra",
        "../x",
        ".hidden",
        "_private",
        "@scope/.hidden",
        "@scope/@name",
        "bad name",
        "tab\tname",
        "trailing\n",
        "D:foo",
        "a..b",
    ],
)
@pytest.mark.parametrize(
    "key",
    ["dependencies", "peerDependencies", "bundleDependencies"],
)
def test_dependency_name_cannot_traverse_the_tree(
    tmp_path: Path,
    name: str,
    key: str,
) -> None:
    """A dependency key never resolves outside an install location.

    Args:
        tmp_path: Temporary directory.
        name: Invalid dependency name.
        key: Manifest field of the installed package.
    """
    project = _package(tmp_path, dependencies={"a": "1"})
    value: object = [name] if key == "bundleDependencies" else {name: "1"}
    _package(project / "node_modules" / "a", **{key: value})
    _package(project / "fixture", name="fixture", license="GPL-3.0-only")

    with pytest.raises(LicenseCollectionError, match=f"{key} contains an invalid"):
        _collect(project)


@pytest.mark.parametrize(
    "key",
    ["dependencies", "peerDependencies", "optionalDependencies"],
)
def test_root_dependency_name_cannot_traverse_the_tree(
    tmp_path: Path,
    key: str,
) -> None:
    """Root dependency keys are validated like installed ones.

    Args:
        tmp_path: Temporary directory.
        key: Root manifest field.
    """
    project = _package(tmp_path, **{key: {"../fixture": "1"}})
    _package(project / "fixture", name="fixture", license="GPL-3.0-only")

    with pytest.raises(LicenseCollectionError, match=f"{key} contains an invalid"):
        _collect(project)


def test_manifests_in_an_unrecognized_store_are_not_inventoried(
    tmp_path: Path,
) -> None:
    """A cache directory shaped like a store does not hold installed packages.

    Args:
        tmp_path: Temporary directory.
    """
    project = _package(tmp_path, dependencies={"a": "1"})
    _package(project / "node_modules" / "a", name="a")
    _package(
        project / "node_modules" / ".cache" / "test" / "node_modules" / "fake",
        name="fake",
        license="GPL-3.0-only",
    )

    assert_that([p.name for p in _collect(project)]).is_equal_to(["a"])


@pytest.mark.parametrize(
    "name",
    ["JSONStream", "lodash._getnative", "a~b", "@Scope/_private"],
)
def test_legacy_dependency_name_is_accepted(tmp_path: Path, name: str) -> None:
    """Names old packages were published under still resolve.

    Args:
        tmp_path: Temporary directory.
        name: Legacy dependency name.
    """
    project = _package(tmp_path, dependencies={name: "1"})
    _package(project / "node_modules" / name, name=name)

    assert_that([p.name for p in _collect(project)]).is_equal_to([name])


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"dependencies": {"gone": "1"}}, "lib -> gone"),
        ({"dependencies": ["gone"]}, "dependencies must be a JSON object"),
    ],
)
@pytest.mark.parametrize("name", ["lib", "@scope/lib", "@my-node_modules/lib"])
@pytest.mark.parametrize(
    "location",
    [
        "real",
        "a/node_modules/lib",
        ".bun/lib@1/node_modules/lib",
        ".pnpm/lib@1/node_modules/lib",
        ".store/lib@1/node_modules/lib",
    ],
)
def test_undeclared_root_link_to_an_installed_package_is_validated(
    tmp_path: Path,
    location: str,
    name: str,
    fields: dict[str, object],
    expected: str,
) -> None:
    """A package only a root link reaches cannot hide a broken dependency map.

    Args:
        tmp_path: Temporary directory.
        location: Link target below ``node_modules``.
        name: Name of the root link.
        fields: Broken manifest fields of the target.
        expected: Text the failure must give.
    """
    project = _package(tmp_path, dependencies={"a": "1"})
    _package(project / "node_modules" / "a", name="a")
    target = _package(project / "node_modules" / location, **fields)
    _link(project / "node_modules" / name, target)

    with pytest.raises(LicenseCollectionError) as caught:
        _collect(project)

    assert_that(caught.value.reason).contains(expected.replace("lib", name))
