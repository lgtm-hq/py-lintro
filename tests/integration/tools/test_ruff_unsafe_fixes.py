"""Real Ruff: ``lintro fmt`` applies unsafe fixes only on opt-in (#3745).

``F401`` (unused import) has a safe fix; ``F841`` (unused local assignment)
has only an unsafe one. Each test drives the sequence ``lintro fmt`` runs:
fingerprint, fix, verify the changed files, fold.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.models.core.tool_result import ToolResult
from lintro.tools.core.verify_pass import (
    capture_verify_baseline,
    fold_verify_results,
    resolve_verify_scope,
    run_verify_pass,
)
from lintro.tools.ruff.definition import RuffPlugin
from tests.integration._tools import require_tool

pytestmark = require_tool("ruff")

SOURCE = "import os\n\n\ndef f():\n    x = 1\n    return 2\n"


def _fmt(root: Path, unsafe_fixes: bool | None) -> ToolResult:
    """Run Ruff's fix and the verify pass over ``root``, then fold.

    Args:
        root: Project directory handed to the run.
        unsafe_fixes: Lintro's ``unsafe_fixes`` option, or None to leave it
            unset, as ``[tool.lintro.ruff]`` sets it.

    Returns:
        The folded result ``lintro fmt`` reports for Ruff.
    """
    baseline = capture_verify_baseline(
        tools_to_run=["ruff"],
        paths=[str(root)],
        exclude=None,
        include_venv=False,
    )
    plugin = RuffPlugin()
    plugin.set_options(unsafe_fixes=unsafe_fixes)
    results = [plugin.fix([str(root)], {})]
    scope = resolve_verify_scope(baseline)
    outcomes = run_verify_pass(
        tools_to_run=["ruff"],
        scope=scope,
        configure=lambda tool_name: RuffPlugin(),
    )
    fold_verify_results(mutation_results=results, verify_results=outcomes, scope=scope)
    return results[0]


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a project whose own Ruff config the run reads.

    Args:
        tmp_path: Temporary directory.
        monkeypatch: Environment and working-directory isolation.

    Returns:
        The project directory, holding ``ruff.toml`` and ``example.py``.
    """
    (tmp_path / "example.py").write_text(SOURCE)
    (tmp_path / "ruff.toml").write_text('[lint]\nselect = ["F401", "F841"]\n')
    monkeypatch.chdir(tmp_path)
    # Test mode would pass ``--isolated`` and hide the project's Ruff config.
    monkeypatch.delenv("LINTRO_TEST_MODE", raising=False)
    monkeypatch.delenv("RUFF_UNSAFE_FIXES", raising=False)
    monkeypatch.setenv("LINTRO_SKIP_CONFIG_INJECTION", "1")
    return tmp_path


@pytest.mark.parametrize(
    ("ruff_setting", "lintro_setting", "unsafe_applied"),
    [
        pytest.param(None, None, False, id="default-safe-only"),
        pytest.param(None, True, True, id="lintro-opt-in"),
        pytest.param(True, None, True, id="ruff-config-opt-in"),
        pytest.param(True, False, False, id="lintro-off-wins"),
        pytest.param(False, True, True, id="lintro-on-wins"),
    ],
)
def test_fmt_applies_unsafe_fixes_only_when_opted_in(
    project: Path,
    ruff_setting: bool | None,
    lintro_setting: bool | None,
    unsafe_applied: bool,
) -> None:
    """F401 is always fixed; F841 only when lintro or Ruff's config opts in.

    A lintro ``unsafe_fixes`` option overrides Ruff's own ``unsafe-fixes``
    setting; left unset, Ruff's setting decides.

    Args:
        project: Project holding the file and its Ruff config.
        ruff_setting: Ruff's own ``unsafe-fixes`` value, or None to omit it.
        lintro_setting: Lintro's ``unsafe_fixes`` option, or None to omit it.
        unsafe_applied: Whether the unsafe F841 fix should reach the file.
    """
    if ruff_setting is not None:
        config = project / "ruff.toml"
        setting = f"unsafe-fixes = {str(ruff_setting).lower()}\n"
        config.write_text(setting + config.read_text())

    folded = _fmt(project, lintro_setting)

    source = (project / "example.py").read_text()
    assert_that(source).does_not_contain("import os")
    assert_that("x = 1" in source).is_equal_to(not unsafe_applied)
    remaining = [] if unsafe_applied else ["F841"]
    assert_that(folded.issues).extracting("code").is_equal_to(remaining)
    assert_that(folded.issues).extracting("fixable").is_equal_to(
        [False] * len(remaining),
    )
    assert_that(
        (
            folded.initial_issues_count,
            folded.fixed_issues_count,
            folded.remaining_issues_count,
        ),
    ).is_equal_to((2, 2 - len(remaining), len(remaining)))
    assert_that(folded.success).is_equal_to(unsafe_applied)


@pytest.mark.parametrize("native_write", ["fix", "fix-only"])
def test_native_fix_setting_cannot_bypass_explicit_off(
    project: Path,
    native_write: str,
) -> None:
    """Ruff's own ``fix`` / ``fix-only`` cannot apply unsafe fixes lintro refused.

    With either set and ``unsafe-fixes = true`` in Ruff's config, a check that
    is not forced read-only rewrites the file before the fix pass runs, so
    the unsafe F841 fix lands and nothing is counted. Every read-only call
    passes ``--no-fix --no-fix-only`` and the fix pass ``--no-fix-only``.

    Args:
        project: Project holding the file and its Ruff config.
        native_write: The Ruff setting that makes ``ruff check`` write.
    """
    config = project / "ruff.toml"
    config.write_text(
        f"{native_write} = true\nunsafe-fixes = true\n" + config.read_text(),
    )

    folded = _fmt(project, False)

    source = (project / "example.py").read_text()
    assert_that(source).does_not_contain("import os")
    assert_that(source).contains("x = 1")
    assert_that(folded.issues).extracting("code", "fixable").is_equal_to(
        [("F841", False)],
    )
    assert_that(
        (
            folded.initial_issues_count,
            folded.fixed_issues_count,
            folded.remaining_issues_count,
        ),
    ).is_equal_to((2, 1, 1))


@pytest.mark.parametrize("native_write", ["fix", "fix-only"])
def test_check_never_writes_under_native_fix_setting(
    project: Path,
    native_write: str,
) -> None:
    """``lintro chk`` and the verify pass leave the file as it was.

    Args:
        project: Project holding the file and its Ruff config.
        native_write: The Ruff setting that makes ``ruff check`` write.
    """
    config = project / "ruff.toml"
    config.write_text(
        f"{native_write} = true\nunsafe-fixes = true\n" + config.read_text(),
    )

    result = RuffPlugin().check([str(project)], {"format_check": False})

    assert_that((project / "example.py").read_text()).is_equal_to(SOURCE)
    assert_that(result.issues).extracting("code").is_equal_to(["F401", "F841"])
