"""Real-pylint baseline certification (#3699).

These run the installed ``pylint`` binary: a finished run over every file
certifies its findings and ``lintro baseline create`` records them, while a
run pylint could not finish (an unreadable file) certifies nothing.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli import cli
from lintro.config.config_loader import clear_config_cache
from lintro.tools.pylint.definition import PylintPlugin
from lintro.utils.fingerprint_baseline import baseline_incomplete_reason
from tests.integration._tools import require_tool

pytestmark = require_tool("pylint")

#: Runs only the checks these tests look for, from the project's own config.
_PYLINT_CONFIG = (
    "[tool.pylint.main]\n"
    'disable = ["all"]\n'
    'enable = ["unused-import", "syntax-error"]\n'
)


@pytest.fixture
def pylint_project(workspace: Path) -> Path:
    """Configure pylint in the workspace and add one unused import.

    Args:
        workspace: Invocation root, with automatic installs disabled.

    Returns:
        The workspace.
    """
    (workspace / "pyproject.toml").write_text(_PYLINT_CONFIG, encoding="utf-8")
    (workspace / "app.py").write_text('"""App."""\n\nimport os\n', encoding="utf-8")
    clear_config_cache()
    return workspace


def test_real_finished_run_certifies_its_findings(pylint_project: Path) -> None:
    """Pylint's findings over every handed file are complete and baselineable."""
    result = PylintPlugin().check([str(pylint_project)], {})

    assert_that([issue.get_code() for issue in result.issues]).is_equal_to(["W0611"])
    assert_that(result.success).is_false()
    assert_that(result.findings_complete).is_true()
    assert_that(baseline_incomplete_reason(result)).is_none()


def test_lintro_baseline_create_records_real_pylint_findings(
    pylint_project: Path,
) -> None:
    """``lintro baseline create --tools pylint`` writes the real finding."""
    created = CliRunner().invoke(cli, ["baseline", "create", "--tools", "pylint"])

    assert_that(created.exit_code).described_as(created.output).is_zero()
    written = json.loads((pylint_project / ".lintro-baseline.json").read_text())
    assert_that(
        [(entry["tool"], entry["file"], entry["code"]) for entry in written["entries"]],
    ).is_equal_to([("pylint", "app.py", "W0611")])


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs a file the current user cannot read",
)
def test_real_unreadable_file_leaves_findings_incomplete(pylint_project: Path) -> None:
    """Pylint reports ``F0010`` for a file it cannot load, so nothing is certified."""
    locked = pylint_project / "locked.py"
    locked.write_text('"""Locked."""\n', encoding="utf-8")
    locked.chmod(0)
    try:
        result = PylintPlugin().check([str(pylint_project)], {})
    finally:
        locked.chmod(0o644)

    assert_that([issue.get_code() for issue in result.issues]).contains("F0010")
    assert_that(result.execution_failed).is_true()
    assert_that(result.findings_complete).is_false()
    assert_that(baseline_incomplete_reason(result)).is_equal_to(
        "tool execution failed",
    )
