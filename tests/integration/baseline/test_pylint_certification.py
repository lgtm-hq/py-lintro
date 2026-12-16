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


def _native_project(workspace: Path, config: str, source: str) -> Path:
    """Write a pylint configuration and one module into the workspace.

    Args:
        workspace: Invocation root, with automatic installs disabled.
        config: Body of ``[tool.pylint.main]``.
        source: Contents of ``app.py``.

    Returns:
        The workspace.
    """
    (workspace / "pyproject.toml").write_text(
        f"[tool.pylint.main]\n{config}",
        encoding="utf-8",
    )
    (workspace / "app.py").write_text(source, encoding="utf-8")
    clear_config_cache()
    return workspace


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs a file the current user cannot read",
)
def test_real_unreadable_file_with_fatal_messages_disabled_is_incomplete(
    workspace: Path,
) -> None:
    """``disable = ["F"]`` hides ``F0010``; lintro still sees the unread file."""
    project = _native_project(
        workspace,
        'disable = ["F"]\n',
        '"""Doc."""\nimport os\n',
    )
    locked = project / "locked.py"
    locked.write_text('"""Doc."""\nX = 2\n', encoding="utf-8")
    locked.chmod(0)
    try:
        result = PylintPlugin().check([str(project)], {})
    finally:
        locked.chmod(0o644)

    assert_that([issue.get_code() for issue in result.issues]).contains("W0611")
    assert_that([issue.get_code() for issue in result.issues]).does_not_contain(
        "F0010",
    )
    assert_that(result.execution_failed).is_true()
    assert_that(result.findings_complete).is_false()
    assert_that(result.output).is_not_none().contains("locked.py")
    assert_that(baseline_incomplete_reason(result)).is_equal_to(
        "tool execution failed",
    )


def test_real_fail_on_gate_is_a_complete_lint_failure(workspace: Path) -> None:
    """``fail-on = locally-disabled`` exits 1 with I0011: detailed exit 1, not 3."""
    project = _native_project(
        workspace,
        'fail-on = ["locally-disabled"]\n',
        '"""Doc."""\n# pylint: disable=unused-import\nimport sys\n',
    )

    result = PylintPlugin().check([str(project)], {})
    checked = CliRunner().invoke(
        cli,
        ["chk", ".", "--tools", "pylint", "--exit-code-detail", "--yes"],
    )

    assert_that([issue.get_code() for issue in result.issues]).is_equal_to(["I0011"])
    assert_that(result.execution_failed).is_false()
    assert_that(result.findings_complete).is_true()
    assert_that(checked.exit_code).described_as(checked.output).is_equal_to(1)


def test_real_fail_under_gate_stays_a_failure_without_findings(
    workspace: Path,
) -> None:
    """A score of 5 under ``fail-under = 8`` fails, but is no crash or fatal."""
    project = _native_project(
        workspace,
        'evaluation = "5"\nfail-under = 8\n',
        '"""Doc."""\nX = 1\n',
    )

    result = PylintPlugin().check([str(project)], {})

    assert_that(result.issues).is_empty()
    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_false()
    assert_that(result.findings_complete).is_true()
    assert_that(result.output).is_not_none().contains("fail-under", "score 5.0")
    assert_that(baseline_incomplete_reason(result)).is_equal_to(
        "failed verdict is not explained by findings",
    )
