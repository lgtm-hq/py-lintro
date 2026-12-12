"""Coverage must be certified before it may prune acknowledgements (#3610).

A result that names ``inspected_paths`` while its findings may be partial
would remove entries for findings it silently dropped. These tests build
results that pass every earlier completeness check (``inspected_files=True``
and an issue count matching the parsed findings), so only the certification
guard can keep the entries. Legacy producers that never set ``inspected_paths``
(the per-file runner and commitlint) must keep baselining as before.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli import cli
from lintro.models.core.run_artifact import RunArtifact
from lintro.models.core.tool_outcome import Checked, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.ruff.ruff_issue import RuffIssue
from lintro.utils.fingerprint_baseline import (
    baseline_incomplete_reason,
    maintain_baseline,
    prune_refusal_reason,
    snapshot,
)


def _covered_clean(
    root: Path,
    *,
    findings_complete: bool,
    uninspected_codes: frozenset[str] = frozenset(),
) -> ToolResult:
    """Build a clean Ruff result claiming exact coverage of ``src/a.py``.

    Args:
        root: Workspace root the coverage path lives under.
        findings_complete: Whether the producer certifies its findings.
        uninspected_codes: Codes the producer names as outside its coverage.

    Returns:
        A result every earlier baseline completeness check accepts.
    """
    return ToolResult(
        name="ruff",
        success=True,
        issues=[],
        issues_count=0,
        inspected_files=True,
        findings_complete=findings_complete,
        inspected_paths=frozenset({str(root / "src/a.py")}),
        uninspected_codes=uninspected_codes,
    )


def _legacy_clean(name: str) -> ToolResult:
    """Build a clean result shaped like a producer that never certifies.

    The per-file runner (``lintro/tools/core/check_runner.py``) and commitlint
    both return a checked, inspected, clean verdict with ``findings_complete``
    left False and no ``inspected_paths``.

    Args:
        name: Tool name for the result.

    Returns:
        The legacy producer's clean result.
    """
    return ToolResult.from_outcome(
        ToolOutcome(
            execution=Checked(success=True, inspected_files=True),
            issues_count=0,
        ),
        name=name,
        findings_complete=False,
        inspected_paths=None,
        issues=[],
    )


def test_uncertified_coverage_keeps_existing_entries(
    tmp_path: Path,
    dirty_result: ToolResult,
) -> None:
    """A known-partial result with exact coverage removes nothing on prune."""
    previous = snapshot([dirty_result], root=tmp_path)
    partial = _covered_clean(tmp_path, findings_complete=False)
    assert_that(baseline_incomplete_reason(partial)).is_none()

    updated = maintain_baseline(
        previous,
        snapshot([partial], root=tmp_path),
        results=[partial],
        root=tmp_path,
        prune=True,
    )

    assert_that(previous.entries).is_not_empty()
    assert_that(updated.entries).is_equal_to(previous.entries)
    assert_that(prune_refusal_reason(partial)).contains("without certifying")


@pytest.mark.parametrize(
    ("findings_complete", "uninspected_codes", "remaining_codes"),
    [
        pytest.param(True, frozenset(), [], id="findings-complete"),
        pytest.param(False, frozenset({"FORMAT"}), ["FORMAT"], id="uninspected"),
    ],
)
def test_certified_coverage_still_prunes(
    tmp_path: Path,
    finding: RuffIssue,
    findings_complete: bool,
    uninspected_codes: frozenset[str],
    remaining_codes: list[str],
) -> None:
    """Either form of certification lets covered entries be pruned."""
    previous = snapshot(
        [
            ToolResult(
                name="ruff",
                success=False,
                issues=[finding, replace(finding, code="FORMAT")],
                issues_count=2,
                inspected_files=True,
                findings_complete=True,
            ),
        ],
        root=tmp_path,
    )
    covered = _covered_clean(
        tmp_path,
        findings_complete=findings_complete,
        uninspected_codes=uninspected_codes,
    )
    assert_that(prune_refusal_reason(covered)).is_none()

    updated = maintain_baseline(
        previous,
        snapshot([covered], root=tmp_path),
        results=[covered],
        root=tmp_path,
        prune=True,
    )

    assert_that([entry.code for entry in updated.entries]).is_equal_to(
        remaining_codes,
    )


@pytest.mark.parametrize("name", ["shellcheck", "commitlint"])
def test_legacy_clean_results_are_unaffected_by_the_guard(name: str) -> None:
    """Producers that never set coverage stay baselineable and never prune."""
    result = _legacy_clean(name)

    assert_that(baseline_incomplete_reason(result)).is_none()
    assert_that(prune_refusal_reason(result)).is_none()


def test_baseline_create_accepts_clean_per_file_tool_and_commitlint(
    workspace: Path,
    dirty_result: ToolResult,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``lintro baseline create`` still succeeds beside uncertified clean tools."""
    monkeypatch.setattr(
        "lintro.cli_utils.commands.baseline.execute_run",
        lambda **_: RunArtifact(
            workspace_root=workspace,
            tool_results=[
                dirty_result,
                _legacy_clean("shellcheck"),
                _legacy_clean("commitlint"),
            ],
        ),
    )

    result = CliRunner().invoke(
        cli,
        ["baseline", "create", "--tools", "ruff,shellcheck,commitlint"],
    )

    assert_that(result.exit_code).described_as(result.output).is_zero()
    written = json.loads((workspace / ".lintro-baseline.json").read_text())
    assert_that(
        [(entry["tool"], entry["code"]) for entry in written["entries"]],
    ).is_equal_to([("ruff", "F401")])
