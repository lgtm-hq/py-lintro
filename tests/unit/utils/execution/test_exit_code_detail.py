"""Precedence of the opt-in detailed exit-code contract (#3611).

With ``detail`` on, a run exits 3 when any tool has no usable verdict, 1 for
findings only and 0 for a pass. With it off, the 0/1 contract is unchanged.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.enums.action import Action
from lintro.models.core.run_artifact import RunArtifact
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.ruff.ruff_issue import RuffIssue
from lintro.utils.execution.exit_codes import (
    EXIT_CODE_NO_VERDICT,
    aggregate_tool_results,
    determine_exit_code,
    has_no_verdict,
)
from lintro.utils.execution.run_aggregation import refresh_artifact
from lintro.utils.execution.run_context import RunContext


def _findings() -> ToolResult:
    """Return a complete verdict with one finding.

    Returns:
        A failed ruff result whose failure is explained by its finding.
    """
    issue = RuffIssue(file="src/a.py", line=7, code="F401", message="unused")
    return ToolResult(
        name="ruff",
        success=False,
        issues=[issue],
        issues_count=1,
        inspected_files=True,
    )


def _clean() -> ToolResult:
    """Return a complete, passing verdict.

    Returns:
        A successful result with no findings.
    """
    return ToolResult(name="black", success=True, inspected_files=True)


def _execution_failed() -> ToolResult:
    """Return a tool that crashed before giving a verdict.

    Returns:
        A failed result flagged as an execution failure.
    """
    return ToolResult(
        name="commitlint",
        success=False,
        execution_failed=True,
        output="Cannot find module '@commitlint/config-conventional'",
    )


def _timed_out() -> ToolResult:
    """Return a tool that ran out of time.

    Returns:
        A timed-out result.
    """
    return ToolResult(
        name="mypy",
        success=False,
        timed_out=True,
        inspected_files=False,
    )


def _skipped() -> ToolResult:
    """Return a deliberately skipped tool.

    Returns:
        A skipped result.
    """
    return ToolResult(
        name="tsc",
        success=True,
        skipped=True,
        skip_reason="no files",
        inspected_files=False,
    )


def _unavailable(*, strict: bool) -> ToolResult:
    """Return a tool that could not be found.

    Args:
        strict: Whether the strict missing-tool policy applied.

    Returns:
        An unavailable result, failing only under strict policy.
    """
    return ToolResult(
        name="hadolint",
        success=not strict,
        unavailable_reason="hadolint not found in PATH",
        inspected_files=False,
    )


def _downgraded_gap() -> ToolResult:
    """Return a coverage gap the user downgraded to a warning.

    Returns:
        A passing result that still reports unparsed output.
    """
    return ToolResult(
        name="semgrep",
        success=True,
        parse_failures_count=1,
        inspected_files=True,
    )


def _exit(results: list[ToolResult], *, detail: bool) -> int:
    """Resolve the check-mode exit code for *results*.

    Args:
        results: Tool results of one run.
        detail: Whether the detailed contract is on.

    Returns:
        The exit code the run resolves to.
    """
    total_issues, _, total_remaining = aggregate_tool_results(results, Action.CHECK)
    return determine_exit_code(
        Action.CHECK,
        results,
        total_issues,
        total_remaining,
        detail=detail,
    )


@pytest.mark.parametrize(
    ("factories", "detailed", "default"),
    [
        ([_findings, _execution_failed], 3, 1),
        ([_findings, _clean], 1, 1),
        ([_skipped, _clean], 0, 0),
        ([_timed_out], 3, 1),
        ([_findings, _timed_out], 3, 1),
        ([lambda: _unavailable(strict=True)], 3, 1),
        ([lambda: _unavailable(strict=False), _clean], 0, 0),
        ([_downgraded_gap], 0, 0),
        ([_downgraded_gap, _findings], 1, 1),
    ],
    ids=[
        "findings-and-no-verdict",
        "findings-only",
        "skipped",
        "timeout",
        "findings-and-timeout",
        "unavailable-strict",
        "unavailable-non-strict",
        "downgraded-warning",
        "downgraded-warning-and-findings",
    ],
)
def test_detailed_contract_precedence_and_unchanged_default(
    factories: list[Callable[[], ToolResult]],
    detailed: int,
    default: int,
) -> None:
    """3 wins over 1 with the flag; the same run keeps 0/1 without it.

    Args:
        factories: Builders for the tool results of one run.
        detailed: Expected exit code with the detailed contract on.
        default: Expected exit code with it off.
    """
    results = [factory() for factory in factories]

    assert_that(_exit(results, detail=True)).is_equal_to(detailed)
    assert_that(_exit(results, detail=False)).is_equal_to(default)


def test_fix_action_reports_no_verdict_before_remaining_count() -> None:
    """The detailed contract is decided before the fix residual is consulted."""
    results = [_timed_out(), _findings()]

    code = determine_exit_code(Action.FIX, results, 1, 0, detail=True)

    assert_that(code).is_equal_to(EXIT_CODE_NO_VERDICT)


@pytest.mark.parametrize(
    ("factory", "expected"),
    [
        (_findings, False),
        (_execution_failed, True),
        (_timed_out, True),
        (_skipped, False),
        (lambda: _unavailable(strict=True), True),
        (lambda: _unavailable(strict=False), False),
        (_downgraded_gap, False),
    ],
    ids=[
        "findings",
        "execution-failed",
        "timed-out",
        "skipped",
        "unavailable-strict",
        "unavailable-non-strict",
        "downgraded",
    ],
)
def test_has_no_verdict_classifies_each_outcome(
    factory: Callable[[], ToolResult],
    expected: bool,
) -> None:
    """Only a failing result without a complete verdict is no verdict.

    Args:
        factory: Builder for one tool result.
        expected: Whether that result has no usable verdict.
    """
    assert_that(has_no_verdict(factory())).is_equal_to(expected)


@pytest.mark.parametrize(
    ("detail", "expected"),
    [(True, 3), (False, 1)],
    ids=["detailed", "default"],
)
def test_forced_failure_never_lowers_no_verdict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    detail: bool,
    expected: int,
) -> None:
    """An AI policy gate forces at least 1 and keeps a detailed 3.

    Args:
        tmp_path: Working directory for the refreshed artifact.
        monkeypatch: Working-directory control.
        detail: Whether the detailed contract is on.
        expected: Exit code after the forced failure.
    """
    monkeypatch.chdir(tmp_path)
    ctx = RunContext(
        action=Action.CHECK,
        selection_action=Action.CHECK,
        dry_run_preview=False,
        output_manager=None,
        logger=None,
        lintro_config=None,
        clean_stdout_output=True,
        exit_code_detail=detail,
    )
    artifact = RunArtifact(tool_results=[_timed_out()], partial_scan=True)

    refreshed = refresh_artifact(artifact, ctx=ctx, force_failure=True)

    assert_that(refreshed.exit_code).is_equal_to(expected)
    assert_that(refreshed.force_failure).is_true()
    assert_that(refreshed.exit_code_detail).is_equal_to(detail)
