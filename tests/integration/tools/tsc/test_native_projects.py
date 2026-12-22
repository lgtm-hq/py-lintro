"""Integration tests for tsc runs that use a tsconfig's own file selection.

Every test drives ``TscPlugin.check`` against a real ``tsc`` and a project
written to ``tmp_path``. They cover native selection of a nested project,
``${configDir}`` in ``typeRoots``, and the user's build-info cache when the
project directory is read-only.
"""

from __future__ import annotations

import json
import os
import re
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


def test_use_project_files_runs_symlinked_root_tsconfig_as_linked(
    tmp_path: Path,
) -> None:
    """A symlinked root tsconfig runs from the link, not from its target.

    ``tsconfig.json`` links to ``settings/common.json``. tsc resolves the
    ``include`` globs from the directory of the path it is given, so passing
    the link target would select ``settings/fine.ts`` instead of ``bad.ts``.

    Args:
        tmp_path: Temporary project root.
    """
    _write(tmp_path / "package.json", {"name": "app", "private": True})
    _write(tmp_path / "node_modules" / "dep" / "package.json", {"name": "dep"})
    _write(
        tmp_path / "settings" / "common.json",
        {
            "compilerOptions": {"checkJs": True, "noEmit": True},
            "include": ["*.js", "*.ts"],
        },
    )
    (tmp_path / "tsconfig.json").symlink_to(Path("settings") / "common.json")
    js_file = _write(tmp_path / "ok.js", "const ok = 1;\n")
    _write(tmp_path / "bad.ts", _BAD_TS)
    _write(tmp_path / "settings" / "fine.ts", "export const fine = 1;\n")

    result = TscPlugin().check([str(js_file)], {"use_project_files": True})

    assert_that(_issue_files(result)).is_equal_to(["bad.ts"])
    codes = [issue.code for issue in result.issues or [] if isinstance(issue, TscIssue)]
    assert_that(codes).is_equal_to(["TS2322"])
    assert_that(result.success).is_false()


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root ignores directory write permission",
)
@pytest.mark.parametrize("native", ["use_project_files", "project"])
def test_native_project_with_bom_tsconfig_keeps_writable_cache(
    tmp_path: Path,
    native: str,
) -> None:
    """A tsconfig that starts with a UTF-8 BOM still gets private build info.

    tsc reads a BOM-prefixed tsconfig, so lintro must read the same options
    and see that the project writes build info.

    Args:
        tmp_path: Temporary project root.
        native: Option that runs the tsconfig with its own selection.
    """
    cache = _write_cached_native_project(tmp_path, "incremental")
    plain = tmp_path / "plain"
    tsconfig = plain / "tsconfig.json"
    tsconfig.write_bytes(b"\xef\xbb\xbf" + tsconfig.read_bytes())
    before = cache.read_bytes()
    options: dict[str, object] = (
        {"use_project_files": True}
        if native == "use_project_files"
        else {"project": str(tsconfig)}
    )

    with _read_only(plain):
        result = TscPlugin().check([str(plain / "ok.js")], options)

    assert_that(result.success).is_true()
    assert_that(cache.read_bytes()).is_equal_to(before)
    assert_that(sorted(p.name for p in tmp_path.rglob("*.tsbuildinfo"))).is_equal_to(
        ["owned.tsbuildinfo"],
    )


#: ``exports`` maps for ``my-config/base``: a plain redirect lintro follows,
#: and a conditional one only tsc resolves.
_BASE_EXPORTS: dict[str, Any] = {
    "redirect": {"./base": "./settings.json"},
    "conditional": {
        "./base": {"types": "./settings.json", "node": "./settings.json"},
    },
}


def _write_exported_settings(
    root: Path,
    exports: str,
    compiler_options: dict[str, Any],
) -> None:
    """Install ``my-config/base`` whose ``exports`` map names ``settings.json``.

    Args:
        root: Temporary project root.
        exports: Key of the ``exports`` map in :data:`_BASE_EXPORTS`.
        compiler_options: ``compilerOptions`` of the exported file.
    """
    package = root / "node_modules" / "my-config"
    _write(
        package / "package.json",
        {"name": "my-config", "exports": _BASE_EXPORTS[exports]},
    )
    _write(package / "base.json", {})
    _write(package / "settings.json", {"compilerOptions": compiler_options})


