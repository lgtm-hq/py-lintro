"""Unit tests for partition_files, has_explicit_scoping, and create_temp_tsconfig."""

from __future__ import annotations

import json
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
    ("compiler_options", "expect_build_info"),
    [
        ({"incremental": True}, True),
        ({"composite": True}, True),
        ({"incremental": False}, False),
        ({}, False),
    ],
    ids=["incremental", "composite", "incremental-off", "default"],
)
def test_create_temp_tsconfig_keeps_build_info_private(
    tmp_path: Path,
    compiler_options: dict[str, Any],
    expect_build_info: bool,
) -> None:
    """Incremental bases get a private ``tsBuildInfoFile`` next to the temp file."""
    base = write_tsconfig(
        tmp_path / "tsconfig.json",
        {"compilerOptions": compiler_options},
    )
    temp = create_temp_tsconfig(base, ["src/app.ts"], tmp_path)
    try:
        options = json.loads(temp.read_text(encoding="utf-8"))["compilerOptions"]
        if expect_build_info:
            assert_that(options["tsBuildInfoFile"]).is_equal_to(
                str(temp.with_suffix(".tsbuildinfo")),
            )
        else:
            assert_that(options).does_not_contain_key("tsBuildInfoFile")
    finally:
        remove_temp_tsconfig(temp)


@pytest.mark.parametrize(
    ("resolved_options", "expect_build_info"),
    [
        ({"incremental": True}, True),
        ({"composite": True}, True),
        ({}, False),
    ],
    ids=["incremental", "composite", "default"],
)
def test_create_temp_tsconfig_prefers_resolved_options(
    tmp_path: Path,
    resolved_options: dict[str, Any],
    expect_build_info: bool,
) -> None:
    """Tsc's resolved options decide the private build info over the resolver."""
    base = write_tsconfig(
        tmp_path / "tsconfig.json",
        {"compilerOptions": {"incremental": not expect_build_info}},
    )
    temp = create_temp_tsconfig(
        base,
        ["src/app.ts"],
        tmp_path,
        resolved_options=resolved_options,
    )
    try:
        options = json.loads(temp.read_text(encoding="utf-8"))["compilerOptions"]
        assert_that(options).does_not_contain_key("incremental")
        if expect_build_info:
            assert_that(options["tsBuildInfoFile"]).is_equal_to(
                str(temp.with_suffix(".tsbuildinfo")),
            )
        else:
            assert_that(options).does_not_contain_key("tsBuildInfoFile")
    finally:
        remove_temp_tsconfig(temp)


def test_create_temp_tsconfig_guards_build_info_of_unresolved_extends(
    tmp_path: Path,
) -> None:
    """An ``extends`` lintro cannot resolve still gets private build info.

    The parent may enable ``incremental``. tsc rejects ``tsBuildInfoFile``
    without it, so the temp config turns it on as well.
    """
    base = write_tsconfig(
        tmp_path / "tsconfig.json",
        {"extends": "missing-config/base"},
    )
    temp = create_temp_tsconfig(base, ["src/app.ts"], tmp_path)
    try:
        options = json.loads(temp.read_text(encoding="utf-8"))["compilerOptions"]
        assert_that(options["incremental"]).is_true()
        assert_that(options["tsBuildInfoFile"]).is_equal_to(
            str(temp.with_suffix(".tsbuildinfo")),
        )
    finally:
        remove_temp_tsconfig(temp)


def test_create_temp_tsconfig_without_files_keeps_base_scope(
    tmp_path: Path,
) -> None:
    """With no file list the temp config inherits the base's own scope.

    It sets no ``include``, ``files`` or ``exclude``, and carries the base's
    ``references`` with absolute paths, since ``extends`` drops them.

    Args:
        tmp_path: Pytest temporary directory.
    """
    write_tsconfig(
        tmp_path / "node_modules" / "my-config" / "base.json",
        {"include": ["src/**/*.ts"]},
    )
    base = write_tsconfig(
        tmp_path / "tsconfig.json",
        {
            "extends": "my-config/base",
            "references": [{"path": "./lib"}, {"prepend": True}],
        },
    )
    temp = create_temp_tsconfig(base, None, tmp_path)
    try:
        config = json.loads(temp.read_text(encoding="utf-8"))
        assert_that(temp.parent).is_equal_to(base.parent.resolve())
        assert_that(config).does_not_contain_key("include", "files", "exclude")
        assert_that(config["references"]).is_equal_to(
            [{"path": str((tmp_path / "lib").resolve())}, {"prepend": True}],
        )
        assert_that(config["compilerOptions"]["tsBuildInfoFile"]).is_equal_to(
            str(temp.with_suffix(".tsbuildinfo")),
        )
    finally:
        remove_temp_tsconfig(temp)


def test_create_temp_tsconfig_without_files_must_sit_next_to_base(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A scope-keeping temp config is not moved to the system temp directory.

    ``${configDir}`` and the default ``include`` would then name another
    directory, so creation fails instead.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    base = write_tsconfig(tmp_path / "tsconfig.json", {"extends": "my-config/base"})

    def read_only(**_kwargs: Any) -> tuple[int, str]:
        raise OSError("read-only file system")

    monkeypatch.setattr("lintro.utils.tsconfig.tempfile.mkstemp", read_only)

    with pytest.raises(OSError, match="read-only"):
        create_temp_tsconfig(base, None, tmp_path)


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
        assert_that(options["incremental"]).is_true()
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
        assert_that(options["incremental"]).is_true()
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
