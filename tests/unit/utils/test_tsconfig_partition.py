"""Unit tests for partition_files, has_explicit_scoping, and create_temp_tsconfig."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

from lintro.utils.tsconfig import (
    TsconfigInfo,
    create_temp_tsconfig,
    has_explicit_scoping,
    partition_files,
    remove_temp_tsconfig,
)
from tests.unit.utils.tsconfig_helpers import write_tsconfig

# =============================================================================
# Tests for partition_files
# =============================================================================


def test_partition_deepest_wins(tmp_path: Path) -> None:
    """Files go to deepest tsconfig whose project_dir contains them."""
    parent_info = TsconfigInfo(
        path=(tmp_path / "tsconfig.json").resolve(),
        project_dir=tmp_path.resolve(),
    )
    child_info = TsconfigInfo(
        path=(tmp_path / "packages" / "api" / "tsconfig.json").resolve(),
        project_dir=(tmp_path / "packages" / "api").resolve(),
    )
    # deepest-first order
    tsconfigs = [child_info, parent_info]

    child_file = str((tmp_path / "packages" / "api" / "src" / "index.ts").resolve())
    root_file = str((tmp_path / "utils.ts").resolve())
    files = [child_file, root_file]

    result = partition_files(files, tsconfigs)

    child_partition = next(
        (files for info, files in result if info is child_info),
        [],
    )
    assert_that(child_partition).contains(child_file)
    assert_that(child_partition).does_not_contain(root_file)

    parent_partition = next(
        (files for info, files in result if info is parent_info),
        [],
    )
    assert_that(parent_partition).contains(root_file)
    assert_that(parent_partition).does_not_contain(child_file)


def test_partition_fallback_group(tmp_path: Path) -> None:
    """Files not under any tsconfig go to the None fallback group."""
    child_info = TsconfigInfo(
        path=(tmp_path / "packages" / "api" / "tsconfig.json").resolve(),
        project_dir=(tmp_path / "packages" / "api").resolve(),
    )
    tsconfigs = [child_info]

    orphan_file = str((tmp_path / "scripts" / "deploy.ts").resolve())
    result = partition_files([orphan_file], tsconfigs)

    fallback = next(
        (files for info, files in result if info is None),
        [],
    )
    assert_that(fallback).contains(orphan_file)


def test_partition_empty_sub_project(tmp_path: Path) -> None:
    """Sub-project with no matching files gets an empty list."""
    info = TsconfigInfo(
        path=(tmp_path / "packages" / "api" / "tsconfig.json").resolve(),
        project_dir=(tmp_path / "packages" / "api").resolve(),
    )
    tsconfigs = [info]

    file_elsewhere = str((tmp_path / "other" / "app.ts").resolve())
    result = partition_files([file_elsewhere], tsconfigs)

    api_partition = next(
        (files for i, files in result if i is info),
        [],
    )
    assert_that(api_partition).is_empty()


def test_partition_resolves_symlinked_file_paths(tmp_path: Path) -> None:
    """A file reached through a symlinked directory still finds its tsconfig.

    Discovery resolves project directories, so the input path must be
    resolved too (macOS ``/var`` is a symlink to ``/private/var``).

    Args:
        tmp_path: Pytest temporary directory.
    """
    real_root = tmp_path / "real"
    (real_root / "src").mkdir(parents=True)
    (real_root / "src" / "index.ts").write_text("export {};\n")
    link_root = tmp_path / "link"
    link_root.symlink_to(real_root, target_is_directory=True)
    info = TsconfigInfo(
        path=(real_root / "tsconfig.json").resolve(),
        project_dir=real_root.resolve(),
    )
    linked_file = str(link_root / "src" / "index.ts")

    result = partition_files([linked_file], [info])

    assert_that(result).is_equal_to([(info, [linked_file])])


# =============================================================================
# Tests for has_explicit_scoping
# =============================================================================


def test_partition_keeps_a_link_and_its_target_separate(tmp_path: Path) -> None:
    """A root link and its nested target each keep their own files.

    Both resolve to ``pkg/tsconfig.json``; keying partitions by that file
    merged them and lost one project's files.
    """
    root = tmp_path.resolve()
    target = write_tsconfig(root / "pkg" / "tsconfig.json", {})
    link = root / "tsconfig.json"
    link.symlink_to(Path("pkg") / "tsconfig.json")
    nested = TsconfigInfo(path=target, project_dir=root / "pkg", source_path=target)
    top = TsconfigInfo(path=target, project_dir=root, source_path=link)
    ok = str(root / "ok.js")
    bad = str(root / "pkg" / "bad.js")

    result = partition_files([ok, bad], [nested, top])

    assert_that(result).is_equal_to([(nested, [bad]), (top, [ok])])


def test_has_explicit_scoping_with_include() -> None:
    """Returns True when include is non-empty."""
    info = TsconfigInfo(
        path=Path("/fake/tsconfig.json"),
        project_dir=Path("/fake"),
        include_patterns=["src/**/*.ts"],
    )
    assert_that(has_explicit_scoping(info)).is_true()


def test_has_explicit_scoping_with_files() -> None:
    """Returns True when files is non-empty."""
    info = TsconfigInfo(
        path=Path("/fake/tsconfig.json"),
        project_dir=Path("/fake"),
        files_list=["index.ts"],
    )
    assert_that(has_explicit_scoping(info)).is_true()


def test_has_explicit_scoping_with_exclude() -> None:
    """Returns True when exclude is non-empty (clearing it would lose scoping)."""
    info = TsconfigInfo(
        path=Path("/fake/tsconfig.json"),
        project_dir=Path("/fake"),
        exclude_patterns=["vitest.config.ts"],
    )
    assert_that(has_explicit_scoping(info)).is_true()


def test_has_explicit_scoping_with_neither() -> None:
    """Returns False when include, files, and exclude are all empty."""
    info = TsconfigInfo(
        path=Path("/fake/tsconfig.json"),
        project_dir=Path("/fake"),
    )
    assert_that(has_explicit_scoping(info)).is_false()


def test_has_explicit_scoping_with_unresolved_extends() -> None:
    """Returns True when an unresolved ``extends`` target may set the scope."""
    info = TsconfigInfo(
        path=Path("/fake/tsconfig.json"),
        project_dir=Path("/fake"),
        unresolved_extends=True,
    )
    assert_that(has_explicit_scoping(info)).is_true()


def test_has_explicit_scoping_with_both() -> None:
    """Returns True when both include and files are set."""
    info = TsconfigInfo(
        path=Path("/fake/tsconfig.json"),
        project_dir=Path("/fake"),
        include_patterns=["src/**/*.ts"],
        files_list=["globals.d.ts"],
    )
    assert_that(has_explicit_scoping(info)).is_true()


# =============================================================================
# Tests for create_temp_tsconfig
# =============================================================================


def test_create_temp_tsconfig_extends_base(tmp_path: Path) -> None:
    """Temp tsconfig extends the base config."""
    base = write_tsconfig(
        tmp_path / "tsconfig.json",
        {"compilerOptions": {"strict": True}},
    )
    temp = create_temp_tsconfig(base, ["src/app.ts"], tmp_path)
    try:
        content = json.loads(temp.read_text(encoding="utf-8"))
        assert_that(content["extends"]).is_equal_to(str(base.resolve()))
    finally:
        temp.unlink(missing_ok=True)


def test_create_temp_tsconfig_includes_files(tmp_path: Path) -> None:
    """Temp tsconfig includes only the specified files."""
    base = write_tsconfig(
        tmp_path / "tsconfig.json",
        {"compilerOptions": {"strict": True}},
    )
    temp = create_temp_tsconfig(base, ["src/a.ts", "src/b.ts"], tmp_path)
    try:
        content = json.loads(temp.read_text(encoding="utf-8"))
        assert_that(content["include"]).is_length(2)
    finally:
        temp.unlink(missing_ok=True)


def test_create_temp_tsconfig_sets_no_emit(tmp_path: Path) -> None:
    """Temp tsconfig always sets noEmit: true."""
    base = write_tsconfig(
        tmp_path / "tsconfig.json",
        {"compilerOptions": {}},
    )
    temp = create_temp_tsconfig(base, ["app.ts"], tmp_path)
    try:
        content = json.loads(temp.read_text(encoding="utf-8"))
        assert_that(content["compilerOptions"]["noEmit"]).is_true()
    finally:
        temp.unlink(missing_ok=True)


def test_create_temp_tsconfig_preserves_type_roots(tmp_path: Path) -> None:
    """Temp tsconfig preserves typeRoots from base config."""
    type_root = str(tmp_path / "custom-types")
    base = write_tsconfig(
        tmp_path / "tsconfig.json",
        {"compilerOptions": {"typeRoots": [type_root]}},
    )
    temp = create_temp_tsconfig(base, ["app.ts"], tmp_path)
    try:
        content = json.loads(temp.read_text(encoding="utf-8"))
        assert_that(content["compilerOptions"]["typeRoots"]).is_not_empty()
    finally:
        temp.unlink(missing_ok=True)


def test_create_temp_tsconfig_custom_prefix(tmp_path: Path) -> None:
    """Custom prefix is used in the temp filename."""
    base = write_tsconfig(
        tmp_path / "tsconfig.json",
        {"compilerOptions": {}},
    )
    temp = create_temp_tsconfig(
        base,
        ["app.ts"],
        tmp_path,
        prefix=".lintro-vue-tsc-",
        tool_label="vue-tsc",
    )
    try:
        assert_that(temp.name).starts_with(".lintro-vue-tsc-")
    finally:
        temp.unlink(missing_ok=True)


def test_create_temp_tsconfig_exact_files_replaces_inherited_selection(
    tmp_path: Path,
) -> None:
    """Exact files become the root list and clear any inherited ``include``."""
    base = write_tsconfig(
        tmp_path / "tsconfig.json",
        {"include": ["**/*.js"], "files": ["ok.js", "plain/bad.js"]},
    )
    temp = create_temp_tsconfig(base, ["ok.js"], tmp_path, exact_files=True)
    try:
        content = json.loads(temp.read_text(encoding="utf-8"))
        assert_that(content["files"]).is_equal_to(
            [str((tmp_path / "ok.js").resolve())],
        )
        assert_that(content["include"]).is_equal_to([])
    finally:
        remove_temp_tsconfig(temp)


@pytest.mark.parametrize(
    "compiler_options",
    [
        {"incremental": True},
        {"composite": True},
        {"incremental": False},
        {},
    ],
    ids=["incremental", "composite", "incremental-off", "default"],
)
def test_create_temp_tsconfig_always_keeps_build_info_private(
    tmp_path: Path,
    compiler_options: dict[str, Any],
) -> None:
    """Every temp config points build info at its own private file.

    tsc writes nothing there unless the chain turns build info on, so the
    path is set without guessing, and ``incremental`` is never forced.

    Args:
        tmp_path: Pytest temporary directory.
        compiler_options: Options of the base tsconfig.
    """
    base = write_tsconfig(
        tmp_path / "tsconfig.json",
        {"compilerOptions": compiler_options},
    )
    temp = create_temp_tsconfig(base, ["src/app.ts"], tmp_path)
    try:
        options = json.loads(temp.read_text(encoding="utf-8"))["compilerOptions"]
        assert_that(options).does_not_contain_key("incremental")
        assert_that(options["tsBuildInfoFile"]).is_equal_to(
            str(temp.with_suffix(".tsbuildinfo")),
        )
    finally:
        remove_temp_tsconfig(temp)


def test_create_temp_tsconfig_extends_a_symlinked_base_through_the_link(
    tmp_path: Path,
) -> None:
    """A symlinked base is extended as the link and the temp file sits beside it.

    tsc then resolves the base's own relative ``extends`` from the link's
    directory, as it does when given the link.

    Args:
        tmp_path: Pytest temporary directory.
    """
    write_tsconfig(tmp_path / "settings" / "common.json", {"extends": "./base.json"})
    link = tmp_path / "tsconfig.json"
    link.symlink_to(Path("settings") / "common.json")
    temp = create_temp_tsconfig(link, ["ok.js"], tmp_path)
    try:
        content = json.loads(temp.read_text(encoding="utf-8"))
        assert_that(content["extends"]).is_equal_to(str(link.absolute()))
        assert_that(temp.parent).is_equal_to(tmp_path.absolute())
    finally:
        remove_temp_tsconfig(temp)


def test_create_temp_tsconfig_guards_build_info_of_unresolved_extends(
    tmp_path: Path,
) -> None:
    """An ``extends`` lintro cannot resolve still gets private build info.

    The parent may enable ``incremental``. The temp config leaves
    ``incremental`` to the chain, so an inherited ``incremental: false``
    still holds.
    """
    base = write_tsconfig(
        tmp_path / "tsconfig.json",
        {"extends": "missing-config/base"},
    )
    temp = create_temp_tsconfig(base, ["src/app.ts"], tmp_path)
    try:
        options = json.loads(temp.read_text(encoding="utf-8"))["compilerOptions"]
        assert_that(options).does_not_contain_key("incremental")
        assert_that(options["tsBuildInfoFile"]).is_equal_to(
            str(temp.with_suffix(".tsbuildinfo")),
        )
    finally:
        remove_temp_tsconfig(temp)


@pytest.mark.parametrize("next_to_base", [True, False], ids=["local", "system-temp"])
def test_create_temp_tsconfig_expands_config_dir_in_type_roots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    next_to_base: bool,
) -> None:
    """``${configDir}`` in ``typeRoots`` becomes the base tsconfig's directory.

    It is never kept as a literal path segment under the project directory,
    wherever the temp config is written.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
        next_to_base: Whether the temp config fits next to the base.
    """
    base = write_tsconfig(
        tmp_path / "tsconfig.json",
        {"compilerOptions": {"typeRoots": ["${configDir}/types", "./local"]}},
    )
    if not next_to_base:
        real_mkstemp = tempfile.mkstemp

        def mkstemp(**kwargs: Any) -> tuple[int, str]:
            if "dir" in kwargs:
                raise OSError("read-only file system")
            return real_mkstemp(**kwargs)

        monkeypatch.setattr("lintro.utils.tsconfig.tempfile.mkstemp", mkstemp)

    temp = create_temp_tsconfig(base, ["src/app.ts"], tmp_path)
    try:
        options = json.loads(temp.read_text(encoding="utf-8"))["compilerOptions"]
        roots = options["typeRoots"]
        assert_that(roots).contains(
            str((tmp_path / "types").resolve()),
            str((tmp_path / "local").resolve()),
        )
        assert_that(" ".join(roots)).does_not_contain("${configDir}")
    finally:
        remove_temp_tsconfig(temp)


@pytest.mark.parametrize(
    "build_option",
    ["incremental", "composite"],
)
def test_create_temp_tsconfig_guards_build_info_behind_package_exports(
    tmp_path: Path,
    build_option: str,
) -> None:
    """A package ``exports`` target that turns on build info is guarded.

    The package also ships a physical ``base.json`` without build info. tsc
    reads the ``exports`` target instead, so the temp config must not trust
    ``base.json`` and must point build info at its own private file.

    Args:
        tmp_path: Pytest temporary directory.
        build_option: Option the ``exports`` target turns on.
    """
    package = tmp_path / "node_modules" / "my-config"
    write_tsconfig(
        package / "package.json",
        {"name": "my-config", "exports": {"./base": "./settings.json"}},
    )
    write_tsconfig(
        package / "settings.json",
        {"compilerOptions": {build_option: True}},
    )
    write_tsconfig(package / "base.json", {"compilerOptions": {}})
    base = write_tsconfig(
        tmp_path / "tsconfig.json",
        {
            "extends": "my-config/base",
            "compilerOptions": {"tsBuildInfoFile": "owned.tsbuildinfo"},
        },
    )
    temp = create_temp_tsconfig(base, ["ok.js"], tmp_path)
    try:
        options = json.loads(temp.read_text(encoding="utf-8"))["compilerOptions"]
        assert_that(options).does_not_contain_key("incremental")
        assert_that(options["tsBuildInfoFile"]).is_equal_to(
            str(temp.with_suffix(".tsbuildinfo")),
        )
    finally:
        remove_temp_tsconfig(temp)


def test_create_temp_tsconfig_guards_build_info_of_any_package_extends(
    tmp_path: Path,
) -> None:
    """Options read through an npm package do not rule out build info.

    Node resolution can pick a different file than lintro's resolver, so a
    package ``extends`` gets private build info even when the file lintro
    reads turns neither ``incremental`` nor ``composite`` on.

    Args:
        tmp_path: Pytest temporary directory.
    """
    write_tsconfig(
        tmp_path / "node_modules" / "my-config" / "base.json",
        {"compilerOptions": {}},
    )
    base = write_tsconfig(
        tmp_path / "tsconfig.json",
        {"extends": "my-config/base"},
    )
    temp = create_temp_tsconfig(base, ["src/app.ts"], tmp_path)
    try:
        options = json.loads(temp.read_text(encoding="utf-8"))["compilerOptions"]
        assert_that(options).does_not_contain_key("incremental")
        assert_that(options["tsBuildInfoFile"]).is_equal_to(
            str(temp.with_suffix(".tsbuildinfo")),
        )
    finally:
        remove_temp_tsconfig(temp)


def test_remove_temp_tsconfig_deletes_only_its_own_files(tmp_path: Path) -> None:
    """Cleanup removes the temp config and its build info, not user caches."""
    base = write_tsconfig(
        tmp_path / "tsconfig.json",
        {"compilerOptions": {"incremental": True}},
    )
    user_cache = tmp_path / "tsconfig.tsbuildinfo"
    user_cache.write_text("{}", encoding="utf-8")
    temp = create_temp_tsconfig(base, ["src/app.ts"], tmp_path)
    temp.with_suffix(".tsbuildinfo").write_text("{}", encoding="utf-8")

    remove_temp_tsconfig(temp)

    assert_that(temp.exists()).is_false()
    assert_that(temp.with_suffix(".tsbuildinfo").exists()).is_false()
    assert_that(user_cache.exists()).is_true()
