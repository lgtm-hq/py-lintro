"""Unit tests for tsc ``checkJs`` gating around dependency install (#1185).

Real tsc coverage of the gating lives in
``tests/integration/tools/tsc/test_checkjs.py``. These tests cover the part a
real tsc run cannot reach: gating is decided again once ``--auto-install`` has
made an npm ``extends`` parent resolvable.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.tools.tsc.definition import TscPlugin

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
