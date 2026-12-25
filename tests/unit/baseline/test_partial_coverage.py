"""A partial Semgrep scan applies a baseline but never changes one (#3613).

A fixpoint timeout, or coverage loss under ``semgrep:incomplete=warn``, leaves
pass or fail to the findings. Findings already acknowledged must therefore stay
suppressed, while nothing about the scan may be written to or pruned from the
baseline. Each result is built by the real plugin from captured Semgrep
reports; only the subprocess is doubled.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli import cli
from lintro.enums.action import Action
from lintro.models.core.run_artifact import RunArtifact
from lintro.models.core.tool_result import ToolResult
from lintro.plugins.subprocess_executor import SubprocessResult
from lintro.tools.semgrep.definition import SemgrepPlugin
from lintro.utils.execution.baseline_filter import apply_baseline
from lintro.utils.fingerprint_baseline import prune_refusal_reason, snapshot
from lintro.utils.meaningful_run import baseline_is_eligible
from lintro.utils.tool_metadata import tool_notes

_FIXTURES = Path(__file__).parents[1] / "tools" / "semgrep" / "fixtures"

#: Every way a scan is partial yet leaves the verdict to its findings.
_PARTIAL = [
    ("partial_parsing", "warn"),
    ("fixpoint_timeout", "warn"),
    ("fixpoint_timeout", "fail"),
]


def _report(name: str) -> dict[str, Any]:
    """Load a captured Semgrep report with one finding.

    Args:
        name: Fixture name without extension.

    Returns:
        The decoded report.
    """
    data: dict[str, Any] = json.loads((_FIXTURES / f"{name}.json").read_text())
    return data


def _complete(report: dict[str, Any]) -> dict[str, Any]:
    """Return the report as a scan that analysed everything would print it.

    Args:
        report: A partial report.

    Returns:
        A copy without its errors and profiling data.
    """
    complete = copy.deepcopy(report)
    complete["errors"] = []
    complete.pop("time", None)
    return complete


def _scan(workspace: Path, report: dict[str, Any], mode: str = "fail") -> ToolResult:
    """Run the real Semgrep plugin against a report.

    Args:
        workspace: Invocation root; the report's scanned files are created.
        report: What Semgrep prints.
        mode: The ``incomplete`` option.

    Returns:
        The plugin's ToolResult.
    """
    for name in report["paths"]["scanned"]:
        (workspace / name).write_text("x = 1\n", encoding="utf-8")
    raw = json.dumps(report)
    plugin = SemgrepPlugin()
    with patch.object(
        plugin,
        "_run_subprocess_result",
        return_value=SubprocessResult(0, raw, "", raw),
    ):
        return plugin.check([str(workspace)], {"incomplete": mode})


def _artifact(workspace: Path, result: ToolResult, *, detail: bool) -> RunArtifact:
    """Wrap one result as a finished, failing check run.

    Args:
        workspace: Invocation root.
        result: The tool result.
        detail: Whether detailed exit codes are on.

    Returns:
        The run artifact before the baseline is applied.
    """
    return RunArtifact(
        tool_results=[result],
        workspace_root=workspace,
        total_issues=result.issues_count,
        exit_code=1,
        exit_code_detail=detail,
    )


@pytest.mark.parametrize("detail", [False, True], ids=["default", "detail"])
@pytest.mark.parametrize(("name", "mode"), _PARTIAL)
def test_partial_scan_keeps_acknowledged_findings_suppressed(
    workspace: Path,
    name: str,
    mode: str,
    detail: bool,
) -> None:
    """An existing acknowledgement still turns the partial run green.

    Args:
        workspace: Invocation root.
        name: Captured report.
        mode: The ``incomplete`` option.
        detail: Whether detailed exit codes are on.
    """
    baseline = snapshot(
        [_scan(workspace, _complete(_report(name)))],
        root=workspace,
    )
    artifact = _artifact(
        workspace,
        _scan(workspace, _report(name), mode),
        detail=detail,
    )

    apply_baseline(artifact, baseline)

    filtered = artifact.tool_results[0]
    assert_that(artifact.exit_code).is_zero()
    assert_that(filtered.success).is_true()
    assert_that(filtered.issues).is_empty()
    assert_that(filtered.baselined_count).is_equal_to(1)
    # The gap is still reported: only the acknowledged finding went away.
    assert_that(filtered.findings_complete).is_false()
    assert_that(filtered.inspected_files).is_none()
    assert_that(len(tool_notes(filtered.metadata))).is_greater_than(1)


@pytest.mark.parametrize(("name", "mode"), _PARTIAL)
def test_partial_scan_still_fails_on_a_new_finding(
    workspace: Path,
    name: str,
    mode: str,
) -> None:
    """Only acknowledged occurrences are suppressed.

    Args:
        workspace: Invocation root.
        name: Captured report.
        mode: The ``incomplete`` option.
    """
    baseline = snapshot(
        [_scan(workspace, _complete(_report(name)))],
        root=workspace,
    )
    report = _report(name)
    report["results"].append({**report["results"][0], "check_id": "new-rule"})
    artifact = _artifact(workspace, _scan(workspace, report, mode), detail=True)

    apply_baseline(artifact, baseline)

    assert_that(artifact.exit_code).is_equal_to(1)
    assert_that(artifact.tool_results[0].issues).is_length(1)
    assert_that(artifact.tool_results[0].baselined_count).is_equal_to(1)


def test_failing_coverage_loss_applies_no_baseline(workspace: Path) -> None:
    """Under ``incomplete=fail`` the run fails with every finding shown.

    Args:
        workspace: Invocation root.
    """
    report = _report("partial_parsing")
    baseline = snapshot([_scan(workspace, _complete(report))], root=workspace)
    artifact = _artifact(workspace, _scan(workspace, report), detail=True)

    apply_baseline(artifact, baseline)

    assert_that(artifact.exit_code).is_equal_to(3)
    assert_that(artifact.tool_results[0].issues).is_length(1)
    assert_that(artifact.tool_results[0].baselined_count).is_zero()


@pytest.mark.parametrize(("name", "mode"), _PARTIAL)
def test_partial_scan_is_not_evidence_for_the_baseline(
    workspace: Path,
    name: str,
    mode: str,
) -> None:
    """No snapshot, prune or severity delta is taken from a partial scan.

    Args:
        workspace: Invocation root.
        name: Captured report.
        mode: The ``incomplete`` option.
    """
    result = _scan(workspace, _report(name), mode)

    assert_that(snapshot([result], root=workspace).entries).is_empty()
    assert_that(prune_refusal_reason(result)).is_not_none()
    assert_that(
        baseline_is_eligible(
            action=Action.CHECK,
            dry_run_preview=False,
            tool_results=[result],
        ),
    ).is_false()


@pytest.mark.parametrize("command", ["create", "update", "prune"])
@pytest.mark.parametrize(("name", "mode"), _PARTIAL)
def test_baseline_commands_refuse_a_partial_scan(
    workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    mode: str,
    command: str,
) -> None:
    """``lintro baseline`` leaves the file as it was.

    Args:
        workspace: Invocation root.
        monkeypatch: Supplies the scan's result.
        name: Captured report.
        mode: The ``incomplete`` option.
        command: Baseline subcommand that would write.
    """
    path = workspace / ".lintro-baseline.json"
    results = [_scan(workspace, _complete(_report(name)))]
    monkeypatch.setattr(
        "lintro.cli_utils.commands.baseline.execute_run",
        lambda **_: RunArtifact(workspace_root=workspace, tool_results=list(results)),
    )
    if command != "create":
        CliRunner().invoke(cli, ["baseline", "create", "--tools", "semgrep"])
    before = path.read_text() if path.exists() else None
    results[:] = [_scan(workspace, _report(name), mode)]

    outcome = CliRunner().invoke(cli, ["baseline", command, "--tools", "semgrep"])

    assert_that(outcome.exit_code).is_not_zero()
    assert_that(outcome.output).contains("Baseline unchanged")
    assert_that(path.read_text() if path.exists() else None).is_equal_to(before)