def _tsc_codes(result: Any) -> list[str]:
    """Return every ``TSnnnn`` code in a result's issues and output.

    Args:
        result: ToolResult returned by ``check``.

    Returns:
        The codes, sorted and without duplicates.
    """
    codes = {issue.code for issue in result.issues or [] if isinstance(issue, TscIssue)}
    codes.update(re.findall(r"TS\d{4,5}", result.output or ""))
    return sorted(codes)


#: Options for each way a run uses the tsconfig: its own selection, an
#: explicit ``project``, or a temp tsconfig that narrows it to the inputs.
_RUNS = ["use_project_files", "project", "temp-scoped", "temp-unscoped"]


@pytest.mark.parametrize("source", ["local", "redirect", "conditional"])
@pytest.mark.parametrize("run", _RUNS)
def test_composite_project_reports_disabled_incremental(
    tmp_path: Path,
    source: str,
    run: str,
) -> None:
    """``composite`` with ``incremental: false`` still reports TS6379.

    Native tsc rejects the pair. Private build info must not turn
    ``incremental`` back on and hide the error.

    Args:
        tmp_path: Temporary project root.
        source: Where ``composite`` comes from: the tsconfig itself, or a
            package base behind a plain or conditional ``exports`` map.
        run: How the run uses the tsconfig; see :data:`_RUNS`.
    """
    _write(tmp_path / "package.json", {"name": "app", "private": True})
    _write(tmp_path / "node_modules" / "dep" / "package.json", {"name": "dep"})
    compiler_options: dict[str, Any] = {
        "checkJs": True,
        "noEmit": True,
        "incremental": False,
    }
    config: dict[str, Any] = {"compilerOptions": compiler_options}
    if run != "temp-unscoped":
        config["include"] = ["*.js"]
    if source == "local":
        compiler_options["composite"] = True
    else:
        _write_exported_settings(tmp_path, source, {"composite": True})
        config["extends"] = "my-config/base"
    tsconfig = _write(tmp_path / "tsconfig.json", config)
    js_file = _write(tmp_path / "ok.js", "const ok = 1;\n")
    options: dict[str, object] = {}
    if run == "use_project_files":
        options = {"use_project_files": True}
    elif run == "project":
        options = {"project": str(tsconfig)}

    result = TscPlugin().check([str(js_file)], options)

    assert_that(_tsc_codes(result)).contains("TS6379")
    assert_that(result.success).is_false()
    assert_that(sorted(p.name for p in tmp_path.rglob("*.tsbuildinfo"))).is_empty()
    assert_that(sorted(p.name for p in tmp_path.rglob(".lintro-tsc-*"))).is_empty()


