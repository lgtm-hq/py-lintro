"""Unit tests for discover_tsconfigs."""

from __future__ import annotations

from pathlib import Path

from assertpy import assert_that

from lintro.utils.tsconfig import discover_tsconfigs, partition_files
from tests.unit.utils.tsconfig_helpers import write_tsconfig


def test_discover_single_tsconfig(tmp_path: Path) -> None:
    """Single tsconfig at root returns one result."""
    write_tsconfig(
        tmp_path / "tsconfig.json",
        {"include": ["src/**/*.ts"]},
    )
    result = discover_tsconfigs(tmp_path)
    assert_that(result).is_length(1)
    assert_that(result[0].path).is_equal_to((tmp_path / "tsconfig.json").resolve())


def test_discover_with_references(tmp_path: Path) -> None:
    """Root tsconfig with references discovers sub-projects."""
    write_tsconfig(
        tmp_path / "packages" / "api" / "tsconfig.json",
        {"include": ["src/**/*.ts"], "compilerOptions": {"composite": True}},
    )
    write_tsconfig(
        tmp_path / "packages" / "web" / "tsconfig.json",
        {"include": ["src/**/*.ts"], "compilerOptions": {"composite": True}},
    )
    write_tsconfig(
        tmp_path / "tsconfig.json",
        {
            "references": [
                {"path": "./packages/api"},
                {"path": "./packages/web"},
            ],
        },
    )
    result = discover_tsconfigs(tmp_path)
    # Should find root + 2 sub-projects = 3
    assert_that(result).is_length(3)
    project_dirs = {str(info.project_dir) for info in result}
    assert_that(project_dirs).contains(str((tmp_path / "packages" / "api").resolve()))
    assert_that(project_dirs).contains(str((tmp_path / "packages" / "web").resolve()))


def test_discover_no_root_tsconfig(tmp_path: Path) -> None:
    """Tsconfigs only in subdirs are found via tree walk."""
    write_tsconfig(
        tmp_path / "packages" / "api" / "tsconfig.json",
        {"include": ["src/**/*.ts"]},
    )
    write_tsconfig(
        tmp_path / "packages" / "web" / "tsconfig.json",
        {"include": ["src/**/*.ts"]},
    )
    result = discover_tsconfigs(tmp_path)
    assert_that(result).is_length(2)


def test_discover_skips_node_modules(tmp_path: Path) -> None:
    """Tsconfigs inside node_modules are not discovered."""
    write_tsconfig(
        tmp_path / "tsconfig.json",
        {"include": ["src/**/*.ts"]},
    )
    write_tsconfig(
        tmp_path / "node_modules" / "some-lib" / "tsconfig.json",
        {"include": ["lib/**/*.ts"]},
    )
    result = discover_tsconfigs(tmp_path)
    assert_that(result).is_length(1)


def test_discover_filters_non_checking_configs(tmp_path: Path) -> None:
    """tsconfig.build.json excluded unless found via references."""
    write_tsconfig(
        tmp_path / "tsconfig.json",
        {"include": ["src/**/*.ts"]},
    )
    write_tsconfig(
        tmp_path / "tsconfig.build.json",
        {"include": ["src/**/*.ts"], "compilerOptions": {"outDir": "dist"}},
    )
    result = discover_tsconfigs(tmp_path)
    # Only tsconfig.json, not tsconfig.build.json
    assert_that(result).is_length(1)
    assert_that(result[0].path.name).is_equal_to("tsconfig.json")


def test_discover_includes_referenced_non_checking_config(tmp_path: Path) -> None:
    """tsconfig.node.json IS included when found via references."""
    write_tsconfig(
        tmp_path / "tsconfig.node.json",
        {"include": ["vite.config.ts"]},
    )
    write_tsconfig(
        tmp_path / "tsconfig.json",
        {"references": [{"path": "./tsconfig.node.json"}]},
    )
    result = discover_tsconfigs(tmp_path)
    names = {info.path.name for info in result}
    assert_that(names).contains("tsconfig.node.json")


def test_discover_deduplicates(tmp_path: Path) -> None:
    """Config found by both references and walk is not duplicated."""
    write_tsconfig(
        tmp_path / "packages" / "api" / "tsconfig.json",
        {"include": ["src/**/*.ts"]},
    )
    write_tsconfig(
        tmp_path / "tsconfig.json",
        {"references": [{"path": "./packages/api"}]},
    )
    result = discover_tsconfigs(tmp_path)
    paths = [str(info.path) for info in result]
    # Should have root + packages/api, no duplicates
    assert_that(len(paths)).is_equal_to(len(set(paths)))


