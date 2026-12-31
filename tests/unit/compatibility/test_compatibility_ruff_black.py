"""Compatibility tests ensuring Ruff/Black policy interactions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pytest
from assertpy import assert_that

if TYPE_CHECKING:
    pass

from lintro.enums.tool_name import ToolName
from lintro.models.core.tool_result import ToolResult
from lintro.models.core.tool_snapshot import ToolSnapshot
from lintro.tools import tool_manager
from lintro.utils.execution.tool_configuration import ToolsToRunResult
from lintro.utils.output import OutputManager
from lintro.utils.tool_executor import run_lint_tools_simple

# The tools are stubs, so this repository's own settings must not reach them.
pytestmark = pytest.mark.usefixtures("without_repo_config")


@dataclass
class FakeToolDefinition:
    """Fake ToolDefinition for testing."""

    name: str
    can_fix: bool = False
    description: str = ""
    file_patterns: list[str] = field(default_factory=list)
    native_configs: list[str] = field(default_factory=list)


class FakeTool:
    """Simple stub representing a tool with check/fix capability."""

    def __init__(self, name: ToolName, can_fix: bool) -> None:
        """Initialize stub tool.

        Args:
            name: Tool name.
            can_fix: Whether the tool can apply fixes.
        """
        self.name = name
        self._definition = FakeToolDefinition(name=str(name), can_fix=can_fix)
        self.options: dict[str, Any] = {}

    @property
    def definition(self) -> FakeToolDefinition:
        """Return the tool definition.

        Returns:
            FakeToolDefinition containing tool metadata.
        """
        return self._definition

    @property
    def can_fix(self) -> bool:
        """Return whether the tool can fix issues.

        Returns:
            True if the tool can fix issues.
        """
        return self._definition.can_fix

    def set_options(self, **kwargs: Any) -> None:
        """Record provided options for later assertions.

        Args:
            **kwargs: Arbitrary option key-value pairs forwarded by the runner.
        """
        self.options.update(kwargs)

    def reset_options(self) -> None:
        """Reset options to defaults (no-op for stub)."""
        self.options.clear()

    def copy_for_execution(self) -> FakeTool:
        """Return self as the per-invocation copy.

        The real plugins return an isolated copy so parallel runs don't
        race on shared option state; this single-threaded stub has no such
        concern and returns itself so tests can assert on the same instance
        the runner configures and executes.

        Returns:
            This stub instance.
        """
        return self

    def check(
        self,
        paths: list[str],
        options: dict[str, Any] | None = None,
    ) -> ToolResult:
        """Return a successful empty result for lint checks.

        Args:
            paths: Target file or directory paths to check.
            options: Optional tool options.

        Returns:
            ToolResult indicating success with zero issues.
        """
        return ToolResult(name=self.name, success=True, output="", issues_count=0)

    def fix(
        self,
        paths: list[str],
        options: dict[str, Any] | None = None,
    ) -> ToolResult:
        """Return a successful empty result for fixes.

        Args:
            paths: Target file or directory paths to fix.
            options: Optional tool options.

        Returns:
            ToolResult indicating success with zero issues.
        """
        return ToolResult(name=self.name, success=True, output="", issues_count=0)


def _stub_logger(monkeypatch: pytest.MonkeyPatch) -> None:
    """Silence console logger for deterministic tests.

    Args:
        monkeypatch: Pytest monkeypatch fixture for patching objects.
    """
    import lintro.utils.console as cl

    class SilentLogger:
        def __getattr__(self, name: str) -> Callable[..., None]:
            def _(*a: Any, **k: Any) -> None:
                return None

            return _

    monkeypatch.setattr(cl, "create_logger", lambda *_a, **_k: SilentLogger())


def _setup_tools(monkeypatch: pytest.MonkeyPatch) -> tuple[FakeTool, FakeTool]:
    """Prepare stubbed tool manager and output manager plumbing.

    Args:
        monkeypatch: Pytest monkeypatch fixture for patching objects.

    Returns:
        Tuple of stubbed Ruff and Black tool instances.
    """
    import lintro.utils.tool_executor as te

    monkeypatch.setattr(
        "lintro.utils.tool_snapshots.get_tool_snapshot",
        lambda name, **_kwargs: ToolSnapshot(
            name=name,
            available=True,
            binary_path=f"/tools/{name}",
            version_check_passed=True,
        ),
    )
    ruff = FakeTool(ToolName.RUFF, can_fix=True)
    black = FakeTool(ToolName.BLACK, can_fix=True)
    tool_map = {ToolName.RUFF: ruff, ToolName.BLACK: black}

    def fake_get_tools(
        _tools: str | None,
        _action: str,
        **_kwargs: object,
    ) -> ToolsToRunResult:
        """Return tool names for ruff and black in order.

        Args:
            _tools: Optional tool selection string (ignored in tests).
            _action: Runner action being executed (ignored in tests).
            **_kwargs: Extra get_tools_to_run keywords (ignored in tests).

        Returns:
            ToolsToRunResult with ruff and black tools.
        """
        return ToolsToRunResult(to_run=[ToolName.RUFF, ToolName.BLACK])

    # Patch get_tools_to_run in the tool_executor module where it's imported
    monkeypatch.setattr(te, "get_tools_to_run", fake_get_tools)
    monkeypatch.setattr(
        tool_manager,
        "get_tool",
        lambda name: tool_map[ToolName(name.lower())],
    )

    def noop_write_reports_from_results(
        self: object,
        results: list[ToolResult],
    ) -> None:
        """No-op writer used to avoid filesystem interaction.

        Args:
            self: Output manager instance under test.
            results: Aggregated tool results to write.

        Returns:
            None.
        """
        return None

    monkeypatch.setattr(
        OutputManager,
        "write_reports_from_results",
        noop_write_reports_from_results,
    )

    return ruff, black


def test_ruff_formatting_disabled_when_black_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Black present: Ruff formatting should be disabled by default.

    Args:
        monkeypatch: Pytest monkeypatch fixture for patching objects.
    """
    _stub_logger(monkeypatch)
    ruff, black = _setup_tools(monkeypatch)

    code = run_lint_tools_simple(
        action="fmt",
        paths=["."],
        tools="all",
        tool_options=None,
        exclude=None,
        include_venv=False,
        group_by="auto",
        output_format="grid",
        verbose=False,
        raw_output=False,
    )

    assert_that(code).is_equal_to(0)
    assert_that(ruff.options.get("format")).is_false()


