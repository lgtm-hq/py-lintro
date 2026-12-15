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
import time
from pathlib import Path
from types import ModuleType

import pytest
from assertpy import assert_that

from lintro import __version__
from lintro.enums.tool_status import ToolStatus
from lintro.tools import tool_manager
from lintro.tools.core.snapshots import (
    _is_cached_snapshot_fresh,
    clear_snapshot_cache,
    get_executable_command,
    get_tool_snapshot,
    probe_tool,
)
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
    layouts.bun_global(tmp_path / "bun")

    exit_status = _run_verifier(tmp_path, monkeypatch, pin=expected)

    assert_that(exit_status).is_equal_to(exit_code)
    assert_that(capsys.readouterr().out).contains(report)


def _run_verifier(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    pin: str,
    overrides: dict[str, object] | None = None,
) -> int:
    """Run the image verifier on a one-tool manifest pinning vue-tsc.

    Args:
        tmp_path: Directory holding the Bun install under ``bun``.
        monkeypatch: Pytest monkeypatch fixture.
        pin: Version the manifest pins.
        overrides: Entry keys to replace.

    Returns:
        The verifier's exit status.
    """
    bin_dir = tmp_path / "bun" / "bin"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.defpath}")
    source = json.loads(
        (REPO_ROOT / "lintro" / "tools" / "manifest.src.json").read_text(
            encoding="utf-8",
        ),
    )
    entry = next(tool for tool in source["tools"] if tool["name"] == "vue_tsc")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {"version": 2, "tools": [{**entry, **(overrides or {}), "version": pin}]},
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["verify-manifest-tools.py", "--manifest", str(manifest)],
    )
    status: int = _load_verifier().main()
    return status


@posix_only
@pytest.mark.parametrize(
    "installed",
    ["3.4.1-rc.1", "garbage 3.4.1"],
    ids=["prerelease-of-pin", "prose-around-pin"],
)
def test_image_verifier_requires_the_exact_pinned_release(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    installed: str,
) -> None:
    """Neither a pre-release of 3.4.1 nor prose around it passes pin 3.4.1."""
    layouts.bun_global(tmp_path / "bun")
    layouts.write_package(
        tmp_path / "bun" / "install" / "global" / "node_modules" / "vue-tsc",
        version=installed,
    )

    assert_that(_run_verifier(tmp_path, monkeypatch, pin="3.4.1")).is_equal_to(1)


@posix_only
def test_legacy_cached_version_without_stamp_is_reprobed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cache entry written before the stamp existed is never served.

    Such an entry holds what ``vue-tsc --version`` printed (TypeScript's
    6.0.3). With no package metadata now, the re-probe reads no version.
    """
    executable = tmp_path / "node_modules" / ".bin" / "vue-tsc"
    executable.parent.mkdir(parents=True)
    executable.write_text("#!/bin/sh\necho 'Version 6.0.3'\n", encoding="utf-8")
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", os.defpath)
    monkeypatch.chdir(tmp_path)
    clear_snapshot_cache(cache_root=tmp_path)
    command = get_executable_command("vue-tsc", cwd=tmp_path)
    legacy = {
        "name": "vue-tsc",
        "available": True,
        "version": layouts.TYPESCRIPT_VERSION,
        "binary_path": str(executable),
        "binary_mtime": executable.stat().st_mtime,
        "version_check_passed": True,
        "min_version": "3.2.4",
        "recommended_version": "3.4.1",
        "command": command,
        "capabilities": {},
    }
    cache = tmp_path / ".lintro-cache" / "tool-snapshots.json"
    cache.parent.mkdir()
    cache.write_text(
        json.dumps(
            {
                "lintro_version": __version__,
                "probed_at": time.time(),
                "ttl_seconds": 600,
                "snapshots": {"vue-tsc": legacy},
            },
        ),
        encoding="utf-8",
    )

    snapshot = get_tool_snapshot("vue-tsc", cache_root=tmp_path)

    assert_that(snapshot.version).is_none()
    assert_that(snapshot.version_unreadable).is_true()


@posix_only
@pytest.mark.parametrize("source", [[], {}], ids=["list", "object"])
def test_image_verifier_reports_a_non_string_version_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    source: object,
) -> None:
    """An unhashable ``version_source`` is a failed check, not a TypeError."""
    layouts.bun_global(tmp_path / "bun")

    exit_status = _run_verifier(
        tmp_path,
        monkeypatch,
        pin=layouts.VUE_TSC_VERSION,
        overrides={"version_source": source},
    )

    assert_that(exit_status).is_equal_to(1)
    assert_that(capsys.readouterr().out).contains("unknown version_source")
