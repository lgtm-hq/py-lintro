"""Unit tests for tsc ``checkJs`` gating that a real tsc run cannot reach (#1185).

Real tsc coverage of the gating lives in
``tests/integration/tools/tsc/test_checkjs.py``. These tests cover gating
decided again once ``--auto-install`` has made an npm ``extends`` parent
resolvable, and the fallbacks of the scoped-tsconfig narrowing.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.models.core.subprocess_result import SubprocessResult
from lintro.tools.ts_checker.execution import _narrow_scoped_project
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
    ],
    ids=["tsc-fails", "invalid-json", "no-files-list"],
)
def test_narrowing_falls_back_to_native_project(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
    show_config: SubprocessResult,
) -> None:
    """When tsc cannot list the files, the scoped tsconfig runs unchanged.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary project directory.
        show_config: What the ``--showConfig`` call returns.
    """
    info = _scoped_info(tmp_path, {"checkJs": True})

    with patch.object(tsc_plugin, "_run_subprocess_result", return_value=show_config):
        narrowed = _narrow_scoped_project(
            tsc_plugin,
            info,
            dropped=frozenset({str(tmp_path / "bad.js")}),
            timeout=5,
        )

    assert_that(narrowed).is_none()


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
    listing = json.dumps({"files": ["./ok.js", "./plain/bad.js", "./other.js"]})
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

    assert_that(narrowed).is_equal_to(
        [str(tmp_path / "ok.js"), str(tmp_path / "other.js")],
    )