def test_discover_circular_references(tmp_path: Path) -> None:
    """Circular references don't cause infinite loop."""
    write_tsconfig(
        tmp_path / "a" / "tsconfig.json",
        {"references": [{"path": "../b"}]},
    )
    write_tsconfig(
        tmp_path / "b" / "tsconfig.json",
        {"references": [{"path": "../a"}]},
    )
    write_tsconfig(
        tmp_path / "tsconfig.json",
        {"references": [{"path": "./a"}]},
    )
    # Should complete without hanging
    result = discover_tsconfigs(tmp_path)
    assert_that(result).is_not_empty()


def test_discover_keeps_a_root_link_and_its_nested_target(tmp_path: Path) -> None:
    """A root link to a nested tsconfig and that tsconfig are two projects.

    tsc reads ``tsconfig.json -> pkg/tsconfig.json`` from the root and the
    target from ``pkg``, so discovery keeps both, each with its directory.
    """
    write_tsconfig(tmp_path / "pkg" / "tsconfig.json", {"include": ["*.js"]})
    (tmp_path / "tsconfig.json").symlink_to(Path("pkg") / "tsconfig.json")

    result = discover_tsconfigs(tmp_path)

    root = tmp_path.resolve()
    assert_that([info.project_dir for info in result]).is_equal_to(
        [root / "pkg", root],
    )
    assert_that({info.path for info in result}).is_equal_to(
        {root / "pkg" / "tsconfig.json"},
    )


def test_discover_keeps_walked_link_when_references_are_followed(
    tmp_path: Path,
) -> None:
    """Following a walked link's references keeps the link's directory.

    ``plain/tsconfig.json`` links to ``plain/settings/common.json``. The
    reference pass restarted from the resolved target and replaced the
    link with a project rooted at ``plain/settings``.
    """
    write_tsconfig(
        tmp_path / "plain" / "settings" / "common.json",
        {"include": ["*.ts"]},
    )
    (tmp_path / "plain" / "tsconfig.json").symlink_to(
        Path("settings") / "common.json",
    )
    write_tsconfig(tmp_path / "other" / "tsconfig.json", {})

    result = discover_tsconfigs(tmp_path)

    root = tmp_path.resolve()
    assert_that(sorted(info.project_dir for info in result)).is_equal_to(
        [root / "other", root / "plain"],
    )


def test_discover_terminates_on_symlinked_directory_cycle(tmp_path: Path) -> None:
    """A reference through a directory link back to itself terminates.

    ``loop`` links to the root, so ``./loop``, ``./loop/loop`` and so on
    name the same tsconfig read from the same directory: one project.
    """
    write_tsconfig(tmp_path / "tsconfig.json", {"references": [{"path": "./loop"}]})
    (tmp_path / "loop").symlink_to(tmp_path, target_is_directory=True)

    result = discover_tsconfigs(tmp_path)

    assert_that([info.project_dir for info in result]).is_equal_to(
        [tmp_path.resolve()],
    )


def test_discover_terminates_on_extends_cycle_through_a_link(tmp_path: Path) -> None:
    """An ``extends`` cycle that passes through a symlinked config terminates."""
    write_tsconfig(
        tmp_path / "settings" / "common.json",
        {"extends": "./tsconfig.json"},
    )
    (tmp_path / "tsconfig.json").symlink_to(Path("settings") / "common.json")

    result = discover_tsconfigs(tmp_path)

    assert_that([info.project_dir for info in result]).is_equal_to(
        [tmp_path.resolve()],
    )


def test_discover_orders_a_linked_directory_by_its_resolved_depth(
    tmp_path: Path,
) -> None:
    """A project reached through a directory link sorts by where it resolves.

    ``lib`` links to ``packages/lib``. As written, ``lib`` and ``packages``
    are the same depth, but ``lib/tsconfig.json`` governs ``packages/lib``,
    so it comes first and keeps its files when partitioned.
    """
    root = tmp_path.resolve()
    write_tsconfig(
        root / "tsconfig.json",
        {"files": [], "references": [{"path": "./lib"}]},
    )
    write_tsconfig(root / "packages" / "tsconfig.json", {})
    write_tsconfig(root / "packages" / "lib" / "tsconfig.json", {"include": ["*.js"]})
    (root / "lib").symlink_to(Path("packages") / "lib", target_is_directory=True)
    bad = root / "packages" / "lib" / "bad.js"
    bad.write_text("const x = 1;\n", encoding="utf-8")

    result = discover_tsconfigs(root)
    owners = [
        info.project_dir
        for info, files in partition_files([str(bad)], result)
        if info is not None and files
    ]

    assert_that(result[0].project_dir).is_equal_to(root / "lib")
    assert_that(owners).is_equal_to([root / "lib"])
