"""Integration tests for tsc runs that use a tsconfig's own file selection.

Every test drives ``TscPlugin.check`` against a real ``tsc`` and a project
written to ``tmp_path``. They cover native selection of a nested project,
``${configDir}`` in ``typeRoots``, and the user's build-info cache when the
project directory is read-only.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404 - the tests run tsc with a fixed argv
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

from lintro.parsers.tsc.tsc_issue import TscIssue
from lintro.tools.tsc.definition import TscPlugin
from tests.integration._tools import require_tool

pytestmark = require_tool("tsc")

#: A TypeScript type error tsc reports as TS2322.
_BAD_TS = 'const bad: number = "wrong";\nexport { bad };\n'


def _write(path: Path, content: str | dict[str, Any]) -> Path:
    """Write a source file or a JSON tsconfig, creating parent directories.

    Args:
        path: File to write.
        content: Text for a source file, or a dict serialised as JSON.

    Returns:
        The written path.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    text = content if isinstance(content, str) else json.dumps(content)
    path.write_text(text, encoding="utf-8")
    return path


def _issue_files(result: Any) -> list[str]:
    """Return the file name of every issue in a result.

    Args:
        result: ToolResult returned by ``check``.

    Returns:
        File names (not paths) the issues point at.
    """
    return [Path(issue.file).name for issue in result.issues or []]


def _write_config_package(root: Path, base: dict[str, Any]) -> None:
    """Install ``my-config/base`` as a package whose ``exports`` maps it.

    Args:
        root: Temporary project root.
        base: Content of the exported ``settings.json``.
    """
    package = root / "node_modules" / "my-config"
    _write(
        package / "package.json",
        {"name": "my-config", "exports": {"./base": "./settings.json"}},
    )
    _write(package / "base.json", {})
    _write(package / "settings.json", base)


def test_use_project_files_runs_nested_project_of_javascript_input(
    tmp_path: Path,
) -> None:
    """A JavaScript input runs the nested tsconfig that governs it natively.

    The root has a ``package.json`` and no tsconfig, so the run starts at the
    root. ``plain/tsconfig.json`` selects ``bad.ts`` itself, as native tsc and
    ``project=plain/tsconfig.json`` do.

    Args:
        tmp_path: Temporary project root.
    """
    _write(tmp_path / "package.json", {"name": "app", "private": True})
    _write(tmp_path / "node_modules" / "dep" / "package.json", {"name": "dep"})
    _write(
        tmp_path / "plain" / "tsconfig.json",
        {
            "compilerOptions": {"checkJs": True, "noEmit": True},
            "include": ["*.js", "*.ts"],
        },
    )
    js_file = _write(tmp_path / "plain" / "ok.js", "const ok = 1;\n")
    _write(tmp_path / "plain" / "bad.ts", _BAD_TS)

    result = TscPlugin().check([str(js_file)], {"use_project_files": True})

    assert_that(result.no_files).is_false()
    assert_that(_issue_files(result)).is_equal_to(["bad.ts"])
    assert_that(result.success).is_false()


@pytest.mark.parametrize("scoped", [True, False], ids=["scoped", "unscoped"])
def test_config_dir_type_roots_resolve_from_the_project(
    tmp_path: Path,
    scoped: bool,
) -> None:
    """``${configDir}`` in ``typeRoots`` names the project's own directory.

    Args:
        tmp_path: Temporary project root.
        scoped: Whether the tsconfig lists ``include`` (run with its own
            selection) or not (run through a file-targeted temp tsconfig).
    """
    _write_config_package(tmp_path, {})
    config: dict[str, Any] = {
        "extends": "my-config/base",
        "compilerOptions": {
            "noEmit": True,
            "typeRoots": ["${configDir}/types"],
            "types": ["demo"],
        },
    }
    if scoped:
        config["include"] = ["src/**/*.ts"]
    _write(tmp_path / "tsconfig.json", config)
    _write(tmp_path / "types" / "demo" / "index.d.ts", "declare const demo: number;\n")
    _write(tmp_path / "src" / "app.ts", "export const x: number = demo;\n")

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(result.output or "").does_not_contain("TS2688")
    assert_that(_issue_files(result)).is_empty()
    assert_that(result.success).is_true()


