"""Tests for the npm package.json version resolver (#3758)."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.tools.core.npm_package_version import (
    NPM_PACKAGE_JSON_SOURCE,
    locate_executable,
    package_json_source,
    package_json_stamp,
    package_json_version,
    resolve_npm_package_json,
    resolve_npm_package_version,
)
from lintro.tools.core.tool_registry import ManifestTool
from tests.unit.tools.core import vue_tsc_layouts as layouts

posix_only = pytest.mark.skipif(
    os.name == "nt",
    reason="builds POSIX symlinks and executable scripts",
)


def _vue_tsc_tool(
    *,
    version_source: str | None = NPM_PACKAGE_JSON_SOURCE,
) -> ManifestTool:
    """Build the vue_tsc manifest entry.

    Args:
        version_source: Declared version source.

    Returns:
        The manifest entry.
    """
    return ManifestTool(
        name="vue_tsc",
        version="3.4.1",
        min_version="3.2.4",
        install_type="npm",
        install_package="vue-tsc",
        install_bin="vue-tsc",
        version_command=("vue-tsc",),
        version_source=version_source,
    )


@posix_only
@pytest.mark.parametrize(
    "build",
    [
        layouts.local_symlink,
        layouts.bun_global,
        layouts.bun_windows_exe,
        layouts.npm_global,
        layouts.pnpm_shim,
        layouts.windows_cmd_shim,
        layouts.windows_ps1_shim,
    ],
    ids=[
        "local-symlink",
        "bun-global",
        "bun-windows-exe",
        "npm-global",
        "pnpm-shim-and-store",
        "windows-cmd-shim",
        "windows-ps1-shim",
    ],
)
def test_reads_vue_tsc_version_from_each_install_layout(
    tmp_path: Path,
    build: Callable[[Path], Path],
) -> None:
    """Every layout yields vue-tsc's own version, never TypeScript's."""
    executable = build(tmp_path)

    version = resolve_npm_package_version(executable, "vue-tsc")

    assert_that(version).is_equal_to(layouts.VUE_TSC_VERSION)


@posix_only
def test_wrong_package_name_is_not_read(tmp_path: Path) -> None:
    """An executable that belongs to another package yields no version."""
    entry = layouts.write_package(
        tmp_path / "node_modules" / "typescript",
        name="typescript",
        version=layouts.TYPESCRIPT_VERSION,
    )
    # The real vue-tsc sits beside it; the link does not point there.
    layouts.write_package(tmp_path / "node_modules" / "vue-tsc")
    link = tmp_path / "node_modules" / ".bin" / "vue-tsc"
    link.parent.mkdir(parents=True)
    link.symlink_to(os.path.relpath(entry, link.parent))

    assert_that(resolve_npm_package_version(link, "vue-tsc")).is_none()


@posix_only
@pytest.mark.parametrize(
    "package_json",
    [
        None,
        "{not json",
        json.dumps({"name": "vue-tsc"}),
        json.dumps({"name": "vue-tsc", "version": ""}),
        json.dumps({"name": "vue-tsc", "version": 3}),
        json.dumps(["vue-tsc", "3.3.14"]),
    ],
    ids=["missing", "malformed", "no-version", "empty", "non-string", "array"],
)
def test_unresolvable_metadata_gives_no_version(
    tmp_path: Path,
    package_json: str | None,
) -> None:
    """Missing or malformed metadata is None, never a guessed version."""
    executable = layouts.local_symlink(tmp_path)
    manifest = tmp_path / "node_modules" / "vue-tsc" / "package.json"
    if package_json is None:
        manifest.unlink()
    else:
        manifest.write_text(package_json, encoding="utf-8")

    assert_that(resolve_npm_package_version(executable, "vue-tsc")).is_none()


@posix_only
def test_ancestor_walk_stops_at_node_modules(tmp_path: Path) -> None:
    """A vue-tsc package.json above ``node_modules`` is not the package's."""
    (tmp_path / "package.json").write_text(
        json.dumps({"name": "vue-tsc", "version": "9.9.9"}),
        encoding="utf-8",
    )
    entry = tmp_path / "node_modules" / "loose" / "bin" / "vue-tsc.js"
    entry.parent.mkdir(parents=True)
    entry.write_text("#!/bin/sh\n", encoding="utf-8")

    assert_that(resolve_npm_package_json(entry, "vue-tsc")).is_none()


def test_broken_symlink_gives_no_version(tmp_path: Path) -> None:
    """A dangling executable is not followed anywhere."""
    link = tmp_path / "vue-tsc"
    link.symlink_to(tmp_path / "gone.js")

    assert_that(resolve_npm_package_version(link, "vue-tsc")).is_none()


