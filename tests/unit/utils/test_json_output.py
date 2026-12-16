"""Tests for JSON output AI metadata serialization."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.enums.action import Action
from lintro.enums.output_format import OutputFormat
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.base_issue import BaseIssue
from lintro.utils.execution.exit_codes import aggregate_tool_results
from lintro.utils.json_output import create_json_output, serialize_tool_result
from lintro.utils.output.file_writer import write_output_file


@pytest.mark.parametrize("action", [Action.CHECK, Action.FIX])
def test_default_collections_preserve_empty_result_json(action: Action) -> None:
    """Empty collections stay omitted and existing JSON key order is stable.

    Args:
        action: Serialization mode whose empty wire shape is pinned.
    """
    expected = (
        '{"tool": "", "success": false, "issues_count": 0, '
        '"skipped": false, "skip_reason": null, "timed_out": false, "output": null, '
        '"status": "failed"'
    )
    if action == Action.FIX:
        expected += ', "net_resolved": 0, "fixed": 0, "remaining": 0'
    # A failure with no findings is incomplete (#3612); with no diagnostics
    # reported, the empty list is left out like the other collections.
    expected += ', "incomplete": true, "incomplete_reason": "failed with no findings"'

    serialized = json.dumps(serialize_tool_result(ToolResult(), action=action))
    assert_that(serialized).is_equal_to(
        expected + ', "duration_seconds": null, "started_at": null}',
    )


@dataclass
class _StubIssue(BaseIssue):
    """Minimal issue used to exercise JSON serialization."""

    file: str = "src/main.py"
    line: int = 3
    code: str = "E001"
    message: str = "boom"


@pytest.fixture
def check_result_with_issue() -> ToolResult:
    """Return a check-mode ToolResult carrying a single issue."""
    return ToolResult(
        name="ruff",
        success=False,
        issues_count=1,
        output="ruff raw output",
        issues=[_StubIssue()],
        parse_failures_count=0,
    )


@pytest.fixture
def fix_result_with_split() -> ToolResult:
    """Return a fix-mode ToolResult with pre-fix and remaining issues."""
    detected = _StubIssue()
    remaining = _StubIssue(code="E002", message="still here")
    return ToolResult(
        name="prettier",
        success=False,
        issues_count=1,
        output="prettier raw output",
        issues=[remaining],
        initial_issues=[detected, remaining],
        initial_issues_count=2,
        fixed_issues_count=1,
        remaining_issues_count=1,
        parse_failures_count=0,
    )


def test_serialize_tool_result_fix_mode_defaults_unset_counts_to_zero() -> None:
    """FIX serialization emits integers when split counts are unset."""
    result = ToolResult(
        name="ruff",
        success=False,
        issues_count=1,
        output="ruff raw output",
        issues=[_StubIssue()],
    )

    data = serialize_tool_result(result, action=Action.FIX)

    assert_that(data["net_resolved"]).is_equal_to(0)
    # The deprecated alias is still emitted, with the same value.
    assert_that(data["fixed"]).is_equal_to(0)
    assert_that(data["remaining"]).is_equal_to(0)


def test_an_unknown_residual_serializes_as_null_rather_than_zero() -> None:
    """The third state must not reach JSON as a measured after-count.

    When the verify pass could not measure a tool's residual (#1743) the
    counts are absent, not zero. A consumer has to be able to tell "nothing
    left" from "nobody looked", so both spellings of the net figure and the
    remaining count are ``null`` and the reason travels with the flag.
    """
    result = ToolResult(
        name="ruff",
        success=False,
        issues_count=2,
        output="ruff raw output",
        issues=[_StubIssue(), _StubIssue(code="E002")],
        initial_issues_count=2,
        residual_unknown=True,
        residual_unknown_reason="the verify check timed out",
    )

    data = serialize_tool_result(result, action=Action.FIX)

    assert_that(data["remaining"]).is_none()
    assert_that(data["net_resolved"]).is_none()
    # The deprecated alias must not fall back to the int-coalescing branch.
    assert_that(data["fixed"]).is_none()
    assert_that(data["residual_unknown"]).is_true()
    assert_that(data["residual_unknown_reason"]).is_equal_to(
        "the verify check timed out",
    )


def test_the_summary_totals_skip_a_tool_whose_residual_is_unknown() -> None:
    """An unmeasured residual contributes to neither run total.

    ``aggregate_tool_results`` is what the executor hands ``create_json_output``,
    and it reads the cleared counts: a tool with no measurement adds nothing to
    ``total_net_resolved`` or ``total_remaining``, so the run's totals stay the
    sum of what was actually measured. The run still fails on the result's own
    ``success=False``.
    """
    unknown = ToolResult(
        name="ruff",
        success=False,
        issues_count=2,
        issues=[_StubIssue(), _StubIssue(code="E002")],
        initial_issues_count=2,
        residual_unknown=True,
        residual_unknown_reason="the verify check timed out",
    )
    measured = ToolResult(
        name="taplo",
        success=False,
        issues_count=1,
        issues=[_StubIssue(code="E003")],
        initial_issues_count=4,
        fixed_issues_count=3,
        remaining_issues_count=1,
    )

    total_issues, total_fixed, total_remaining = aggregate_tool_results(
        [unknown, measured],
        Action.FIX,
    )
    data = create_json_output(
        action=Action.FIX,
        results=[unknown, measured],
        total_issues=total_issues,
        total_fixed=total_fixed,
        total_remaining=total_remaining,
        exit_code=1,
    )

    assert_that(total_fixed).is_equal_to(3)
    assert_that(total_remaining).is_equal_to(1)
    assert_that(data["summary"]["total_net_resolved"]).is_equal_to(3)
    assert_that(data["summary"]["total_fixed"]).is_equal_to(3)
    assert_that(data["summary"]["total_remaining"]).is_equal_to(1)
    # The totals cover only the measured tool, so the summary names the one
    # they leave out — otherwise "total_remaining": 1 reads as the whole run.
    assert_that(data["summary"]["residual_unknown_tools"]).is_equal_to(["ruff"])


def test_serialize_tool_result_includes_output_and_issues(
    check_result_with_issue: ToolResult,
) -> None:
    """The shared serializer includes raw output and the issues array."""
    data = serialize_tool_result(check_result_with_issue, action=Action.CHECK)

    assert_that(data).contains_key("output")
    assert_that(data["output"]).is_equal_to("ruff raw output")
    assert_that(data["issues_count"]).is_equal_to(1)
    assert_that(data).contains_key("issues")
    assert_that(data["issues"]).is_length(1)
    assert_that(data["parse_failures_count"]).is_equal_to(0)


def test_file_and_stdout_serializers_produce_same_per_tool_object(
    tmp_path: Path,
    check_result_with_issue: ToolResult,
) -> None:
    """Both serialization paths emit an identical per-tool object (check)."""
    stdout_payload = create_json_output(
        action=Action.CHECK,
        results=[check_result_with_issue],
        total_issues=1,
        total_fixed=0,
        total_remaining=1,
        exit_code=1,
    )
    stdout_result = stdout_payload["results"][0]

    output_path = tmp_path / "report.json"
    write_output_file(
        output_path=str(output_path),
        output_format=OutputFormat.JSON,
        all_results=[check_result_with_issue],
        action=Action.CHECK,
        total_issues=1,
        total_fixed=0,
    )
    file_result = json.loads(output_path.read_text())["results"][0]

    assert_that(file_result).is_equal_to(stdout_result)
    assert_that(stdout_result).contains_key("output")
    assert_that(stdout_result).contains_key("issues")


def test_file_and_stdout_serializers_parity_fix_mode(
    tmp_path: Path,
    fix_result_with_split: ToolResult,
) -> None:
    """Both serialization paths agree in fix mode, including merged counts."""
    stdout_payload = create_json_output(
        action=Action.FIX,
        results=[fix_result_with_split],
        total_issues=2,
        total_fixed=1,
        total_remaining=1,
        exit_code=1,
    )
    stdout_result = stdout_payload["results"][0]

    output_path = tmp_path / "report.json"
    write_output_file(
        output_path=str(output_path),
        output_format=OutputFormat.JSON,
        all_results=[fix_result_with_split],
        action=Action.FIX,
        total_issues=2,
        total_fixed=1,
    )
    file_result = json.loads(output_path.read_text())["results"][0]

    assert_that(file_result).is_equal_to(stdout_result)
    # Merged/deduped count: detected [E001, E002] + remaining [E002] -> 2
    assert_that(stdout_result["issues_count"]).is_equal_to(2)
    assert_that(stdout_result["net_resolved"]).is_equal_to(1)
    assert_that(stdout_result["fixed"]).is_equal_to(1)
    assert_that(stdout_result["remaining"]).is_equal_to(1)


def test_check_mode_total_remaining_mirrors_total_issues(
    check_result_with_issue: ToolResult,
) -> None:
    """Check-mode summary mirrors total_issues instead of a constant 0."""
    data = create_json_output(
        action=Action.CHECK,
        results=[check_result_with_issue],
        total_issues=5,
        total_fixed=0,
        total_remaining=0,
        exit_code=1,
    )

    assert_that(data["summary"]["total_remaining"]).is_equal_to(5)
    assert_that(data["summary"]["total_issues"]).is_equal_to(5)


def test_the_summary_carries_net_resolved_and_its_deprecated_alias(
    check_result_with_issue: ToolResult,
) -> None:
    """Both spellings of the before-minus-after total are emitted.

    ``total_net_resolved`` is the name the figure earned — issues detected
    before the mutation phase minus the residual measured after it — and
    ``total_fixed`` is kept beside it, at the same value, so consumers that
    read the old key keep working until it is removed (#1743).

    Args:
        check_result_with_issue: A result carrying one finding.
    """
    data = create_json_output(
        action=Action.FIX,
        results=[check_result_with_issue],
        total_issues=5,
        total_fixed=3,
        total_remaining=2,
        exit_code=1,
    )

    assert_that(data["summary"]["total_net_resolved"]).is_equal_to(3)
    assert_that(data["summary"]["total_fixed"]).is_equal_to(3)


def test_create_json_output_includes_summary_and_fix_suggestions_together() -> None:
    """Verify JSON output includes both AI summary and fix suggestions."""
    result = ToolResult(name="ruff", success=False, issues_count=1)
    result = replace(
        result,
        metadata={
            "summary": {
                "overview": "Summary text",
                "key_patterns": [],
                "priority_actions": [],
                "triage_suggestions": [],
                "estimated_effort": "10 minutes",
                "input_tokens": 10,
                "output_tokens": 5,
                "cost_estimate": 0.001,
            },
            "fix_suggestions": [
                {
                    "file": "src/main.py",
                    "line": 1,
                    "code": "B101",
                    "explanation": "Replace assert",
                    "confidence": "high",
                    "diff": "--- a/src/main.py",
                    "input_tokens": 5,
                    "output_tokens": 4,
                    "cost_estimate": 0.001,
                },
            ],
        },
    )

    data = create_json_output(
        action=Action.CHECK,
        results=[result],
        total_issues=1,
        total_fixed=0,
        total_remaining=0,
        exit_code=1,
    )

    assert_that(data).contains_key("ai_summary")
    assert_that(data["ai_summary"]["overview"]).is_equal_to("Summary text")
    assert_that(data["results"][0]["metadata"]).contains_key("summary")
    assert_that(data["results"][0]["metadata"]).contains_key(
        "fix_suggestions",
    )


def test_create_json_output_normalizes_legacy_suggestions_key() -> None:
    """Test that legacy suggestions key is normalized correctly."""
    result = ToolResult(name="ruff", success=False, issues_count=1)
    result = replace(
        result,
        metadata={
            "summary": {"overview": "Legacy"},
            "suggestions": [{"file": "a.py", "line": 1}],
            "type": "fix_suggestions",
        },
    )

    data = create_json_output(
        action=Action.CHECK,
        results=[result],
        total_issues=1,
        total_fixed=0,
        total_remaining=0,
        exit_code=1,
    )

    assert_that(data["results"][0]["metadata"]).contains_key(
        "fix_suggestions",
    )
    assert_that(data["results"][0]["metadata"]).does_not_contain_key(
        "suggestions",
    )


def test_create_json_output_includes_ai_count_fields() -> None:
    """Verify AI count fields are serialized into JSON output."""
    result = ToolResult(name="ruff", success=False, issues_count=3)
    result = replace(
        result,
        metadata={
            "fixed_count": 2,
            "verified_count": 1,
            "unverified_count": 1,
        },
    )

    data = create_json_output(
        action=Action.CHECK,
        results=[result],
        total_issues=3,
        total_fixed=0,
        total_remaining=0,
        exit_code=1,
    )

    ai_meta = data["results"][0]["metadata"]
    assert_that(ai_meta["fixed_count"]).is_equal_to(2)
    assert_that(ai_meta["applied_count"]).is_equal_to(2)
    assert_that(ai_meta["verified_count"]).is_equal_to(1)
    assert_that(ai_meta["unverified_count"]).is_equal_to(1)


def test_create_json_output_includes_ai_metrics() -> None:
    """Verify AI telemetry metrics are preserved through normalization."""
    result = ToolResult(name="ruff", success=False, issues_count=1)
    result = replace(
        result,
        metadata={
            "ai_metrics": {
                "total_api_calls": 5,
                "total_input_tokens": 1000,
                "total_output_tokens": 500,
                "total_cost_usd": 0.01,
            },
        },
    )

    data = create_json_output(
        action=Action.CHECK,
        results=[result],
        total_issues=1,
        total_fixed=0,
        total_remaining=0,
        exit_code=1,
    )

    ai_meta = data["results"][0]["metadata"]
    assert_that(ai_meta).contains_key("ai_metrics")
    assert_that(ai_meta["ai_metrics"]["total_api_calls"]).is_equal_to(5)
    assert_that(ai_meta["ai_metrics"]["total_cost_usd"]).is_equal_to(0.01)


def test_create_json_output_counts_survive_legacy_normalization() -> None:
    """Verify counts and metrics survive alongside legacy key normalization."""
    result = ToolResult(name="ruff", success=False, issues_count=1)
    result = replace(
        result,
        metadata={
            "summary": {"overview": "Legacy with counts"},
            "suggestions": [{"file": "a.py", "line": 1}],
            "type": "fix_suggestions",
            "fixed_count": 1,
            "verified_count": 1,
            "unverified_count": 0,
            "ai_metrics": {
                "total_api_calls": 2,
                "total_cost_usd": 0.005,
            },
        },
    )

    data = create_json_output(
        action=Action.CHECK,
        results=[result],
        total_issues=1,
        total_fixed=0,
        total_remaining=0,
        exit_code=1,
    )

    ai_meta = data["results"][0]["metadata"]
    assert_that(ai_meta).contains_key("fix_suggestions")
    assert_that(ai_meta).does_not_contain_key("suggestions")
    assert_that(ai_meta["fixed_count"]).is_equal_to(1)
    assert_that(ai_meta["verified_count"]).is_equal_to(1)
    assert_that(ai_meta["unverified_count"]).is_equal_to(0)
    assert_that(ai_meta).contains_key("ai_metrics")
    assert_that(ai_meta["ai_metrics"]["total_api_calls"]).is_equal_to(2)


def test_json_output_emits_metadata_only() -> None:
    """Only ``metadata`` is emitted; the ``ai_metadata`` duplicate is gone.

    The deprecated duplicate was removed in issue #1831 after its one-release
    deprecation cycle.
    """
    result = ToolResult(
        name="ruff",
        success=False,
        issues_count=1,
        metadata={"fixed_count": 3},
    )

    data = create_json_output(
        action=Action.CHECK,
        results=[result],
        total_issues=1,
        total_fixed=0,
        total_remaining=1,
        exit_code=1,
    )

    tool_data = data["results"][0]
    assert_that(tool_data).contains_key("metadata")
    assert_that(tool_data["metadata"]["fixed_count"]).is_equal_to(3)
    assert_that(tool_data).does_not_contain_key("ai_metadata")


def test_json_output_omits_metadata_key_when_absent() -> None:
    """A result without metadata emits no metadata key."""
    result = ToolResult(name="ruff", success=True, issues_count=0)

    data = create_json_output(
        action=Action.CHECK,
        results=[result],
        total_issues=0,
        total_fixed=0,
        total_remaining=0,
        exit_code=0,
    )

    tool_data = data["results"][0]
    assert_that(tool_data).does_not_contain_key("metadata")
    assert_that(tool_data).does_not_contain_key("ai_metadata")


def test_json_output_promotes_ai_summary_from_renamed_field() -> None:
    """Top-level ``ai_summary`` promotion reads the renamed field."""
    result = ToolResult(
        name="ruff",
        success=False,
        issues_count=1,
        metadata={"summary": {"overview": "Promoted"}},
    )

    data = create_json_output(
        action=Action.CHECK,
        results=[result],
        total_issues=1,
        total_fixed=0,
        total_remaining=1,
        exit_code=1,
    )

    assert_that(data["ai_summary"]["overview"]).is_equal_to("Promoted")