def test_ruff_formatting_respects_cli_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CLI options should re-enable Ruff format and format_check.

    Args:
        monkeypatch: Pytest monkeypatch fixture for patching objects.
    """
    _stub_logger(monkeypatch)
    ruff, black = _setup_tools(monkeypatch)

    code = run_lint_tools_simple(
        action="fmt",
        paths=["."],
        tools="all",
        tool_options="ruff:format=True,ruff:format_check=True",
        exclude=None,
        include_venv=False,
        group_by="auto",
        output_format="grid",
        verbose=False,
        raw_output=False,
    )

    assert_that(code).is_equal_to(0)
    assert_that(ruff.options.get("format")).is_true()
    assert_that(ruff.options.get("format_check")).is_true()


def test_ruff_format_check_disabled_in_check_when_black_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Black present: Ruff format_check should be disabled in check.

    Args:
        monkeypatch: Pytest monkeypatch fixture for patching objects.
    """
    _stub_logger(monkeypatch)
    ruff, black = _setup_tools(monkeypatch)

    code = run_lint_tools_simple(
        action="check",
        paths=["."],
        tools="all",
        tool_options=None,
        exclude=None,
        include_venv=False,
        group_by="auto",
        output_format="grid",
        verbose=False,
        raw_output=False,
    )

    assert_that(code).is_equal_to(0)
    assert_that(ruff.options.get("format_check")).is_false()
