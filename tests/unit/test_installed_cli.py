"""Regression cases for the installed CLI smoke test."""

import json

import pytest

from tests.integration._installed_cli import ruff_result


@pytest.mark.parametrize("status", ["unavailable", "not_run", "skipped"])
def test_success_without_execution_fails_the_clean_control(status: str) -> None:
    """A tool can report success and zero findings without running.

    Args:
        status: Reason the tool did not inspect the input.
    """
    result = {"tool": "ruff", "success": True, "issues_count": 0, "status": status}
    output = json.dumps({"results": [result]})

    with pytest.raises(AssertionError, match=status):
        ruff_result(output, status="ok")


def test_empty_results_fail_the_clean_control() -> None:
    """A successful process with no tool rows provides no execution evidence."""
    with pytest.raises(AssertionError, match="Expected one Ruff result"):
        ruff_result('{"results": []}', status="ok")