@pytest.mark.parametrize("exports", sorted(_BASE_EXPORTS))
@pytest.mark.parametrize("option", ["incremental", "composite", None])
@pytest.mark.parametrize("native", ["use_project_files", "project"])
def test_native_project_keeps_cache_from_exported_base(
    tmp_path: Path,
    exports: str,
    option: str | None,
    native: str,
) -> None:
    """A base behind package ``exports`` never exposes the user's cache.

    Whether the exported base turns on ``incremental``, ``composite``, or
    neither, the run reports no build-info option error and leaves the
    cache tsc wrote byte-for-byte unchanged.

    Args:
        tmp_path: Temporary project root.
        exports: Key of the ``exports`` map in :data:`_BASE_EXPORTS`.
        option: Compiler option the exported base turns on, if any.
        native: Option that runs the tsconfig with its own selection.
    """
    _write(tmp_path / "package.json", {"name": "app", "private": True})
    _write_exported_settings(tmp_path, exports, {option: True} if option else {})
    tsconfig = _write(
        tmp_path / "tsconfig.json",
        {
            "extends": "my-config/base",
            "compilerOptions": {
                "checkJs": True,
                "noEmit": True,
                "tsBuildInfoFile": "cache/owned.tsbuildinfo",
            },
            "include": ["*.js"],
        },
    )
    js_file = _write(tmp_path / "ok.js", "const ok = 1;\n")
    tsc = shutil.which("tsc")
    assert tsc is not None
    subprocess.run(  # nosec B603 - fixed argv, no shell
        [tsc, "--project", "tsconfig.json"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    cache = tmp_path / "cache" / "owned.tsbuildinfo"
    if option:
        # Make the cache stale so a run that writes it changes its bytes.
        cache.write_text("{}", encoding="utf-8")
    before = sorted(p.name for p in tmp_path.rglob("*.tsbuildinfo"))
    before_bytes = cache.read_bytes() if option else None
    options: dict[str, object] = (
        {"use_project_files": True}
        if native == "use_project_files"
        else {"project": str(tsconfig)}
    )

    result = TscPlugin().check([str(js_file)], options)

    assert_that(_tsc_codes(result)).is_empty()
    assert_that(result.success).is_true()
    if before_bytes is not None:
        assert_that(cache.read_bytes()).is_equal_to(before_bytes)
    assert_that(sorted(p.name for p in tmp_path.rglob("*.tsbuildinfo"))).is_equal_to(
        before,
    )


def _write_symlinked_settings(root: Path, *, include: bool = True) -> None:
    """Write a root ``tsconfig.json`` that links to ``settings/common.json``.

    ``common.json`` extends ``./base.json``. tsc resolves that from the
    link's directory, so the root ``base.json`` applies, which turns on
    ``incremental`` and names the user's cache. ``settings/base.json`` is
    empty and must not be read in its place.

    Args:
        root: Temporary project root.
        include: Whether ``common.json`` scopes the project with ``include``.
    """
    _write(root / "package.json", {"name": "app", "private": True})
    _write(root / "node_modules" / "dep" / "package.json", {"name": "dep"})
    common: dict[str, Any] = {
        "extends": "./base.json",
        "compilerOptions": {"checkJs": True, "noEmit": True},
    }
    if include:
        common["include"] = ["*.js", "*.ts"]
    _write(root / "settings" / "common.json", common)
    _write(root / "settings" / "base.json", {})
    _write(
        root / "base.json",
        {
            "compilerOptions": {
                "incremental": True,
                "tsBuildInfoFile": "cache/owned.tsbuildinfo",
            },
        },
    )
    (root / "tsconfig.json").symlink_to(Path("settings") / "common.json")
    _write(root / "ok.js", "const ok = 1;\n")
    _write(root / "settings" / "fine.ts", "export const fine: number = 1;\n")


@pytest.mark.parametrize(
    "run",
    ["use_project_files", "project", "default-scoped", "default-unscoped"],
)
def test_symlinked_tsconfig_keeps_cache_named_by_link_relative_base(
    tmp_path: Path,
    run: str,
) -> None:
    """A symlinked tsconfig's relative base is read as tsc reads it.

    tsc reads the root ``base.json`` beside the link, so it writes
    ``cache/owned.tsbuildinfo``. lintro must never rewrite that cache, and
    reading ``settings/base.json`` beside the link target must not make it
    think the project writes no build info.

    Args:
        tmp_path: Temporary project root.
        run: How the run uses the tsconfig.
    """
    _write_symlinked_settings(tmp_path, include=run != "default-unscoped")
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
    options: dict[str, object] = {}
    if run == "use_project_files":
        options = {"use_project_files": True}
    elif run == "project":
        options = {"project": str(tmp_path / "tsconfig.json")}

    result = TscPlugin().check([str(tmp_path / "ok.js")], options)

    assert_that(_tsc_codes(result)).is_empty()
    assert_that(result.success).is_true()
    assert_that(cache.read_bytes()).is_equal_to(before)
    assert_that(sorted(p.name for p in tmp_path.rglob("*.tsbuildinfo"))).is_equal_to(
        ["owned.tsbuildinfo"],
    )
    assert_that(sorted(p.name for p in tmp_path.rglob(".lintro-tsc-*"))).is_empty()


@pytest.mark.parametrize("run", _RUNS)
def test_project_without_build_info_writes_none(tmp_path: Path, run: str) -> None:
    """A project that turns no build info on gets no build-info file.

    lintro always names a private build-info path. tsc must accept it
    without ``incremental`` or ``composite`` (no TS5069) and write nothing.

    Args:
        tmp_path: Temporary project root.
        run: How the run uses the tsconfig; see :data:`_RUNS`.
    """
    _write(tmp_path / "package.json", {"name": "app", "private": True})
    _write(tmp_path / "node_modules" / "dep" / "package.json", {"name": "dep"})
    config: dict[str, Any] = {"compilerOptions": {"checkJs": True, "noEmit": True}}
    if run != "temp-unscoped":
        config["include"] = ["*.js"]
    tsconfig = _write(tmp_path / "tsconfig.json", config)
    js_file = _write(tmp_path / "ok.js", "const ok = 1;\n")
    options: dict[str, object] = {}
    if run == "use_project_files":
        options = {"use_project_files": True}
    elif run == "project":
        options = {"project": str(tsconfig)}

    result = TscPlugin().check([str(js_file)], options)

    assert_that(_tsc_codes(result)).is_empty()
    assert_that(result.success).is_true()
    assert_that(sorted(p.name for p in tmp_path.rglob("*.tsbuildinfo"))).is_empty()
    assert_that(sorted(p.name for p in tmp_path.rglob(".lintro-tsc-*"))).is_empty()


@pytest.mark.parametrize("run", ["use_project_files", "project", "default"])
def test_nested_symlinked_tsconfig_governs_its_link_directory(
    tmp_path: Path,
    run: str,
) -> None:
    """A nested symlinked tsconfig governs the directory of the link.

    ``plain/tsconfig.json`` links to ``plain/settings/common.json``. Native
    ``tsc -p plain/tsconfig.json`` selects ``plain/*.ts`` and reports
    TS2322 in ``plain/bad.ts``, so ``plain/ok.js`` belongs to that project,
    not to ``plain/settings``.

    Args:
        tmp_path: Temporary project root.
        run: How the run uses the tsconfig.
    """
    _write(tmp_path / "package.json", {"name": "app", "private": True})
    _write(tmp_path / "node_modules" / "dep" / "package.json", {"name": "dep"})
    plain = tmp_path / "plain"
    _write(
        plain / "settings" / "common.json",
        {
            "compilerOptions": {"checkJs": True, "noEmit": True},
            "include": ["*.js", "*.ts"],
        },
    )
    (plain / "tsconfig.json").symlink_to(Path("settings") / "common.json")
    js_file = _write(plain / "ok.js", "const ok = 1;\n")
    _write(plain / "bad.ts", _BAD_TS)
    _write(plain / "settings" / "fine.ts", "export const fine = 1;\n")
    options: dict[str, object] = {}
    if run == "use_project_files":
        options = {"use_project_files": True}
    elif run == "project":
        options = {"project": str(plain / "tsconfig.json")}

    result = TscPlugin().check([str(js_file)], options)

    assert_that(_issue_files(result)).is_equal_to(["bad.ts"])
    assert_that(_tsc_codes(result)).is_equal_to(["TS2322"])
    assert_that(result.success).is_false()


def test_root_link_to_nested_tsconfig_runs_both_projects(tmp_path: Path) -> None:
    """A root link and the nested tsconfig it points at are two projects.

    ``tsconfig.json`` links to ``pkg/tsconfig.json``. tsc resolves each
    path's ``include`` from its own directory, so the root link selects
    ``ok.js`` and ``pkg/tsconfig.json`` selects ``pkg/bad.js``. Both run,
    and TS2322 in ``pkg/bad.js`` is reported.

    Args:
        tmp_path: Temporary project root.
    """
    _write(tmp_path / "package.json", {"name": "app", "private": True})
    _write(tmp_path / "node_modules" / "dep" / "package.json", {"name": "dep"})
    _write(
        tmp_path / "pkg" / "tsconfig.json",
        {
            "compilerOptions": {"checkJs": True, "noEmit": True},
            "include": ["*.js", "*.ts"],
        },
    )
    (tmp_path / "tsconfig.json").symlink_to(Path("pkg") / "tsconfig.json")
    _write(tmp_path / "ok.js", "const ok = 1;\n")
    _write(
        tmp_path / "pkg" / "bad.js",
        '/** @type {number} */\nconst x = "oops";\nexport { x };\n',
    )

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(_issue_files(result)).is_equal_to(["bad.js"])
    assert_that(_tsc_codes(result)).is_equal_to(["TS2322"])
    assert_that(result.success).is_false()


def test_nested_symlinked_tsconfig_runs_as_linked_beside_a_sibling(
    tmp_path: Path,
) -> None:
    """A nested link keeps its directory when a sibling project also runs.

    ``plain/tsconfig.json`` links to ``plain/settings/common.json`` and
    ``other/tsconfig.json`` is a separate project. With inputs in both, the
    link still runs as ``plain/tsconfig.json`` and reports TS2322 in
    ``plain/bad.ts``, as ``tsc -p plain/tsconfig.json`` does.

    Args:
        tmp_path: Temporary project root.
    """
    _write(tmp_path / "package.json", {"name": "app", "private": True})
    _write(tmp_path / "node_modules" / "dep" / "package.json", {"name": "dep"})
    plain = tmp_path / "plain"
    _write(
        plain / "settings" / "common.json",
        {
            "compilerOptions": {"checkJs": True, "noEmit": True},
            "include": ["*.js", "*.ts"],
        },
    )
    (plain / "tsconfig.json").symlink_to(Path("settings") / "common.json")
    plain_js = _write(plain / "ok.js", "const ok = 1;\n")
    _write(plain / "bad.ts", _BAD_TS)
    _write(plain / "settings" / "fine.ts", "export const fine = 1;\n")
    _write(
        tmp_path / "other" / "tsconfig.json",
        {"compilerOptions": {"checkJs": True, "noEmit": True}},
    )
    other_js = _write(tmp_path / "other" / "ok.js", "const fine = 1;\n")

    result = TscPlugin().check(
        [str(plain_js), str(other_js)],
        {"use_project_files": True},
    )

    assert_that(_issue_files(result)).is_equal_to(["bad.ts"])
    assert_that(_tsc_codes(result)).is_equal_to(["TS2322"])
    assert_that(result.success).is_false()


def test_overlapping_root_link_reports_shared_error_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One error that two overlapping projects select is reported once.

    ``tsconfig.json`` links to ``pkg/tsconfig.json``, whose ``**/*.js``
    include selects ``pkg/bad.js`` from both directories. Each project
    reports TS2322 relative to its own directory; lintro rebases both to
    ``pkg/bad.js`` and counts the finding once. ``PWD`` names the project
    through a symlink, as a shell started in a linked directory does, which
    tsc 7 reads as its working directory.

    Args:
        tmp_path: Temporary directory holding the project.
        monkeypatch: Fixture restoring the working directory and ``PWD``.
    """
    root = tmp_path / "real"
    _write(root / "package.json", {"name": "app", "private": True})
    _write(root / "node_modules" / "dep" / "package.json", {"name": "dep"})
    _write(
        root / "pkg" / "tsconfig.json",
        {"compilerOptions": {"checkJs": True, "noEmit": True}, "include": ["**/*.js"]},
    )
    (root / "tsconfig.json").symlink_to(Path("pkg") / "tsconfig.json")
    _write(root / "ok.js", "const ok = 1;\n")
    _write(root / "pkg" / "bad.js", '/** @type {number} */ const x="oops";\n')
    # Deeper than the project, like ``/tmp`` for ``/private/tmp`` on macOS,
    # so a path printed relative to the link cannot land on the right file.
    link = tmp_path / "linked" / "here"
    link.parent.mkdir()
    link.symlink_to(root, target_is_directory=True)
    monkeypatch.chdir(root)
    monkeypatch.setenv("PWD", str(link))

    result = TscPlugin().check(["."], {})

    issues = result.issues or []
    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(1)
    assert_that([(Path(i.file).as_posix(), i.get_code()) for i in issues]).is_equal_to(
        [("pkg/bad.js", "TS2322")],
    )
    assert_that({i.file for i in issues}).is_length(1)


def test_referenced_build_link_keeps_its_directory(tmp_path: Path) -> None:
    """A referenced config link selects files from the link's directory.

    The root references ``pkg/tsconfig.build.json``, a link to
    ``cfg/common.json`` whose ``include`` is ``*.js``. tsc reads it from
    ``pkg/`` and reports TS2322 in ``pkg/bad.js``; resolving the reference
    to ``cfg/`` selected nothing and the run passed.

    Args:
        tmp_path: Temporary project root.
    """
    _write(tmp_path / "package.json", {"name": "app", "private": True})
    _write(tmp_path / "node_modules" / "dep" / "package.json", {"name": "dep"})
    _write(
        tmp_path / "tsconfig.json",
        {"files": [], "references": [{"path": "./pkg/tsconfig.build.json"}]},
    )
    _write(
        tmp_path / "cfg" / "common.json",
        {"compilerOptions": {"composite": True, "checkJs": True}, "include": ["*.js"]},
    )
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "tsconfig.build.json").symlink_to(
        Path("..") / "cfg" / "common.json",
    )
    _write(tmp_path / "pkg" / "bad.js", '/** @type {number} */ const x="oops";\n')

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(result.success).is_false()
    assert_that(
        [(Path(i.file).as_posix(), i.get_code()) for i in result.issues or []],
    ).is_equal_to([("pkg/bad.js", "TS2322")])


