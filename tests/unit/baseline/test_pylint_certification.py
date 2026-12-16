"""pylint results are baselineable when, and only when, they are complete (#3699).

Each result comes from the real pylint plugin with only the pylint process
doubled, then goes through ``lintro baseline create``, the baseline filter,
or the duplicate-code ratchet, the same way the Bandit and Semgrep
certification tests do.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli import cli
from lintro.models.core.run_artifact import RunArtifact
from lintro.models.core.tool_result import ToolResult
from lintro.plugins.subprocess_executor import SubprocessResult
from lintro.tools.pylint.definition import PylintPlugin
from lintro.utils.duplicate_code import apply_duplicate_code_baseline
from lintro.utils.execution.baseline_filter import apply_baseline
from lintro.utils.fingerprint_baseline import snapshot


def _message(message_id: str, symbol: str, category: str, path: str) -> dict[str, Any]:
    """Build one json2 message.

    Args:
        message_id: pylint message id.
        symbol: Symbolic message name.
        category: pylint message category.
        path: File the message names, relative to where pylint ran.

    Returns:
        The message as pylint's json2 reporter prints it.
    """
    return {
        "type": category,
        "symbol": symbol,
        "message": f"{symbol} reported",
        "messageId": message_id,
        "line": 1,
        "column": 0,
        "path": path,
        "absolutePath": path,
    }


_UNUSED = _message("W0611", "unused-import", "warning", "app.py")
_DUPLICATE = _message("R0801", "duplicate-code", "refactor", "app.py")
_SYNTAX = _message("E0001", "syntax-error", "error", "broken.py")
_MISSING = _message("F0001", "fatal", "fatal", "gone.py")


def _pylint_result(
    workspace: Path,
    *,
    returncode: int,
    messages: list[dict[str, Any]],
) -> ToolResult:
    """Run the real pylint plugin over the workspace against a canned report.

    Args:
        workspace: Invocation root holding the Python files.
        returncode: pylint's exit status.
        messages: Messages the json2 report carries.

    Returns:
        The plugin's result.
    """
    (workspace / "app.py").write_text("import os\n", encoding="utf-8")
    (workspace / "broken.py").write_text("def f(:\n", encoding="utf-8")
    report = json.dumps({"messages": messages, "statistics": {"score": 5.0}})
    plugin = PylintPlugin()
    with patch.object(
        plugin,
        "_run_subprocess_result",
        return_value=SubprocessResult(returncode, report, "", report),
    ):
        return plugin.check([str(workspace)], {})


def _serve(
    monkeypatch: pytest.MonkeyPatch,
    workspace: Path,
    result: ToolResult,
) -> None:
    """Make ``lintro baseline`` scan return the given pylint result.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        workspace: Invocation root.
        result: The pylint result the scan produces.
    """
    monkeypatch.setattr(
        "lintro.cli_utils.commands.baseline.execute_run",
        lambda **_: RunArtifact(workspace_root=workspace, tool_results=[result]),
    )


def test_baseline_create_records_complete_pylint_findings(
    workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``lintro baseline create --tools pylint`` writes a snapshot of its findings."""
    result = _pylint_result(workspace, returncode=12, messages=[_UNUSED, _DUPLICATE])
    _serve(monkeypatch, workspace, result)

    created = CliRunner().invoke(cli, ["baseline", "create", "--tools", "pylint"])

    assert_that(created.exit_code).described_as(created.output).is_zero()
    written = json.loads((workspace / ".lintro-baseline.json").read_text())
    assert_that(
        sorted(
            (entry["tool"], entry["file"], entry["code"])
            for entry in written["entries"]
        ),
    ).is_equal_to([("pylint", "app.py", "R0801"), ("pylint", "app.py", "W0611")])


def test_baseline_create_refuses_an_incomplete_pylint_run(
    workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fatal message blocks the snapshot and names pylint's execution failure."""
    result = _pylint_result(workspace, returncode=5, messages=[_MISSING, _UNUSED])
    _serve(monkeypatch, workspace, result)

    created = CliRunner().invoke(cli, ["baseline", "create", "--tools", "pylint"])

    assert_that(created.exit_code).is_equal_to(1)
    assert_that(created.output).contains("pylint: tool execution failed")
    assert_that((workspace / ".lintro-baseline.json").exists()).is_false()


def test_baseline_filter_suppresses_acknowledged_pylint_findings(
    workspace: Path,
) -> None:
    """A snapshot of a complete run turns the same run green."""
    result = _pylint_result(workspace, returncode=4, messages=[_UNUSED])
    baseline = snapshot([result], root=workspace)
    artifact = RunArtifact(
        tool_results=[result],
        workspace_root=workspace,
        total_issues=1,
        exit_code=1,
    )

    apply_baseline(artifact, baseline)

    filtered = artifact.tool_results[0]
    assert_that(filtered.issues).is_empty()
    assert_that(filtered.baselined_count).is_equal_to(1)
    assert_that(filtered.success).is_true()
    assert_that(artifact.exit_code).is_zero()


def test_syntax_error_is_never_acknowledged(workspace: Path) -> None:
    """``E0001`` means pylint ran no other check on that file, so it stays visible."""
    result = _pylint_result(workspace, returncode=6, messages=[_SYNTAX, _UNUSED])

    baseline = snapshot([result], root=workspace)

    assert_that(result.findings_complete).is_true()
    assert_that([(entry.file, entry.code) for entry in baseline.entries]).is_equal_to(
        [("app.py", "W0611")],
    )


def test_duplicate_code_gate_judges_a_complete_run_control(workspace: Path) -> None:
    """Control: a complete run's ``R0801`` findings move to the ratchet verdict."""
    results = [
        _pylint_result(workspace, returncode=12, messages=[_UNUSED, _DUPLICATE]),
    ]

    verdict = apply_duplicate_code_baseline(results=results, baseline=0)

    assert_that(verdict).is_not_none()
    assert_that(verdict.count if verdict else None).is_equal_to(1)
    assert_that([issue.get_code() for issue in results[0].issues]).is_equal_to(
        ["W0611"],
    )


def test_duplicate_code_gate_gives_no_verdict_for_an_incomplete_run(
    workspace: Path,
) -> None:
    """A run that stopped short cannot report "within baseline".

    The ``R0801`` findings stay on the failing pylint result instead of being
    absorbed by a ratchet verdict computed over a partial file set.
    """
    results = [
        _pylint_result(workspace, returncode=9, messages=[_MISSING, _DUPLICATE]),
    ]

    verdict = apply_duplicate_code_baseline(results=results, baseline=5)

    assert_that(verdict).is_none()
    assert_that(results[0].success).is_false()
    assert_that([issue.get_code() for issue in results[0].issues]).is_equal_to(
        ["F0001", "R0801"],
    )