@posix_only
def test_stamp_changes_when_package_json_is_replaced(tmp_path: Path) -> None:
    """An in-place upgrade changes the fingerprint the cache keys on."""
    executable = layouts.local_symlink(tmp_path)
    before = package_json_stamp(executable, "vue-tsc")
    manifest = tmp_path / "node_modules" / "vue-tsc" / "package.json"
    replacement = manifest.with_name("package.json.new")
    replacement.write_text(
        json.dumps({"name": "vue-tsc", "version": "3.4.1"}),
        encoding="utf-8",
    )
    os.utime(replacement, ns=(0, manifest.stat().st_mtime_ns))
    replacement.replace(manifest)

    after = package_json_stamp(executable, "vue-tsc")

    assert_that(before).is_not_empty()
    assert_that(after).is_not_empty().is_not_equal_to(before)


def test_stamp_is_empty_without_metadata(tmp_path: Path) -> None:
    """No package.json means no fingerprint, so a later install is noticed."""
    executable = tmp_path / "vue-tsc"
    executable.write_text("#!/bin/sh\n", encoding="utf-8")

    assert_that(package_json_stamp(executable, "vue-tsc")).is_empty()


@pytest.mark.parametrize(
    "command",
    [[], ["bunx", "vue-tsc@3.4.1"], ["npx", "--yes", "vue-tsc@3.4.1"]],
    ids=["empty", "bunx", "npx"],
)
def test_registry_runner_is_never_located(command: list[str]) -> None:
    """``bunx``/``npx`` are not installs; nothing is looked up or spawned."""
    looked_up: list[str] = []

    def which(name: str) -> str | None:
        looked_up.append(name)
        return f"/usr/bin/{name}"

    assert_that(locate_executable(command, which=which)).is_none()
    assert_that(looked_up).is_empty()


@posix_only
def test_package_json_version_follows_the_resolved_command(tmp_path: Path) -> None:
    """The manifest entry's package is read for the command's executable."""
    executable = layouts.local_symlink(tmp_path)

    version = package_json_version(_vue_tsc_tool(), [str(executable)])

    assert_that(version).is_equal_to(layouts.VUE_TSC_VERSION)


def test_entry_without_version_source_reads_nothing() -> None:
    """Only an entry that declares the source is read from package.json."""
    tool = _vue_tsc_tool(version_source=None)

    assert_that(package_json_source(tool)).is_none()
    assert_that(package_json_version(tool, ["/nowhere/vue-tsc"])).is_none()


@posix_only
def test_pnpm_shim_never_borrows_a_sibling_install(tmp_path: Path) -> None:
    """A shim whose store package lost its metadata yields no version.

    The project also holds a separate vue-tsc 3.4.1 in ``node_modules``; the
    shim does not launch it, so its version is not the shim's.
    """
    store = tmp_path / "node_modules" / ".pnpm" / "vue-tsc@3.0.0" / "node_modules"
    layouts.write_package(store / "vue-tsc", version="3.0.0")
    (store / "vue-tsc" / "package.json").unlink()
    layouts.write_package(tmp_path / "node_modules" / "vue-tsc", version="3.4.1")
    shim = tmp_path / "node_modules" / ".bin" / "vue-tsc"
    shim.parent.mkdir(parents=True)
    shim.write_text(
        "#!/bin/sh\n"
        'exec node "$basedir/../.pnpm/vue-tsc@3.0.0/node_modules/vue-tsc/bin/'
        'vue-tsc.js" "$@"\n',
        encoding="utf-8",
    )

    assert_that(resolve_npm_package_version(shim, "vue-tsc")).is_none()


@posix_only
def test_symlink_to_a_differently_named_package_is_not_read(
    tmp_path: Path,
) -> None:
    """A link into a workspace package named otherwise never borrows a sibling."""
    entry = layouts.write_package(
        tmp_path / "packages" / "type-tools",
        name="type-tools",
        version="9.0.0",
    )
    layouts.write_package(tmp_path / "node_modules" / "vue-tsc", version="3.4.1")
    link = tmp_path / "node_modules" / ".bin" / "vue-tsc"
    link.parent.mkdir(parents=True)
    link.symlink_to(os.path.relpath(entry, link.parent))

    assert_that(resolve_npm_package_version(link, "vue-tsc")).is_none()