def test_linked_directory_project_wins_over_shallower_written_sibling(
    tmp_path: Path,
) -> None:
    """A project reached through a linked directory keeps its own files.

    The root references ``lib``, a link to ``packages/lib``, whose config
    sets ``checkJs``. ``packages/tsconfig.json`` sets ``checkJs: false``.
    ``lib`` and ``packages`` are the same depth as written, but
    ``lib/tsconfig.json`` governs ``packages/lib``, which is deeper, so it
    keeps ``bad.js`` and TS2322 is reported at ``lib/bad.js``, as ``tsc -p
    lib`` reports it. Sorting by written depth handed ``bad.js`` to the
    ``packages`` config, which dropped it, and tsc never ran. tsc 6 prints
    the path relative to the resolved directory it runs in, so rebasing it
    from ``lib`` named a file outside the project.

    Args:
        tmp_path: Temporary project root.
    """
    _write(tmp_path / "package.json", {"name": "app", "private": True})
    _write(tmp_path / "node_modules" / "dep" / "package.json", {"name": "dep"})
    _write(tmp_path / "tsconfig.json", {"files": [], "references": [{"path": "./lib"}]})
    _write(
        tmp_path / "packages" / "tsconfig.json",
        {"compilerOptions": {"checkJs": False}},
    )
    _write(
        tmp_path / "packages" / "lib" / "tsconfig.json",
        {"compilerOptions": {"composite": True, "checkJs": True}, "include": ["*.js"]},
    )
    _write(
        tmp_path / "packages" / "lib" / "bad.js",
        '/** @type {number} */ const x="oops";\n',
    )
    (tmp_path / "lib").symlink_to(Path("packages") / "lib", target_is_directory=True)

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(result.success).is_false()
    assert_that(
        [(Path(i.file).as_posix(), i.get_code()) for i in result.issues or []],
    ).is_equal_to([("lib/bad.js", "TS2322")])


