"""Shims are followed to the one script they run, never to a neighbour (#3758).

Each fixture installs a vue-tsc 3.4.1 beside the launcher under test. A
resolver that guesses from the install layout instead of the launcher's own
target reports that 3.4.1, which would pass the pin.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.tools.core.npm_package_version import resolve_npm_package_version
from tests.unit.tools.core import vue_tsc_layouts as layouts

pytestmark = pytest.mark.skipif(
    os.name == "nt",
    reason="builds POSIX symlinks and executable scripts",
)

#: The version the decoy install beside each launcher declares.
SIBLING_VERSION = "3.4.1"


def _project_with_sibling(root: Path) -> Path:
    """Install a decoy vue-tsc 3.4.1 in a project's ``node_modules``.

    Args:
        root: Project root.

    Returns:
        The project's ``node_modules/.bin`` directory, created empty.
    """
    layouts.write_package(root / "node_modules" / "vue-tsc", version=SIBLING_VERSION)
    bin_dir = root / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True)
    return bin_dir


def _shim(path: Path, body: str) -> Path:
    """Write an executable shell shim.

    Args:
        path: Shim to create.
        body: Lines after the ``#!/bin/sh`` shebang.

    Returns:
        The shim.
    """
    path.write_text(f"#!/bin/sh\n{body}", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_unquoted_store_target_is_followed(tmp_path: Path) -> None:
    """``exec node /abs/store/...js`` reads the store package, not the sibling."""
    bin_dir = _project_with_sibling(tmp_path)
    store = tmp_path / "store" / "node_modules" / "vue-tsc"
    entry = layouts.write_package(store, version="3.0.0")
    shim = _shim(bin_dir / "vue-tsc", f'exec node {entry} "$@"\n')

    assert_that(resolve_npm_package_version(shim, "vue-tsc")).is_equal_to("3.0.0")


def test_unquoted_missing_target_reads_nothing(tmp_path: Path) -> None:
    """A shim launching a script that is gone cannot borrow the sibling."""
    bin_dir = _project_with_sibling(tmp_path)
    missing = tmp_path / "store" / "bin" / "vue-tsc.js"
    shim = _shim(bin_dir / "vue-tsc", f'exec node {missing} "$@"\n')

    assert_that(resolve_npm_package_version(shim, "vue-tsc")).is_none()


def test_inline_comment_never_names_the_target(tmp_path: Path) -> None:
    """``true # "...sibling..."`` is a comment; the real target wins."""
    bin_dir = _project_with_sibling(tmp_path)
    sibling_entry = tmp_path / "node_modules" / "vue-tsc" / "bin" / "vue-tsc.js"
    entry = layouts.write_package(tmp_path / "store" / "node_modules" / "vue-tsc")
    shim = _shim(
        bin_dir / "vue-tsc",
        f'true # "{sibling_entry}"\nexec node "{entry}" "$@"\n',
    )

    version = resolve_npm_package_version(shim, "vue-tsc")

    assert_that(version).is_equal_to(layouts.VUE_TSC_VERSION)


@pytest.mark.parametrize(
    "body",
    [
        "exit 0\n",
        'exec node "$VUE_TSC_HOME/bin/vue-tsc.js" "$@"\n',
        # The first names the sibling, which a first-match reader would take.
        'exec node "$basedir/../vue-tsc/bin/vue-tsc.js" "$basedir/../b/x.js"\n',
    ],
    ids=["no-target", "unknown-variable", "two-targets"],
)
def test_unrecognised_text_shim_reads_nothing(tmp_path: Path, body: str) -> None:
    """A readable shim whose one target is unclear never falls back."""
    bin_dir = _project_with_sibling(tmp_path)
    shim = _shim(bin_dir / "vue-tsc", body)

    assert_that(resolve_npm_package_version(shim, "vue-tsc")).is_none()


def test_symlink_to_a_pnpm_shim_follows_the_shim(tmp_path: Path) -> None:
    """``.bin/vue-tsc -> vue-tsc-real`` (a pnpm shim) reads the shim's target."""
    real = layouts.pnpm_shim(tmp_path).rename(
        tmp_path / "node_modules" / ".bin" / "vue-tsc-real",
    )
    link = real.with_name("vue-tsc")
    link.symlink_to("vue-tsc-real")

    version = resolve_npm_package_version(link, "vue-tsc")

    assert_that(version).is_equal_to(layouts.VUE_TSC_VERSION)


def test_symlinked_shim_into_a_foreign_package_is_refused(tmp_path: Path) -> None:
    """Following a linked shim still refuses another package's entry point."""
    bin_dir = _project_with_sibling(tmp_path)
    layouts.write_package(
        tmp_path / "node_modules" / "typescript",
        name="typescript",
        version=layouts.TYPESCRIPT_VERSION,
    )
    _shim(
        bin_dir / "vue-tsc-real",
        'exec node "$basedir/../typescript/bin/vue-tsc.js" "$@"\n',
    )
    link = bin_dir / "vue-tsc"
    link.symlink_to("vue-tsc-real")

    assert_that(resolve_npm_package_version(link, "vue-tsc")).is_none()


@pytest.mark.parametrize(
    "magic",
    [b"\x7fELF\x02\x01\x01\x00", b"\xcf\xfa\xed\xfe\x0c\x00\x00\x01", b"MZ\x90\x00"],
    ids=["elf", "mach-o", "pe"],
)
def test_compiled_launcher_reads_its_bun_layout(tmp_path: Path, magic: bytes) -> None:
    """Only a compiled launcher falls back to the layout beside it."""
    bun = tmp_path / ".bun"
    layouts.write_package(bun / "install" / "global" / "node_modules" / "vue-tsc")
    launcher = bun / "bin" / "vue-tsc"
    launcher.parent.mkdir(parents=True)
    launcher.write_bytes(magic + b" vue-tsc launcher")

    version = resolve_npm_package_version(launcher, "vue-tsc")

    assert_that(version).is_equal_to(layouts.VUE_TSC_VERSION)


@pytest.mark.parametrize(
    "declared",
    [
        # Built at runtime so the source stays ASCII for the linters.
        "9" + chr(0xFF19) + ".4.1",
        "3.4.1-1" + chr(0x0662),
    ],
    ids=["fullwidth-core-digit", "arabic-indic-prerelease-digit"],
)
def test_non_ascii_digits_are_not_a_version(tmp_path: Path, declared: str) -> None:
    """SemVer digits are ASCII; any other Unicode digit is unreadable."""
    executable = layouts.local_symlink(tmp_path)
    layouts.write_package(tmp_path / "node_modules" / "vue-tsc", version=declared)

    assert_that(resolve_npm_package_version(executable, "vue-tsc")).is_none()
