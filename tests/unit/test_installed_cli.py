"""Regression cases for the installed CLI smoke test."""

import json

import pytest

from tests.integration._installed_cli import tool_result


@pytest.mark.parametrize("tool", ["ruff", "pydoclint"])
@pytest.mark.parametrize("status", ["unavailable", "not_run", "skipped"])
def test_success_without_execution_fails_the_clean_control(
    tool: str,
    status: str,
) -> None:
    """A tool can report success and zero findings without running.

    Args:
        tool: Tool required by the installation.
        status: Reason the tool did not inspect the input.
    """
    result = {"tool": tool, "success": True, "issues_count": 0, "status": status}
    output = json.dumps({"results": [result]})

    with pytest.raises(AssertionError, match=status):
        tool_result(output, tool=tool, status="ok")


def test_empty_results_fail_the_clean_control() -> None:
    """A successful process with no tool rows provides no execution evidence."""
    with pytest.raises(AssertionError, match="Expected one ruff result"):
        tool_result('{"results": []}', tool="ruff", status="ok")


def test_another_tool_cannot_satisfy_the_clean_control() -> None:
    """A real Ruff pass says nothing about whether pydoclint ran."""
    output = json.dumps({"results": [{"tool": "ruff", "status": "ok"}]})
    with pytest.raises(AssertionError, match="pydoclint"):
        tool_result(output, tool="pydoclint", status="ok")
