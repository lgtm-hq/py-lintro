"""No code path reads vue-tsc's version from ``--version`` (#3758).

``vue-tsc --version`` prints TypeScript's version. The manifest, the plugin,
the snapshot cache and the image verifier must all take vue-tsc's version
from its own ``package.json``.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest
from assertpy import assert_that

from lintro.enums.tool_status import ToolStatus
from lintro.tools import tool_manager
from lintro.tools.core.snapshots import _is_cached_snapshot_fresh, probe_tool
from lintro.tools.core.tool_registry import ManifestRegistry
from lintro.utils import doctor_report
from tests.unit.tools.core import vue_tsc_layouts as layouts
from tests.unit.tools.core.test_vue_tsc_version_consumers import _context

REPO_ROOT = Path(__file__).resolve().parents[4]

#: A ``vue-tsc`` argv that asks for ``--version``, in any spelling a Python
#: list, tuple or JSON array takes.
_VERSION_ARGV = re.compile(r"""["']vue-tsc["']\s*,\s*["']--version["']""")

posix_only = pytest.mark.skipif(
    os.name == "nt",
    reason="builds POSIX symlinks and executable scripts",
)


def test_manifest_never_asks_vue_tsc_for_its_version() -> None:
    """The manifest names the executable only and reads package.json."""
    tool = ManifestRegistry.load().get("vue_tsc")

    assert_that(tool.version_command).is_equal_to(("vue-tsc",))
    assert_that(tool.version_source).is_equal_to("npm-package-json")


def test_plugin_never_asks_vue_tsc_for_its_version() -> None:
    """The plugin's version_command carries no ``--version``."""
    definition = tool_manager.get_tool("vue-tsc").definition

    assert_that(definition.version_command).does_not_contain("--version")


def test_no_source_builds_a_vue_tsc_version_argv() -> None:
    """No shipped module or CI script spells ``vue-tsc --version`` as argv."""
    sources = [
        *sorted((REPO_ROOT / "lintro").rglob("*.py")),
        *sorted((REPO_ROOT / "lintro").rglob("*.json")),
        *sorted((REPO_ROOT / "scripts").rglob("*.py")),
    ]
    offenders = [
        str(path.relative_to(REPO_ROOT))
        for path in sources
        if _VERSION_ARGV.search(path.read_text(encoding="utf-8"))
    ]

    assert_that(sources).is_not_empty()
    assert_that(offenders).is_empty()


def test_bash_resolver_is_retired() -> None:
    """The repo-only bash resolver is gone; the Python one replaces it."""
    script = REPO_ROOT / "scripts" / "ci" / "resolve-vue-tsc-version.sh"

    assert_that(script.exists()).is_false()


@posix_only
def test_snapshot_reads_package_json_and_tracks_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cached version goes stale when package.json is replaced in place."""
    executable = layouts.local_symlink(tmp_path)
    monkeypatch.setenv("PATH", os.defpath)
    snapshot = probe_tool("vue-tsc", search_root=tmp_path)
    fresh_before = _is_cached_snapshot_fresh(snapshot, search_root=tmp_path)
    manifest = executable.parent.parent / "vue-tsc" / "package.json"
    replacement = manifest.with_name("package.json.new")
    replacement.write_text(
        json.dumps({"name": "vue-tsc", "version": "3.4.1"}),
        encoding="utf-8",
    )
    os.utime(replacement, ns=(0, manifest.stat().st_mtime_ns))
    replacement.replace(manifest)

    fresh_after = _is_cached_snapshot_fresh(snapshot, search_root=tmp_path)

    assert_that(snapshot.version).is_equal_to(layouts.VUE_TSC_VERSION)
    assert_that(fresh_before).is_true()
    assert_that(fresh_after).is_false()


@posix_only
def test_snapshot_without_metadata_is_unknown_in_doctor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unreadable metadata takes the unreadable-version path, never OK."""
    executable = layouts.local_symlink(tmp_path)
    (executable.parent.parent / "vue-tsc" / "package.json").unlink()
    monkeypatch.setenv("PATH", os.defpath)
    monkeypatch.chdir(tmp_path)
    snapshot = probe_tool("vue-tsc", search_root=tmp_path)

    result = doctor_report.check_tool(
        tool=ManifestRegistry.load().get("vue_tsc"),
        context=_context(),
        snapshot=snapshot,
    )

    assert_that(snapshot.version).is_none()
    assert_that(snapshot.version_unreadable).is_true()
    assert_that(result.status).is_equal_to(ToolStatus.UNKNOWN)


def _load_verifier() -> ModuleType:
    """Load ``scripts/ci/verify-manifest-tools.py``.

    Returns:
        The loaded module.

    Raises:
        RuntimeError: When the script cannot be loaded.
    """
    path = REPO_ROOT / "scripts" / "ci" / "verify-manifest-tools.py"
    spec = importlib.util.spec_from_file_location("verify_manifest_tools_3758", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@posix_only
@pytest.mark.parametrize(
    ("expected", "exit_code", "report"),
    [
        (layouts.VUE_TSC_VERSION, 0, "Verified 1 tool(s)"),
        (
            layouts.TYPESCRIPT_VERSION,
            1,
            f"expected {layouts.TYPESCRIPT_VERSION}, got {layouts.VUE_TSC_VERSION}",
        ),
    ],
    ids=["vue-tsc-version-passes", "typescript-version-fails"],
)
def test_image_verifier_reads_package_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    expected: str,
    exit_code: int,
    report: str,
) -> None:
    """The image gate compares the manifest pin with vue-tsc's own version."""
    executable = layouts.bun_global(tmp_path / "bun")
    monkeypatch.setenv("PATH", f"{executable.parent}{os.pathsep}{os.defpath}")
    source = json.loads(
        (REPO_ROOT / "lintro" / "tools" / "manifest.src.json").read_text(
            encoding="utf-8",
        ),
    )
    entry = next(tool for tool in source["tools"] if tool["name"] == "vue_tsc")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps({"version": 2, "tools": [{**entry, "version": expected}]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["verify-manifest-tools.py", "--manifest", str(manifest)],
    )

    exit_status = _load_verifier().main()

    assert_that(exit_status).is_equal_to(exit_code)
    assert_that(capsys.readouterr().out).contains(report)
