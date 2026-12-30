"""The shims npm and pnpm really generate resolve to their package (#3758).

``test_samples/fixtures/npm_shims`` holds verbatim output of npm's
``cmd-shim`` (2.1.0 to 9.0.2) and pnpm's ``@zkochan/cmd-shim`` (4.3.0 to
9.0.8, with and without ``NODE_PATH``), plus the shims real pnpm 8, 9 and 10
installs wrote, for the layouts below. Each test copies one generated shim into place
beside the package it launches. In the pnpm layouts a decoy vue-tsc 3.4.1
also sits in ``node_modules/vue-tsc``, where a layout guess would find it.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.tools.core.npm_package_version import resolve_npm_package_version
from lintro.tools.core.npm_shim_parser import TEMPLATES_PATH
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
    "pnpm-cmd-shim-4.3.0-nodepath": _LOCAL,
    "pnpm-cmd-shim-5.4.1-nodepath": _LOCAL,
    "pnpm-cmd-shim-6.0.0-nodepath": _LOCAL,
    "pnpm-cmd-shim-7.0.0-nodepath": _LOCAL,
    "pnpm-cmd-shim-9.0.8-nodepath": _LOCAL,
    "pnpm-8.15.9-install": _LOCAL,
    "pnpm-9.15.9-install": _LOCAL,
    "pnpm-10.34.10-install": _PNPM_STORE,
}

CASES = [
    (generated, shim.name)
    for generated in LAYOUTS
    for shim in sorted((SHIMS / generated).iterdir())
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


def test_every_fixture_set_is_tested() -> None:
    """A fixture directory without a layout here would go unchecked."""
    stored = sorted(path.name for path in SHIMS.iterdir() if path.is_dir())

    assert_that(stored).is_equal_to(sorted(LAYOUTS))


def test_templates_cover_exactly_the_stored_shims() -> None:
    """Every stored shim is one template's source, and every source exists."""
    data = json.loads(TEMPLATES_PATH.read_text(encoding="utf-8"))
    sources = sorted(
        source
        for entries in data["templates"].values()
        for entry in entries
        for source in entry["generated_by"]
    )
    stored = sorted(
        f"{path.parent.name}/{path.name}" for path in SHIMS.glob("*/vue-tsc*")
    )

    assert_that(sources).is_equal_to(stored)


NODEPATH_CASES = [case for case in CASES if case[0].endswith("-nodepath")]


@pytest.mark.parametrize(
    ("generated", "shim"),
    NODEPATH_CASES,
    ids=[f"{generated}/{shim}" for generated, shim in NODEPATH_CASES],
)
def test_templates_do_not_depend_on_the_fixture_project_root(
    tmp_path: Path,
    generated: str,
    shim: str,
) -> None:
    """A shim generated for another project root still matches and resolves.

    pnpm writes the project's absolute ``NODE_PATH`` list into every shim;
    only the launched script path is relative to the shim.
    """
    placed = _install(tmp_path, generated, shim)
    text = placed.read_bytes().decode("utf-8")
    moved = text.replace("/p/node_modules/", "/work/app/node_modules/").replace(
        "\\p\\node_modules\\",
        "\\work\\app\\node_modules\\",
    )
    placed.write_bytes(moved.encode("utf-8"))

    version = resolve_npm_package_version(placed, "vue-tsc")

    assert_that(moved).is_not_equal_to(text)
    assert_that(version).is_equal_to(layouts.VUE_TSC_VERSION)


#: SHA-256 of the vue-tsc launcher each pnpm release wrote for a project in
#: ``_PNPM_ROOT``. It has over 100 lines, so it is rebuilt from its template.
_PNPM_DIGESTS = {
    "11.29.1": "5f166b06e8bda43a0f6f5d60e79c9615e4a5687070b2651b720ef5ea5f2df91d",
    "12.31.0": "ceb4f3231a1154021c0fc74782e01bd4a4f37aea80ab2c1aa11b477ffb4222e7",
}
_PNPM_ROOT = "/private/tmp/lintro3974/remote-exec/v11/local/node_modules/"


@pytest.mark.parametrize("release", _PNPM_DIGESTS)
def test_pnpm_11_and_12_launchers_match_only_as_generated(
    tmp_path: Path,
    release: str,
) -> None:
    """The project path may hold any word (``exec``); no other line may change."""
    is_relative = release.startswith("12")
    modules = "../" if is_relative else _PNPM_ROOT
    package = _STORE.removeprefix("node_modules/")
    folders = (f"{package}/node_modules", package[: -len("/vue-tsc")])
    paths = [modules + folder for folder in (*folders, ".pnpm/node_modules")]
    quoted = [f"\"$basedir_abs\"/'{path}'" for path in paths]
    templates = json.loads(TEMPLATES_PATH.read_text(encoding="utf-8"))["templates"]
    (text,) = (e["text"] for e in templates["sh"] if e.get("pnpm_release") == release)
    for placeholder, value in {
        "QUOTED_SCRIPT": f"../{package}/bin/vue-tsc.js",
        "QUOTED_PATHS": ":".join(quoted) if is_relative else f"'{':'.join(paths)}'",
        "TARGET": f"{modules}{package}/bin/vue-tsc.js",
    }.items():
        text = text.replace("{{" + placeholder + "}}", value)
    layouts.write_package(tmp_path / _STORE)
    shim = tmp_path / "node_modules/.bin/vue-tsc"
    shim.parent.mkdir()

    versions = []
    for launcher in (
        text,
        text.replace("\nif [ -n", '\nbasedir_abs="/other"\nif [ -n', 1),
        '#!/bin/sh\nexec node  "$basedir_abs"/' + text.split('"$basedir_abs"/')[-1],
        text.replace(f"../{package}/bin", f"..\\{package}/bin"),
    ):
        shim.write_text(launcher, encoding="utf-8")
        versions.append(resolve_npm_package_version(shim, "vue-tsc"))

    digest = hashlib.sha256(text.encode())
    assert_that(digest.hexdigest()).is_equal_to(_PNPM_DIGESTS[release])
    assert_that(versions).is_equal_to([layouts.VUE_TSC_VERSION, None, None, None])
