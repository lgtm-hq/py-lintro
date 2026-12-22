"""Unit tests for tsc ``checkJs`` gating that a real tsc run cannot reach (#1185).

Real tsc coverage of the gating lives in
``tests/integration/tools/tsc/test_checkjs.py``. These tests cover gating
decided again once ``--auto-install`` has made an npm ``extends`` parent
resolvable, and the fallbacks of the scoped-tsconfig narrowing and of its private build info.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404 - the tests simulate a tsc timeout
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.models.core.subprocess_result import SubprocessResult
from lintro.tools.ts_checker.execution import (
    _as_is_project,
    _narrow_scoped_project,
    _native_project,
    _ScopedProjectError,
)
from lintro.tools.tsc.definition import TscPlugin
from lintro.utils.tsconfig_info import TsconfigInfo

_BAD_JS = "/** @type {number} */\nconst x = 'not-a-number';\nvoid x;\n"
_PARENT = "@example/shared-config"


def _write_project(root: Path) -> None:
    """Write a JS-only package whose tsconfig extends an uninstalled package.

    Args:
        root: Project directory.
    """
    (root / "package.json").write_text('{"name": "example"}', encoding="utf-8")
    (root / "tsconfig.json").write_text(
        json.dumps({"extends": f"{_PARENT}/tsconfig.json"}),
        encoding="utf-8",
    )
    (root / "index.js").write_text(_BAD_JS, encoding="utf-8")


def _installer(root: Path, *, check_js: bool) -> object:
    """Build an ``install_node_deps`` stand-in that installs the parent config.

    Args:
        root: Project directory the install writes ``node_modules`` into.
        check_js: ``checkJs`` value the installed parent config sets.

    Returns:
        A callable with the ``install_node_deps`` signature.
    """

    def install(cwd: Path) -> tuple[bool, str]:
        parent = root / "node_modules" / _PARENT / "tsconfig.json"
        parent.parent.mkdir(parents=True)
        parent.write_text(
            json.dumps({"compilerOptions": {"checkJs": check_js}}),
            encoding="utf-8",
        )
        return True, f"installed in {cwd}"

    return install


@pytest.mark.parametrize(
    ("check_js", "expect_no_files"),
    [(False, True), (True, False)],
    ids=["parent-disables-checkjs", "parent-enables-checkjs"],
)
def test_auto_install_regates_javascript(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
    check_js: bool,
    expect_no_files: bool,
) -> None:
    """After auto-install, the installed parent's checkJs decides the JS files.

    Before the install the ``extends`` target is missing, so the JavaScript
    is kept and the install runs. Afterwards gating runs again: a parent
    without checkJs drops the file and tsc never runs.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary project directory.
        check_js: ``checkJs`` value of the installed parent config.
        expect_no_files: Whether the run should end with no files to check.
    """
    _write_project(tmp_path)

    with (
        patch(
            "lintro.plugins.execution_preparation.verify_tool_version",
            return_value=None,
        ),
        patch(
            "lintro.utils.node_deps.install_node_deps",
            side_effect=_installer(tmp_path, check_js=check_js),
        ),
        patch.object(
            tsc_plugin,
            "_run_subprocess",
            return_value=(True, ""),
        ),
    ):
        result = tsc_plugin.check([str(tmp_path)], {"auto_install": True})

    assert_that(result.no_files).is_equal_to(expect_no_files)
    assert_that((tmp_path / "node_modules").is_dir()).is_true()


def _scoped_info(root: Path, compiler_options: dict[str, Any]) -> TsconfigInfo:
    """Build a scoped tsconfig whose ``include`` selects every JS file.

    Args:
        root: Project directory.
        compiler_options: Effective ``compilerOptions``.

    Returns:
        The tsconfig metadata.
    """
    return TsconfigInfo(
        path=root / "tsconfig.json",
        project_dir=root,
        include_patterns=["**/*.js"],
        compiler_options=compiler_options,
    )


def _show_config(returncode: int, stdout: str) -> SubprocessResult:
    """Build a ``--showConfig`` subprocess result.

    Args:
        returncode: Exit code.
        stdout: Standard output.

    Returns:
        The subprocess result.
    """
    return SubprocessResult(
        returncode=returncode,
        stdout=stdout,
        stderr="",
        output=stdout,
    )


def test_narrowing_skips_show_config_without_javascript_loading(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
) -> None:
    """Without allowJs or checkJs tsc selects no JavaScript, so nothing runs.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary project directory.
    """
    info = _scoped_info(tmp_path, {"strict": True})

    with patch.object(tsc_plugin, "_run_subprocess_result") as run:
        narrowed = _narrow_scoped_project(
            tsc_plugin,
            info,
            dropped=frozenset({str(tmp_path / "bad.js")}),
            timeout=5,
        )

    assert_that(narrowed).is_none()
    run.assert_not_called()


@pytest.mark.parametrize(
    "show_config",
    [
        _show_config(1, "error TS5083: Cannot read file"),
        _show_config(0, "not json"),
        _show_config(0, json.dumps({"compilerOptions": {}})),
        _show_config(
            0,
            json.dumps({"references": [{"path": "./a"}], "include": ["src"]}),
        ),
        _show_config(0, json.dumps({"references": []})),
    ],
    ids=[
        "tsc-fails",
        "invalid-json",
        "no-files-list",
        "references-with-include",
        "empty-references",
    ],
)
def test_narrowing_fails_closed_when_tsc_cannot_list_files(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
    show_config: SubprocessResult,
) -> None:
    """When tsc cannot list the files, narrowing fails instead of running as-is.

    Running the scoped tsconfig unchanged would check the dropped file.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary project directory.
        show_config: What the ``--showConfig`` call returns.
    """
    info = _scoped_info(tmp_path, {"checkJs": True})

    with (
        patch.object(
            tsc_plugin,
            "_run_subprocess_result",
            return_value=show_config,
        ),
        pytest.raises(_ScopedProjectError) as raised,
    ):
        _narrow_scoped_project(
            tsc_plugin,
            info,
            dropped=frozenset({str(tmp_path / "bad.js")}),
            timeout=5,
        )

    assert_that(raised.value.timed_out).is_false()
    assert_that(raised.value.message).contains("--showConfig")
    assert_that(raised.value.result(tsc_plugin).success).is_false()


def test_narrowing_reports_a_show_config_timeout(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
) -> None:
    """A ``--showConfig`` timeout surfaces as a timed-out result.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary project directory.
    """
    info = _scoped_info(tmp_path, {"checkJs": True})

    with (
        patch.object(
            tsc_plugin,
            "_run_subprocess_result",
            side_effect=subprocess.TimeoutExpired(cmd=["tsc"], timeout=5),
        ),
        pytest.raises(_ScopedProjectError) as raised,
    ):
        _narrow_scoped_project(
            tsc_plugin,
            info,
            dropped=frozenset({str(tmp_path / "bad.js")}),
            timeout=5,
        )

    assert_that(raised.value.timed_out).is_true()
    assert_that(raised.value.result(tsc_plugin).timed_out).is_true()


def test_narrowing_skips_show_config_without_dropped_files_or_opt_outs(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
) -> None:
    """No dropped input and no nested opt-out leaves nothing to narrow.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary project directory.
    """
    info = _scoped_info(tmp_path, {"checkJs": True})
    (tmp_path / "typed").mkdir()
    (tmp_path / "typed" / "tsconfig.json").write_text(
        json.dumps({"compilerOptions": {"checkJs": True}}),
        encoding="utf-8",
    )

    with patch.object(tsc_plugin, "_run_subprocess_result") as run:
        narrowed = _narrow_scoped_project(
            tsc_plugin,
            info,
            dropped=frozenset(),
            timeout=5,
        )

    assert_that(narrowed).is_none()
    run.assert_not_called()


def test_narrowing_drops_selected_javascript_of_nested_opt_out(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
) -> None:
    """A selected file is gated by the deepest nested tsconfig containing it.

    ``plain/`` disables checkJs, while ``plain/typed/`` inside it enables it
    again, so only ``plain/bad.js`` leaves the list.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary project directory.
    """
    info = _scoped_info(tmp_path, {"checkJs": True})
    for child, check_js in (("plain", False), ("plain/typed", True)):
        (tmp_path / child).mkdir(parents=True)
        (tmp_path / child / "tsconfig.json").write_text(
            json.dumps({"compilerOptions": {"allowJs": True, "checkJs": check_js}}),
            encoding="utf-8",
        )
    listing = json.dumps(
        {"files": ["./ok.js", "./plain/bad.js", "./plain/a.ts", "./plain/typed/b.js"]},
    )

    with patch.object(
        tsc_plugin,
        "_run_subprocess_result",
        return_value=_show_config(0, listing),
    ):
        narrowed = _narrow_scoped_project(
            tsc_plugin,
            info,
            dropped=frozenset(),
            timeout=5,
        )

    assert narrowed is not None
    assert_that(narrowed.files).is_equal_to(
        [
            str(tmp_path / "ok.js"),
            str(tmp_path / "plain" / "a.ts"),
            str(tmp_path / "plain" / "typed" / "b.js"),
        ],
    )


def test_narrowing_removes_dropped_files_from_native_selection(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
) -> None:
    """Dropped files leave the native list; the rest stay, in order.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary project directory.
    """
    info = _scoped_info(tmp_path, {"checkJs": True})
    listing = json.dumps(
        {
            "compilerOptions": {"checkJs": True, "incremental": True},
            "files": ["./ok.js", "./plain/bad.js", "./other.js"],
        },
    )
    dropped = frozenset({str(tmp_path / "plain" / "bad.js")})

    with patch.object(
        tsc_plugin,
        "_run_subprocess_result",
        return_value=_show_config(0, listing),
    ):
        narrowed = _narrow_scoped_project(
            tsc_plugin,
            info,
            dropped=dropped,
            timeout=5,
        )

    assert narrowed is not None
    assert_that(narrowed.files).is_equal_to(
        [str(tmp_path / "ok.js"), str(tmp_path / "other.js")],
    )
    assert_that(narrowed.compiler_options).is_equal_to(
        {"checkJs": True, "incremental": True},
    )


def test_native_selection_of_rootless_solution_is_empty(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
) -> None:
    """A solution listing without ``files`` selects no root file.

    tsc leaves out the empty ``files`` list of a ``files: []`` solution
    tsconfig, so the native selection runs as-is instead of failing.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary project directory.
    """
    info = _scoped_info(tmp_path, {"allowJs": True})
    (tmp_path / "plain").mkdir()
    (tmp_path / "plain" / "tsconfig.json").write_text(
        json.dumps({"compilerOptions": {"composite": True}}),
        encoding="utf-8",
    )
    listing = json.dumps(
        {"compilerOptions": {"allowJs": True}, "references": [{"path": "./plain"}]},
    )

    with patch.object(
        tsc_plugin,
        "_run_subprocess_result",
        return_value=_show_config(0, listing),
    ) as run:
        narrowed = _narrow_scoped_project(
            tsc_plugin,
            info,
            dropped=frozenset(),
            timeout=5,
        )

    run.assert_called_once()
    assert_that(narrowed).is_none()


def test_native_selection_without_compiler_options_keeps_them_unknown(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
) -> None:
    """A listing without ``compilerOptions`` leaves the options unknown.

    ``None`` lets the temp config fall back to lintro's resolver and its
    build-info guard instead of reading the options as empty.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary project directory.
    """
    info = _scoped_info(tmp_path, {"checkJs": True})
    listing = json.dumps({"files": ["./ok.js", "./plain/bad.js"]})

    with patch.object(
        tsc_plugin,
        "_run_subprocess_result",
        return_value=_show_config(0, listing),
    ):
        narrowed = _narrow_scoped_project(
            tsc_plugin,
            info,
            dropped=frozenset({str(tmp_path / "plain" / "bad.js")}),
            timeout=5,
        )

    assert narrowed is not None
    assert_that(narrowed.files).is_equal_to([str(tmp_path / "ok.js")])
    assert_that(narrowed.compiler_options).is_none()


@pytest.mark.parametrize(
    "listing",
    [
        {"files": None, "references": [{"path": "./plain"}]},
        {"references": [None]},
        {"references": [{"path": ""}]},
        {"references": [{"prepend": True}]},
    ],
    ids=["files-null", "null-reference", "empty-path", "missing-path"],
)
def test_malformed_rootless_solution_listing_fails_closed(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
    listing: dict[str, Any],
) -> None:
    """A listing is a rootless solution only with no ``files`` key at all.

    Every reference also needs a ``path``. Anything else fails instead of
    running the full parent project.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary project directory.
        listing: Malformed ``--showConfig`` output.
    """
    info = _scoped_info(tmp_path, {"allowJs": True})
    (tmp_path / "plain").mkdir()
    (tmp_path / "plain" / "tsconfig.json").write_text(
        json.dumps({"compilerOptions": {"composite": True}}),
        encoding="utf-8",
    )

    with (
        patch.object(
            tsc_plugin,
            "_run_subprocess_result",
            return_value=_show_config(0, json.dumps(listing)),
        ),
        pytest.raises(_ScopedProjectError) as raised,
    ):
        _narrow_scoped_project(
            tsc_plugin,
            info,
            dropped=frozenset(),
            timeout=5,
        )

    assert_that(raised.value.message).contains("--showConfig")


@pytest.mark.parametrize(
    ("compiler_options", "writes"),
    [({}, False), ({"incremental": True}, True), ({"composite": True}, True)],
    ids=["no-build-info", "incremental", "composite"],
)
def test_as_is_project_isolates_build_info_outside_the_project(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
    compiler_options: dict[str, Any],
    writes: bool,
) -> None:
    """A scoped tsconfig runs itself, with build info kept out of the project.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary project directory.
        compiler_options: Effective options of the scoped tsconfig.
        writes: Whether tsc would write build info for it.
    """
    info = _scoped_info(tmp_path, compiler_options)

    config = _as_is_project(tsc_plugin, info)
    try:
        assert_that(config.project_path).is_equal_to(str(info.path))
        assert_that(config.temp_tsconfig).is_none()
        if writes:
            assert config.build_info_file is not None
            assert_that(config.build_info_file.parent.is_dir()).is_true()
            assert_that(
                config.build_info_file.is_relative_to(tmp_path),
            ).is_false()
        else:
            assert_that(config.build_info_file).is_none()
    finally:
        config.cleanup(tsc_plugin)

    if config.build_info_file is not None:
        assert_that(config.build_info_file.parent.exists()).is_false()
    assert_that(list(tmp_path.iterdir())).is_empty()


def test_as_is_project_fails_when_build_info_cannot_be_isolated(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
) -> None:
    """Without a private build-info file the project fails, not the cache.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary project directory.
    """
    info = _scoped_info(tmp_path, {"incremental": True})

    with (
        patch(
            "lintro.tools.ts_checker.execution.tempfile.mkdtemp",
            side_effect=OSError("no space left"),
        ),
        pytest.raises(_ScopedProjectError) as raised,
    ):
        _as_is_project(tsc_plugin, info)

    assert_that(raised.value.message).contains("build-info", "not checked")
    assert_that(raised.value.timed_out).is_false()


@pytest.mark.parametrize(
    "project",
    [None, "other/tsconfig.json"],
    ids=["no_tsconfig", "other_project"],
)
def test_native_project_without_base_build_info_runs_as_given(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
    project: str | None,
) -> None:
    """A native run whose base tsconfig is not the one tsc runs is left as given.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary working directory.
        project: ``project`` option, or ``None`` for ``use_project_files``.
    """
    base = tmp_path / "tsconfig.json"
    base.write_text('{"compilerOptions": {"incremental": true}}', encoding="utf-8")

    config = _native_project(
        tsc_plugin,
        tmp_path,
        base_tsconfig=None if project is None else base,
        explicit_project=project,
    )

    assert_that(config.project_path).is_equal_to(project)
    assert_that(config.build_info_file).is_none()


def test_native_project_keeps_project_path_as_given(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
) -> None:
    """A ``project`` directory keeps its spelling and gets private build info.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary working directory.
    """
    base = tmp_path / "app" / "tsconfig.json"
    base.parent.mkdir()
    base.write_text('{"compilerOptions": {"composite": true}}', encoding="utf-8")

    config = _native_project(
        tsc_plugin,
        tmp_path,
        base_tsconfig=base,
        explicit_project="app",
    )
    try:
        assert_that(config.project_path).is_equal_to("app")
        assert_that(config.build_info_file).is_not_none()
    finally:
        config.cleanup(tsc_plugin)