def _write_linked_workspace(tmp_path: Path, *, overlap: bool) -> Path:
    """Write a workspace under ``real_ws`` and return ``ws_link`` to it.

    ``pkg/tsconfig.json`` selects ``pkg/bad.js``. With *overlap*, the root
    ``tsconfig.json`` links to it, so the root project selects the same file;
    without it, a clean sibling ``other`` project runs beside ``pkg``. Either
    way more than one project runs.

    Args:
        tmp_path: Temporary directory holding the workspace and its link.
        overlap: Whether a root project also selects ``pkg/bad.js``.

    Returns:
        The symlinked workspace directory.
    """
    real = tmp_path / "real_ws"
    _write(real / "package.json", {"name": "app", "private": True})
    _write(real / "node_modules" / "dep" / "package.json", {"name": "dep"})
    _write(
        real / "pkg" / "tsconfig.json",
        {"compilerOptions": {"checkJs": True, "noEmit": True}, "include": ["**/*.js"]},
    )
    if overlap:
        (real / "tsconfig.json").symlink_to(Path("pkg") / "tsconfig.json")
        _write(real / "ok.js", "const ok = 1;\n")
    else:
        _write(
            real / "other" / "tsconfig.json",
            {"compilerOptions": {"checkJs": True, "noEmit": True}},
        )
        _write(real / "other" / "ok.js", "const ok = 1;\n")
    _write(real / "pkg" / "bad.js", '/** @type {number} */ const x="oops";\n')
    link = tmp_path / "ws_link"
    link.symlink_to(real, target_is_directory=True)
    return link


@pytest.mark.parametrize("overlap", [False, True], ids=["sub-project", "overlap"])
def test_symlinked_workspace_reports_paths_inside_it(
    tmp_path: Path,
    overlap: bool,
) -> None:
    """A run on a symlinked workspace reports paths inside the workspace.

    lintro is pointed at ``ws_link``, a link to ``real_ws``, so the
    invocation directory keeps the link. tsc runs in the resolved project
    directory, so its paths are rebased against the resolved workspace too;
    rebasing them against the link named ``../real_ws/pkg/bad.js``. With
    overlapping projects the finding is still counted once.

    Args:
        tmp_path: Temporary directory holding the workspace and its link.
        overlap: Whether a root project also selects ``pkg/bad.js``.
    """
    link = _write_linked_workspace(tmp_path, overlap=overlap)

    result = TscPlugin().check([str(link)], {})

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(1)
    assert_that(
        [(Path(i.file).as_posix(), i.get_code()) for i in result.issues or []],
    ).is_equal_to([("pkg/bad.js", "TS2322")])
