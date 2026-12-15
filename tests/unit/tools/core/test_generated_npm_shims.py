"""The shims npm and pnpm really generate resolve to their package (#3758).

``test_samples/fixtures/npm_shims`` holds verbatim output of npm's
``cmd-shim`` (2.1.0 to 9.0.2) and pnpm's ``@zkochan/cmd-shim`` (4.3.0 to
9.0.8), written for the layouts below. Each test copies one generated shim into place
beside the package it launches. In the pnpm layouts a decoy vue-tsc 3.4.1
also sits in ``node_modules/vue-tsc``, where a layout guess would find it.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.tools.core.npm_package_version import resolve_npm_package_version
from tests.unit.tools.core import vue_tsc_layouts as layouts

pytestmark = pytest.mark.skipif(
    os.name == "nt",
    reason="builds POSIX layouts",
)

SHIMS = Path(__file__).resolve().parents[4] / "test_samples/fixtures/npm_shims"

_STORE = "node_modules/.pnpm/vue-tsc@3.3.14_typescript@6.0.3/node_modules/vue-tsc"

#: Per generated set, relative to a temporary root: the shims' directory,
#: the package they launch, and the decoy install beside them, if any.
_LOCAL = ("node_modules/.bin", "node_modules/vue-tsc", None)
_PNPM_STORE = ("node_modules/.bin", _STORE, "node_modules/vue-tsc")

LAYOUTS = {
    "npm-cmd-shim-2.1.0-local": _LOCAL,
    "npm-cmd-shim-3.0.3-local": _LOCAL,
    "npm-cmd-shim-4.1.0-local": _LOCAL,
    "npm-cmd-shim-6.0.3-local": _LOCAL,
    "npm-cmd-shim-9.0.2-local": _LOCAL,
    "npm-cmd-shim-9.0.2-global": ("prefix", "prefix/node_modules/vue-tsc", None),
    "pnpm-cmd-shim-4.3.0-local": _LOCAL,
    "pnpm-cmd-shim-5.4.1-local": _LOCAL,
    "pnpm-cmd-shim-6.0.0-store": _PNPM_STORE,
    "pnpm-cmd-shim-7.0.0-local": _LOCAL,
    "pnpm-cmd-shim-9.0.8-store": _PNPM_STORE,
}

CASES = [
    (generated, shim)
    for generated in LAYOUTS
    for shim in ("vue-tsc", "vue-tsc.cmd", "vue-tsc.ps1")
]
CASE_IDS = [f"{generated}/{shim}" for generated, shim in CASES]


def _install(root: Path, generated: str, shim: str) -> Path:
    """Place one generated shim, its package and a decoy beside it.

    Args:
        root: Temporary root.
        generated: Fixture set name.
        shim: Shim file name in that set.

    Returns:
        The placed shim.
    """
    shim_dir, package, decoy = LAYOUTS[generated]
    layouts.write_package(root / package)
    if decoy is not None:
        layouts.write_package(root / decoy, version="3.4.1")
    (root / shim_dir).mkdir(parents=True, exist_ok=True)
    return Path(shutil.copy(SHIMS / generated / shim, root / shim_dir / shim))


@pytest.mark.parametrize(("generated", "shim"), CASES, ids=CASE_IDS)
def test_generated_shim_reads_the_package_it_launches(
    tmp_path: Path,
    generated: str,
    shim: str,
) -> None:
    """Every generated dialect yields its own package's version."""
    placed = _install(tmp_path, generated, shim)

    version = resolve_npm_package_version(placed, "vue-tsc")

    assert_that(version).is_equal_to(layouts.VUE_TSC_VERSION)


@pytest.mark.parametrize(("generated", "shim"), CASES, ids=CASE_IDS)
def test_generated_shim_without_its_package_reads_nothing(
    tmp_path: Path,
    generated: str,
    shim: str,
) -> None:
    """With the launched package's metadata gone, nothing else is read."""
    placed = _install(tmp_path, generated, shim)
    (tmp_path / LAYOUTS[generated][1] / "package.json").unlink()

    assert_that(resolve_npm_package_version(placed, "vue-tsc")).is_none()
