"""JSON names an incomplete result from its structured fields (#3612).

Each per-tool object gains ``incomplete``, ``incomplete_reason`` and
``diagnostics`` for a result that is no complete verdict. ``status`` keeps
its existing values: an incomplete result is ``failed``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

from lintro.enums.action import Action
from lintro.enums.output_format import OutputFormat
from lintro.enums.tool_result_status import ToolResultStatus
from lintro.models.core.tool_result import ToolResult
from lintro.utils.json_output import create_json_output, serialize_tool_result
from lintro.utils.output.file_writer import write_output_file
from lintro.utils.tool_metadata import ToolDiagnostic, with_tool_diagnostics

_DIAGNOSTICS = [
    ToolDiagnostic(
        type="Timeout",
        message="analysis timed out",
        path="src/big.ts",
        rule_id="ts.rule",
    ),
    ToolDiagnostic(type="Rule parse error", message="bad pattern", rule_id="r1"),
    ToolDiagnostic(type="Config error", message="invalid config"),
]


@pytest.fixture
def incomplete_result() -> ToolResult:
    """Build a failed run that reported what it could not analyse.

    Returns:
        An incomplete result carrying three diagnostics.
    """
    return ToolResult(
        name="semgrep",
        success=False,
        issues_count=0,
        output="semgrep: 3 files not fully analysed",
        execution_failed=True,
        metadata=with_tool_diagnostics({}, _DIAGNOSTICS),
    )


def test_an_incomplete_result_names_its_reason_and_diagnostics(
    incomplete_result: ToolResult,
) -> None:
    """The fields carry the reason and each diagnostic, optional keys omitted.

    Args:
        incomplete_result: An incomplete result with diagnostics.
    """
    data = serialize_tool_result(incomplete_result, action=Action.CHECK)

    assert_that(data).contains_entry(
        {"incomplete": True},
        {"incomplete_reason": "semgrep: 3 files not fully analysed"},
        {"status": ToolResultStatus.FAILED},
    )
    assert_that(data["diagnostics"]).is_equal_to(
        [
            {
                "path": "src/big.ts",
                "rule_id": "ts.rule",
                "type": "Timeout",
                "message": "analysis timed out",
            },
            {"rule_id": "r1", "type": "Rule parse error", "message": "bad pattern"},
            {"type": "Config error", "message": "invalid config"},
        ],
    )
    assert_that(data.get("metadata", {})).does_not_contain_key("diagnostics")


def test_a_timed_out_result_without_diagnostics_omits_the_list() -> None:
    """With no diagnostics reported, the empty list is left out."""
    result = ToolResult(
        name="ruff",
        success=False,
        output="ruff timed out",
        timed_out=True,
    )

    data = serialize_tool_result(result, action=Action.FIX)

    assert_that(data).contains_entry(
        {"incomplete": True},
        {"incomplete_reason": "timed out"},
        {"status": ToolResultStatus.FAILED},
    )
    assert_that(data).does_not_contain_key("diagnostics")


@pytest.mark.parametrize(
    ("result", "status"),
    [
        (ToolResult(name="ruff", success=True), ToolResultStatus.OK),
        (ToolResult(name="ruff", success=False, issues_count=1), "failed"),
        (ToolResult(name="ruff", skipped=True, skip_reason="off"), "skipped"),
    ],
    ids=["clean", "findings", "skipped"],
)
def test_a_complete_result_adds_no_incomplete_fields(
    result: ToolResult,
    status: str,
) -> None:
    """Complete results keep their status and gain no new keys.

    Args:
        result: A complete or skipped result.
        status: Its existing JSON status.
    """
    data = serialize_tool_result(result, action=Action.CHECK)

    assert_that(data["status"]).is_equal_to(status)
    assert_that(data).does_not_contain_key(
        "incomplete",
        "incomplete_reason",
        "diagnostics",
    )


def test_a_complete_result_still_lists_reported_diagnostics() -> None:
    """Diagnostics a passing run reported are still serialized."""
    result = ToolResult(
        name="semgrep",
        success=True,
        metadata=with_tool_diagnostics(
            {},
            [ToolDiagnostic(type="Too many matches", message="capped", path="a.py")],
        ),
    )

    data = serialize_tool_result(result, action=Action.CHECK)

    assert_that(data).does_not_contain_key("incomplete", "incomplete_reason")
    assert_that(data["diagnostics"]).is_equal_to(
        [{"path": "a.py", "type": "Too many matches", "message": "capped"}],
    )


def _results_entry(document: dict[str, Any]) -> dict[str, Any]:
    """Return the only per-tool object of a JSON document.

    Args:
        document: A parsed JSON report.

    Returns:
        Its single ``results`` entry.
    """
    entries: list[dict[str, Any]] = document["results"]
    assert_that(entries).is_length(1)
    return entries[0]


def test_stdout_and_file_reports_carry_the_same_fields(
    incomplete_result: ToolResult,
    tmp_path: Path,
) -> None:
    """Both JSON routes serialize the incomplete fields identically.

    Args:
        incomplete_result: An incomplete result with diagnostics.
        tmp_path: Temporary directory path.
    """
    stdout = create_json_output(
        action=Action.CHECK,
        results=[incomplete_result],
        total_issues=0,
        total_fixed=0,
        total_remaining=0,
        exit_code=1,
    )
    report = tmp_path / "report.json"
    write_output_file(
        output_path=str(report),
        output_format=OutputFormat.JSON,
        all_results=[incomplete_result],
        action=Action.CHECK,
        total_issues=0,
        total_fixed=0,
    )
    from_file = json.loads(report.read_text(encoding="utf-8"))

    keys = ("incomplete", "incomplete_reason", "diagnostics", "status")
    stdout_fields = {key: _results_entry(stdout)[key] for key in keys}
    file_fields = {key: _results_entry(from_file)[key] for key in keys}
    assert_that(file_fields).is_equal_to(stdout_fields)
    assert_that(stdout_fields["diagnostics"]).is_length(3)