@contextmanager
def _read_only(directory: Path) -> Iterator[None]:
    """Make a directory read-only for the duration of the block.

    Args:
        directory: Directory whose write permission is removed.

    Yields:
        None: Control while the directory is read-only; the permission is
            restored on exit.
    """
    mode = directory.stat().st_mode
    directory.chmod(mode & ~0o222)
    try:
        yield
    finally:
        directory.chmod(mode)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root ignores directory write permission",
)
@pytest.mark.parametrize("option", ["incremental", "composite"])
def test_read_only_project_keeps_writable_cache(
    tmp_path: Path,
    option: str,
) -> None:
    """A read-only project never has its writable build-info cache rewritten.

    The package base scopes the project and turns on build info. No temp
    tsconfig fits next to the project's tsconfig, so tsc must get a private
    build-info path some other way rather than run with the user's cache.

    Args:
        tmp_path: Temporary project root.
        option: Compiler option the base turns on.
    """
    _write_config_package(
        tmp_path,
        {
            "include": ["${configDir}/src/**/*.ts"],
            "compilerOptions": {option: True},
        },
    )
    _write(
        tmp_path / "tsconfig.json",
        {
            "extends": "my-config/base",
            "compilerOptions": {
                "noEmit": True,
                "tsBuildInfoFile": "cache/owned.tsbuildinfo",
            },
        },
    )
    _write(tmp_path / "src" / "ok.ts", "export const ok = 1;\n")
    (tmp_path / ".lintro").mkdir()
    tsc = shutil.which("tsc")
    assert tsc is not None
    subprocess.run(  # nosec B603 - fixed argv, no shell
        [tsc, "--noEmit", "--project", "tsconfig.json"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    cache = tmp_path / "cache" / "owned.tsbuildinfo"
    before = cache.read_bytes()

    with _read_only(tmp_path):
        result = TscPlugin().check([str(tmp_path)], {})

    assert_that(result.success).is_true()
    assert_that(cache.read_bytes()).is_equal_to(before)
    assert_that(sorted(p.name for p in tmp_path.rglob("*.tsbuildinfo"))).is_equal_to(
        ["owned.tsbuildinfo"],
    )
    assert_that(sorted(p.name for p in tmp_path.rglob(".lintro-tsc-*"))).is_empty()


def test_use_project_files_runs_ancestor_project_of_javascript_input(
    tmp_path: Path,
) -> None:
    """A JavaScript input below its tsconfig's directory runs that tsconfig.

    The input sits in ``plain/sub``, so a downward walk from its directory
    never sees ``plain/tsconfig.json``. The ancestor config governs it, as it
    does for native tsc and ``project=plain/tsconfig.json``.

    Args:
        tmp_path: Temporary project root.
    """
    _write(tmp_path / "package.json", {"name": "app", "private": True})
    _write(tmp_path / "node_modules" / "dep" / "package.json", {"name": "dep"})
    _write(
        tmp_path / "plain" / "tsconfig.json",
        {
            "compilerOptions": {"checkJs": True, "noEmit": True},
            "include": ["sub/*.js", "*.ts"],
        },
    )
    js_file = _write(tmp_path / "plain" / "sub" / "ok.js", "const ok = 1;\n")
    _write(tmp_path / "plain" / "bad.ts", _BAD_TS)

    result = TscPlugin().check([str(js_file)], {"use_project_files": True})

    assert_that(result.no_files).is_false()
    assert_that(_issue_files(result)).is_equal_to(["bad.ts"])
    codes = [issue.code for issue in result.issues or [] if isinstance(issue, TscIssue)]
    assert_that(codes).is_equal_to(["TS2322"])
    assert_that(result.success).is_false()


def _write_cached_native_project(root: Path, option: str) -> Path:
    """Write ``plain/`` with a build-info cache tsc has already filled.

    Args:
        root: Temporary project root.
        option: Compiler option that turns on build info.

    Returns:
        The cache file the tsconfig names.
    """
    _write(root / "package.json", {"name": "app", "private": True})
    _write(root / "node_modules" / "dep" / "package.json", {"name": "dep"})
    _write(
        root / "plain" / "tsconfig.json",
        {
            "compilerOptions": {
                "checkJs": True,
                "noEmit": True,
                option: True,
                "tsBuildInfoFile": "cache/owned.tsbuildinfo",
            },
            "include": ["*.js"],
        },
    )
    _write(root / "plain" / "ok.js", "const ok = 1;\n")
    tsc = shutil.which("tsc")
    assert tsc is not None
    subprocess.run(  # nosec B603 - fixed argv, no shell
        [tsc, "--project", "tsconfig.json"],
        cwd=root / "plain",
        check=True,
        capture_output=True,
    )
    cache = root / "plain" / "cache" / "owned.tsbuildinfo"
    # Make the cache stale so a run that writes it changes its bytes.
    cache.write_text("{}", encoding="utf-8")
    return cache


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root ignores directory write permission",
)
@pytest.mark.parametrize("option", ["incremental", "composite"])
@pytest.mark.parametrize("native", ["use_project_files", "project"])
def test_native_project_keeps_writable_cache(
    tmp_path: Path,
    option: str,
    native: str,
) -> None:
    """A tsconfig run with its own selection never rewrites its cache.

    Args:
        tmp_path: Temporary project root.
        option: Compiler option that turns on build info.
        native: Option that runs the tsconfig with its own selection.
    """
    cache = _write_cached_native_project(tmp_path, option)
    before = cache.read_bytes()
    plain = tmp_path / "plain"
    options: dict[str, object] = (
        {"use_project_files": True}
        if native == "use_project_files"
        else {"project": str(plain / "tsconfig.json")}
    )

    with _read_only(plain):
        result = TscPlugin().check([str(plain / "ok.js")], options)

    assert_that(result.success).is_true()
    assert_that(cache.read_bytes()).is_equal_to(before)
    assert_that(sorted(p.name for p in tmp_path.rglob("*.tsbuildinfo"))).is_equal_to(
        ["owned.tsbuildinfo"],
    )
    assert_that(sorted(p.name for p in tmp_path.rglob(".lintro-tsc-*"))).is_empty()


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root ignores directory write permission",
)
@pytest.mark.parametrize("option", ["incremental", "composite"])
def test_native_project_fails_without_private_build_info(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    option: str,
) -> None:
    """No private build-info directory fails the run instead of using the cache.

    Args:
        tmp_path: Temporary project root.
        monkeypatch: Pytest fixture that makes temp directory creation fail.
        option: Compiler option that turns on build info.
    """
    cache = _write_cached_native_project(tmp_path, option)
    before = cache.read_bytes()
    plain = tmp_path / "plain"

    def _no_temp_dir(*_args: object, **_kwargs: object) -> str:
        raise OSError("no space left on device")

    monkeypatch.setattr(
        "lintro.tools.ts_checker.execution.tempfile.mkdtemp",
        _no_temp_dir,
    )
    with _read_only(plain):
        result = TscPlugin().check(
            [str(plain / "ok.js")],
            {"use_project_files": True},
        )

    assert_that(result.success).is_false()
    assert_that(result.output or "").contains("private build-info file")
    assert_that(cache.read_bytes()).is_equal_to(before)
    assert_that(sorted(p.name for p in tmp_path.rglob(".lintro-tsc-*"))).is_empty()