@posix_only
@pytest.mark.parametrize(
    ("shim_name", "body"),
    [
        (
            "vue-tsc",
            '#!/bin/sh\n# exec node "$basedir/../old/bin/vue-tsc.js" "$@"\n'
            'exec node "$basedir/../vue-tsc/bin/vue-tsc.js" "$@"\n',
        ),
        (
            "vue-tsc.cmd",
            'REM "%_prog%" "%dp0%\\..\\old\\bin\\vue-tsc.js" %*\r\n'
            '"%_prog%"  "%dp0%\\..\\vue-tsc\\bin\\vue-tsc.js" %*\r\n',
        ),
        (
            "vue-tsc.cmd",
            ':: node "%~dp0\\..\\old\\bin\\vue-tsc.js" %*\r\n'
            'node  "%~dp0\\..\\vue-tsc\\bin\\vue-tsc.js" %*\r\n',
        ),
    ],
    ids=["sh-hash", "cmd-rem", "cmd-double-colon"],
)
def test_commented_out_entry_point_is_ignored(
    tmp_path: Path,
    shim_name: str,
    body: str,
) -> None:
    """Only a path on an active shim line is followed."""
    modules = tmp_path / "node_modules"
    layouts.write_package(modules / "old", version="9.9.9")
    layouts.write_package(modules / "vue-tsc")
    shim = modules / ".bin" / shim_name
    shim.parent.mkdir(parents=True)
    shim.write_text(body, encoding="utf-8")

    version = resolve_npm_package_version(shim, "vue-tsc")

    assert_that(version).is_equal_to(layouts.VUE_TSC_VERSION)


@posix_only
def test_bun_exe_beside_an_unrelated_project_still_reads_its_package(
    tmp_path: Path,
) -> None:
    """An opaque launcher inside a project dir still finds Bun's package."""
    (tmp_path / "package.json").write_text('{"name": "home"}', encoding="utf-8")
    executable = layouts.bun_windows_exe(tmp_path / ".bun")

    version = resolve_npm_package_version(executable, "vue-tsc")

    assert_that(version).is_equal_to(layouts.VUE_TSC_VERSION)


@posix_only
@pytest.mark.parametrize(
    "declared",
    ["999", "3.4.1+", "v3.4.1", "3.4", "garbage 3.4.1", "3.4.01", "3.4.1-", " 3.4.1"],
    ids=[
        "major-only",
        "empty-build",
        "v-prefix",
        "two-parts",
        "prose",
        "leading-zero",
        "empty-prerelease",
        "whitespace",
    ],
)
def test_incomplete_semver_is_not_a_version(tmp_path: Path, declared: str) -> None:
    """Only a complete npm semver is read; anything else is unreadable."""
    executable = layouts.local_symlink(tmp_path)
    layouts.write_package(tmp_path / "node_modules" / "vue-tsc", version=declared)

    assert_that(resolve_npm_package_version(executable, "vue-tsc")).is_none()


@posix_only
@pytest.mark.parametrize(
    "declared",
    ["3.4.1-rc.1", "3.4.1+build.5", "3.4.1-beta.2+sha.0abc", "3.4.1-0.alpha-1"],
    ids=["prerelease", "build", "prerelease-and-build", "numeric-prerelease"],
)
def test_prerelease_and_build_versions_are_read_whole(
    tmp_path: Path,
    declared: str,
) -> None:
    """A valid pre-release or build suffix is kept exactly as declared."""
    executable = layouts.local_symlink(tmp_path)
    layouts.write_package(tmp_path / "node_modules" / "vue-tsc", version=declared)

    assert_that(resolve_npm_package_version(executable, "vue-tsc")).is_equal_to(
        declared,
    )


@posix_only
def test_shim_whose_entry_point_is_gone_yields_no_version(tmp_path: Path) -> None:
    """A shim launching a missing script cannot run, so nothing is read."""
    layouts.write_package(tmp_path / "node_modules" / "vue-tsc")
    (tmp_path / "node_modules" / "vue-tsc" / "bin" / "vue-tsc.js").unlink()
    shim = tmp_path / "node_modules" / ".bin" / "vue-tsc"
    shim.parent.mkdir(parents=True)
    shim.write_text(
        '#!/bin/sh\nexec node "$basedir/../vue-tsc/bin/vue-tsc.js" "$@"\n',
        encoding="utf-8",
    )

    assert_that(resolve_npm_package_version(shim, "vue-tsc")).is_none()


@posix_only
def test_shim_entry_point_linked_into_a_foreign_package_is_not_read(
    tmp_path: Path,
) -> None:
    """The shim's entry is a symlink; its real owner, not its spelling, counts."""
    foreign = layouts.write_package(
        tmp_path / "node_modules" / "typescript",
        name="typescript",
        version=layouts.TYPESCRIPT_VERSION,
    )
    package = tmp_path / "node_modules" / "vue-tsc"
    layouts.write_package(package)
    entry = package / "bin" / "vue-tsc.js"
    entry.unlink()
    entry.symlink_to(os.path.relpath(foreign, entry.parent))
    shim = tmp_path / "node_modules" / ".bin" / "vue-tsc"
    shim.parent.mkdir(parents=True)
    shim.write_text(
        '#!/bin/sh\nexec node "$basedir/../vue-tsc/bin/vue-tsc.js" "$@"\n',
        encoding="utf-8",
    )

    assert_that(resolve_npm_package_version(shim, "vue-tsc")).is_none()
