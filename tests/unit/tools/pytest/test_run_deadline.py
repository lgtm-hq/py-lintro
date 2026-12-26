"""Collection and execution share one monotonic run deadline (#3886)."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.models.core.subprocess_result import SubprocessResult
from lintro.plugins.base import BaseToolPlugin
from lintro.utils.process_tree import process_tree_requested

if TYPE_CHECKING:
    from lintro.models.core.tool_result import ToolResult
    from lintro.tools.pytest.definition import PytestPlugin


def _check_with_collection_taking(
    plugin: PytestPlugin,
    seconds: float,
    *,
    timeout: int = 10,
) -> tuple[ToolResult, list[tuple[bool, float]]]:
    """Run ``check`` with a clock that only collection advances.

    Args:
        plugin: PytestPlugin instance to run.
        seconds: How long collection appears to take.
        timeout: Run timeout for the invocation.

    Returns:
        The result, and for each pytest subprocess whether it was a collection
        and the deadline it was given.
    """
    now = [1000.0]
    runs: list[tuple[bool, float]] = []

    def run(
        _plugin: BaseToolPlugin,
        cmd: list[str],
        timeout: float,
        *_args: object,
        **_kwargs: object,
    ) -> SubprocessResult:
        collecting = "--collect-only" in cmd
        runs.append((collecting, timeout))
        if collecting:
            now[0] += seconds
        output = "collected 3 items" if collecting else "3 passed in 0.1s"
        return SubprocessResult(returncode=0, stdout=output, stderr="", output=output)

    def clock() -> float:
        return now[0]

    with (
        patch.object(plugin, "_verify_tool_version", return_value=None),
        patch.object(
            plugin,
            "_get_executable_command",
            side_effect=lambda **_kwargs: ["pytest"],
        ),
        patch.object(plugin, "_parse_output", return_value=[]),
        patch.object(BaseToolPlugin, "_run_subprocess_result", new=run),
        patch("lintro.tools.pytest.definition.monotonic", new=clock),
    ):
        result = plugin.check(["tests"], {"timeout": timeout})

    return result, runs


def test_execution_gets_what_collection_left(
    sample_pytest_plugin: PytestPlugin,
) -> None:
    """Time spent collecting comes out of the execution deadline.

    Args:
        sample_pytest_plugin: The PytestPlugin instance to test.
    """
    result, runs = _check_with_collection_taking(sample_pytest_plugin, 4.0)

    assert_that(result.timed_out).is_false()
    assert_that(runs).is_equal_to([(True, 10), (False, 6.0)])


@pytest.mark.parametrize("seconds", [10.0, 12.5], ids=["zero_left", "overrun"])
def test_spent_deadline_fails_without_starting_the_tests(
    sample_pytest_plugin: PytestPlugin,
    seconds: float,
) -> None:
    """With no budget left the run times out instead of getting a fresh one.

    Args:
        sample_pytest_plugin: The PytestPlugin instance to test.
        seconds: How long collection appears to take.
    """
    result, runs = _check_with_collection_taking(sample_pytest_plugin, seconds)

    assert_that(result.timed_out).is_true()
    assert_that(result.success).is_false()
    assert_that(result.output).contains("timed out after 10s")
    assert_that(runs).is_equal_to([(True, 10)])


def test_every_pytest_subprocess_owns_its_process_tree(
    sample_pytest_plugin: PytestPlugin,
) -> None:
    """The plugin opts its subprocesses into tree termination.

    Args:
        sample_pytest_plugin: The PytestPlugin instance to test.
    """
    requested: list[bool] = []

    def run(
        _plugin: BaseToolPlugin,
        _cmd: list[str],
        *_args: object,
        **_kwargs: object,
    ) -> SubprocessResult:
        requested.append(process_tree_requested())
        return SubprocessResult(returncode=0, stdout="", stderr="", output="")

    with patch.object(BaseToolPlugin, "_run_subprocess_result", new=run):
        sample_pytest_plugin._run_subprocess(["pytest"])

    assert_that(requested).is_equal_to([True])
    assert_that(process_tree_requested()).is_false()
