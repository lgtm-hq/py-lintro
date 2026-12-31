"""Unit tests for main tool executor: success/failure and JSON outputs."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Never

import pytest
from assertpy import assert_that

import lintro.utils.tool_executor as te
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.base_issue import BaseIssue
from lintro.parsers.clippy.clippy_issue import ClippyIssue
from lintro.parsers.oxfmt.oxfmt_issue import OxfmtIssue
from lintro.parsers.prettier.prettier_issue import PrettierIssue
from lintro.parsers.sqlfluff.sqlfluff_issue import SqlfluffIssue
from lintro.parsers.taplo.taplo_issue import TaploIssue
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
    """Simple tool stub returning a pre-baked ToolResult."""

    def __init__(self, name: str, can_fix: bool, result: ToolResult) -> None:
        """Initialize the fake tool.

        Args:
            name: Tool name.
            can_fix: Whether fixes are supported.
            result: Result object to return from check/fix.
        """
        self.name = name
        self._definition = FakeToolDefinition(name=name, can_fix=can_fix)
        self._result = result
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

    def reset_options(self) -> None:
        """Reset options to defaults (stub for testing)."""
        self.options = {}

    def copy_for_execution(self) -> FakeTool:
        """Return self as the per-invocation copy.

        Single-threaded stub with no shared-state race; returns itself so
        tests assert on the same instance the runner configures and runs.

        Returns:
            This stub instance.
        """
        return self

    def set_options(self, **kwargs: Any) -> None:
        """Record option values provided to the tool stub.

        Args:
            **kwargs: Arbitrary options to store for assertions.
        """
        self.options.update(kwargs)

    def check(
        self,
        paths: list[str],
        options: dict[str, Any] | None = None,
    ) -> ToolResult:
        """Return the stored result for a check invocation.

        Args:
            paths: Target paths (ignored in stub).
            options: Optional tool options.

        Returns:
            ToolResult: Pre-baked result instance.
        """
        return self._result

    def fix(
        self,
        paths: list[str],
        options: dict[str, Any] | None = None,
    ) -> ToolResult:
        """Return the stored result for a fix invocation.

        Args:
            paths: Target paths (ignored in stub).
            options: Optional tool options.

        Returns:
            ToolResult: Pre-baked result instance.
        """
        return self._result


def _setup_tool_manager(
    monkeypatch: pytest.MonkeyPatch,
    tools: dict[str, FakeTool],
) -> None:
    """Configure tool manager stubs to return provided tools.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        tools: Mapping of tool name to FakeTool instance.
    """
    tools_dict = tools

    def fake_get_tools(
        tools: str | None,
        action: str,
        **_kwargs: object,
    ) -> ToolsToRunResult:
        return ToolsToRunResult(to_run=list(tools_dict.keys()))

    monkeypatch.setattr(te, "get_tools_to_run", fake_get_tools, raising=True)

    def fake_get_tool(name: str) -> FakeTool:
        return tools_dict[name.lower()]

    monkeypatch.setattr(tool_manager, "get_tool", fake_get_tool, raising=True)

    def noop_write_reports_from_results(
        self: Any,
        results: list[ToolResult],
    ) -> None:
        return None

    monkeypatch.setattr(
        OutputManager,
        "write_reports_from_results",
        noop_write_reports_from_results,
        raising=True,
    )


def _stub_logger(monkeypatch: pytest.MonkeyPatch, fake_logger: Any) -> None:
    """Patch create_logger to return a FakeLogger instance.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        fake_logger: FakeLogger fixture instance.
    """
    import lintro.utils.console as cl

    monkeypatch.setattr(cl, "create_logger", lambda **k: fake_logger, raising=True)


def test_executor_check_success(
    monkeypatch: pytest.MonkeyPatch,
    fake_logger: Any,
) -> None:
    """Exit with 0 when check succeeds and has zero issues.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        fake_logger: FakeLogger fixture.
    """
    _stub_logger(monkeypatch, fake_logger)
    result = ToolResult(name="ruff", success=True, output="", issues_count=0)
    _setup_tool_manager(
        monkeypatch,
        {"ruff": FakeTool("ruff", can_fix=True, result=result)},
    )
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


def test_executor_check_failure(
    monkeypatch: pytest.MonkeyPatch,
    fake_logger: Any,
) -> None:
    """Exit with 1 when check succeeds but issues are reported.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        fake_logger: FakeLogger fixture.
    """
    _stub_logger(monkeypatch, fake_logger)
    result = ToolResult(name="ruff", success=True, output="something", issues_count=2)
    _setup_tool_manager(
        monkeypatch,
        {"ruff": FakeTool("ruff", can_fix=True, result=result)},
    )
    code = run_lint_tools_simple(
        action="check",
        paths=["."],
        tools="all",
        tool_options=None,
        exclude=None,
        include_venv=False,
        group_by="file",
        output_format="grid",
        verbose=True,
        raw_output=False,
    )
    assert_that(code).is_equal_to(1)


def test_executor_fmt_success_with_counts(
    monkeypatch: pytest.MonkeyPatch,
    fake_logger: Any,
) -> None:
    """Exit with 0 when format succeeds and counts are populated.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        fake_logger: Fake logger fixture.
    """
    _stub_logger(monkeypatch, fake_logger)
    result = ToolResult(
        name="prettier",
        success=True,
        output="Fixed 2 issue(s)\nFound 0 issue(s) that cannot be auto-fixed",
        issues_count=0,
        fixed_issues_count=2,
        remaining_issues_count=0,
    )
    _setup_tool_manager(
        monkeypatch,
        {"prettier": FakeTool("prettier", can_fix=True, result=result)},
    )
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


def test_executor_json_output(
    monkeypatch: pytest.MonkeyPatch,
    fake_logger: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Emit JSON output containing action and results when requested.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        fake_logger: Fake logger fixture.
        capsys: Pytest capture fixture for stdout.
    """
    _stub_logger(monkeypatch, fake_logger)
    t1 = ToolResult(name="ruff", success=True, output="", issues_count=1)
    t2 = ToolResult(
        name="prettier",
        success=True,
        output="",
        issues_count=0,
        fixed_issues_count=1,
        remaining_issues_count=0,
    )
    _setup_tool_manager(
        monkeypatch,
        {
            "ruff": FakeTool("ruff", can_fix=True, result=t1),
            "prettier": FakeTool("prettier", can_fix=True, result=t2),
        },
    )
    code = run_lint_tools_simple(
        action="check",
        paths=["."],
        tools="all",
        tool_options=None,
        exclude=None,
        include_venv=False,
        group_by="auto",
        output_format="json",
        verbose=False,
        raw_output=False,
    )
    assert_that(code).is_equal_to(1)
    out = capsys.readouterr().out
    data = json.loads(out)
    # JSON output includes results and summary sections
    assert_that("results" in data and len(data["results"]) >= 2).is_true()
    assert_that("summary" in data).is_true()


def test_executor_json_stdout_is_clean_and_banners_go_to_stderr(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Route decorative banners to stderr so stdout is a single JSON document.

    Regression test for #1045: with ``--output-format json`` the real console
    logger must emit banners/progress to stderr, leaving stdout parseable.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        capsys: Pytest capture fixture for stdout/stderr.
    """
    # Intentionally do NOT stub the logger so real banner routing is exercised.
    result = ToolResult(name="ruff", success=False, output="raw", issues_count=2)
    _setup_tool_manager(
        monkeypatch,
        {"ruff": FakeTool("ruff", can_fix=True, result=result)},
    )
    code = run_lint_tools_simple(
        action="check",
        paths=["."],
        tools="all",
        tool_options=None,
        exclude=None,
        include_venv=False,
        group_by="auto",
        output_format="json",
        verbose=False,
        raw_output=False,
    )
    assert_that(code).is_equal_to(1)

    captured = capsys.readouterr()
    # stdout must be a single parseable JSON document.
    data = json.loads(captured.out)
    assert_that(data).contains_key("results")
    assert_that(data).contains_key("summary")
    # Check-mode remaining mirrors total_issues rather than a constant 0.
    assert_that(data["summary"]["total_remaining"]).is_equal_to(
        data["summary"]["total_issues"],
    )
    # The banner must not pollute stdout, but must appear on stderr.
    assert_that(captured.out).does_not_contain("[LINTRO]")
    assert_that(captured.err).contains("[LINTRO]")


def test_executor_csv_stdout_is_clean_and_banners_go_to_stderr(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--output-format csv emits a single parseable CSV document on stdout.

    Regression test for #1418: markdown/csv stdout must be clean like
    json/sarif, with the human summary UI routed to stderr.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        capsys: Pytest capture fixture for stdout/stderr.
    """
    import csv as _csv
    import io as _io

    from lintro.parsers.ruff.ruff_issue import RuffIssue

    issue = RuffIssue(file="a.py", line=1, column=1, message="unused", code="F401")
    result = ToolResult(
        name="ruff",
        success=False,
        output="raw",
        issues_count=1,
        issues=[issue],
    )
    _setup_tool_manager(
        monkeypatch,
        {"ruff": FakeTool("ruff", can_fix=True, result=result)},
    )
    code = run_lint_tools_simple(
        action="check",
        paths=["."],
        tools="all",
        tool_options=None,
        exclude=None,
        include_venv=False,
        group_by="auto",
        output_format="csv",
        verbose=False,
        raw_output=False,
    )
    assert_that(code).is_equal_to(1)

    captured = capsys.readouterr()
    # stdout must parse as CSV with the expected header.
    reader = _csv.reader(_io.StringIO(captured.out))
    rows = list(reader)
    assert_that(rows[0]).is_equal_to(
        # ``notes`` follows the original columns, which keep their places.
        [
            "tool",
            "issues_count",
            "file",
            "line",
            "code",
            "message",
            "doc_url",
            "notes",
            "duration_seconds",
            "skipped",
            "skip_reason",
        ],
    )
    assert_that(any("F401" in row for row in rows[1:])).is_true()
    # The human UI must not pollute stdout, but must appear on stderr.
    assert_that(captured.out).does_not_contain("[LINTRO]")
    assert_that(captured.out).does_not_contain("Configuration")
    assert_that(captured.err).contains("[LINTRO]")


def _without_duration(payload: bytes) -> bytes:
    """Drop the ``duration_seconds`` cell, which is a real clock reading.

    Args:
        payload: A CSV document with a ``duration_seconds`` column.

    Returns:
        The document with that column removed from every row.
    """
    import csv as _csv
    import io as _io

    rows = list(_csv.reader(_io.StringIO(payload.decode("utf-8"), newline="")))
    at = rows[0].index("duration_seconds")
    out = _io.StringIO(newline="")
    _csv.writer(out).writerows([row[:at] + row[at + 1 :] for row in rows])
    return out.getvalue().encode("utf-8")


def test_executor_csv_stdout_bytes_match_file_artifact(
    monkeypatch: pytest.MonkeyPatch,
    capsysbinary: pytest.CaptureFixture[bytes],
    tmp_path: Path,
) -> None:
    r"""--output-format csv stdout is byte-identical to the --output artifact.

    Regression test for #1665: the csv module emits ``\r\n`` terminators and
    a text-mode stdout would translate every ``\n`` a second time on Windows,
    yielding ``\r\r\n``. Assertions are on raw bytes because a decoded-text
    comparison cannot observe the doubled carriage return.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        capsysbinary: Pytest capture fixture yielding raw stdout/stderr bytes.
        tmp_path: Temporary directory for the CSV artifact.
    """
    import csv as _csv
    import io as _io

    from lintro.enums.action import Action
    from lintro.enums.output_format import OutputFormat
    from lintro.parsers.ruff.ruff_issue import RuffIssue
    from lintro.utils.output.file_writer import write_output_file

    # A non-ASCII message exercises the explicit UTF-8 encode that the fix
    # relies on; an ASCII-only payload would pass even if the encoding were
    # swapped or left to the platform default.
    non_ascii_message = "unused import café"

    issue = RuffIssue(
        file="a.py",
        line=1,
        column=1,
        message=non_ascii_message,
        code="F401",
    )

    def _make_result() -> ToolResult:
        return ToolResult(
            name="ruff",
            success=False,
            output="raw",
            issues_count=1,
            issues=[issue],
        )

    _setup_tool_manager(
        monkeypatch,
        {"ruff": FakeTool("ruff", can_fix=True, result=_make_result())},
    )
    code = run_lint_tools_simple(
        action="check",
        paths=["."],
        tools="all",
        tool_options=None,
        exclude=None,
        include_venv=False,
        group_by="auto",
        output_format="csv",
        verbose=False,
        raw_output=False,
    )
    assert_that(code).is_equal_to(1)
    stdout_bytes = capsysbinary.readouterr().out

    artifact = tmp_path / "report.csv"
    write_output_file(
        output_path=str(artifact),
        output_format=OutputFormat.CSV,
        all_results=[_make_result()],
        action=Action.CHECK,
        total_issues=1,
        total_fixed=0,
    )
    artifact_bytes = artifact.read_bytes()

    # The stdout payload and the file artifact must not drift apart.
    assert_that(_without_duration(stdout_bytes)).is_equal_to(
        _without_duration(artifact_bytes),
    )
    # Neither side may carry a doubled carriage return.
    assert_that(stdout_bytes).does_not_contain(b"\r\r")
    assert_that(artifact_bytes).does_not_contain(b"\r\r")
    # RFC 4180 terminators survive intact.
    assert_that(stdout_bytes).contains(b"\r\n")
    # The non-ASCII field must go out as UTF-8 on both sides, pinning the
    # explicit encode rather than any platform-default codec.
    assert_that(stdout_bytes).contains(non_ascii_message.encode("utf-8"))
    assert_that(artifact_bytes).contains(non_ascii_message.encode("utf-8"))
    # The payload still round-trips through csv.reader.
    rows = list(_csv.reader(_io.StringIO(stdout_bytes.decode("utf-8"))))
    assert_that(rows[0]).is_equal_to(
        # ``notes`` follows the original columns, which keep their places.
        [
            "tool",
            "issues_count",
            "file",
            "line",
            "code",
            "message",
            "doc_url",
            "notes",
            "duration_seconds",
            "skipped",
            "skip_reason",
        ],
    )
    assert_that(rows).is_length(2)
    assert_that(rows[1][0]).is_equal_to("ruff")
    assert_that(rows[1][4]).is_equal_to("F401")
    assert_that(rows[1][5]).is_equal_to(non_ascii_message)


def test_executor_csv_stdout_survives_windows_newline_translation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    r"""--output-format csv does not double carriage returns on Windows stdout.

    Regression test for #1665. POSIX text streams perform no newline
    translation, so a byte comparison on Linux/macOS alone cannot observe the
    bug. This test substitutes a stdout that translates ``\n`` to ``\r\n``
    exactly like a Windows console does, which makes the doubled ``\r\r\n``
    reproducible on every platform.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Temporary directory for the CSV artifact.
    """
    import io as _io
    import sys as _sys

    from lintro.enums.action import Action
    from lintro.enums.output_format import OutputFormat
    from lintro.parsers.ruff.ruff_issue import RuffIssue
    from lintro.utils.output.file_writer import write_output_file

    issue = RuffIssue(file="a.py", line=1, column=1, message="unused", code="F401")

    def _make_result() -> ToolResult:
        return ToolResult(
            name="ruff",
            success=False,
            output="raw",
            issues_count=1,
            issues=[issue],
        )

    _setup_tool_manager(
        monkeypatch,
        {"ruff": FakeTool("ruff", can_fix=True, result=_make_result())},
    )
    raw_stdout = _io.BytesIO()
    # newline="\r\n" reproduces the Windows console's text-mode translation.
    windows_stdout = _io.TextIOWrapper(
        raw_stdout,
        encoding="utf-8",
        newline="\r\n",
    )
    monkeypatch.setattr(_sys, "stdout", windows_stdout)
    run_lint_tools_simple(
        action="check",
        paths=["."],
        tools="all",
        tool_options=None,
        exclude=None,
        include_venv=False,
        group_by="auto",
        output_format="csv",
        verbose=False,
        raw_output=False,
    )
    windows_stdout.flush()
    stdout_bytes = raw_stdout.getvalue()

    artifact = tmp_path / "report.csv"
    write_output_file(
        output_path=str(artifact),
        output_format=OutputFormat.CSV,
        all_results=[_make_result()],
        action=Action.CHECK,
        total_issues=1,
        total_fixed=0,
    )

    assert_that(stdout_bytes).does_not_contain(b"\r\r")
    assert_that(_without_duration(stdout_bytes)).is_equal_to(
        _without_duration(artifact.read_bytes()),
    )


def test_executor_markdown_stdout_is_clean_and_banners_go_to_stderr(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--output-format markdown emits a clean Markdown report on stdout.

    Regression test for #1418.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        capsys: Pytest capture fixture for stdout/stderr.
    """
    from lintro.parsers.ruff.ruff_issue import RuffIssue

    issue = RuffIssue(file="a.py", line=1, column=1, message="unused", code="F401")
    result = ToolResult(
        name="ruff",
        success=False,
        output="raw",
        issues_count=1,
        issues=[issue],
    )
    _setup_tool_manager(
        monkeypatch,
        {"ruff": FakeTool("ruff", can_fix=True, result=result)},
    )
    code = run_lint_tools_simple(
        action="check",
        paths=["."],
        tools="all",
        tool_options=None,
        exclude=None,
        include_venv=False,
        group_by="auto",
        output_format="markdown",
        verbose=False,
        raw_output=False,
    )
    assert_that(code).is_equal_to(1)

    captured = capsys.readouterr()
    assert_that(captured.out.startswith("# Lintro Report")).is_true()
    assert_that(captured.out).contains("| Tool | Issues |")
    # No braille art, Configuration box, or run banner on stdout.
    assert_that(captured.out).does_not_contain("Configuration")
    assert_that(captured.out).does_not_contain("[LINTRO]")
    assert_that(captured.out).does_not_contain("⣿")
    assert_that(captured.err).contains("[LINTRO]")


def test_executor_handles_tool_failure_with_output(
    monkeypatch: pytest.MonkeyPatch,
    fake_logger: Any,
    tmp_path: Path,
) -> None:
    """Return non-zero when a tool fails but emits output (coverage branch).

    Args:
        monkeypatch: pytest monkeypatch fixture
        fake_logger: Fake logger fixture.
        tmp_path: pytest tmp_path fixture
    """
    _stub_logger(monkeypatch, fake_logger)
    failing = ToolResult(name="bandit", success=False, output="oops", issues_count=0)
    _setup_tool_manager(
        monkeypatch,
        {"bandit": FakeTool("bandit", can_fix=False, result=failing)},
    )
    code = run_lint_tools_simple(
        action="check",
        paths=[str(tmp_path)],
        tools="all",
        tool_options=None,
        exclude=None,
        include_venv=False,
        group_by="auto",
        output_format="plain",
        verbose=False,
        raw_output=False,
    )
    assert_that(code).is_equal_to(1)


def test_parse_tool_options_typed_values() -> None:
    """Ensure --tool-options parsing coerces values into proper types.

    Supported coercions:
    - booleans (True/False)
    - None/null
    - integers/floats
    - lists via pipe separation (E|F|W)
    """
    opt_str = (
        "ruff:unsafe_fixes=True,ruff:line_length=88,ruff:target_version=py313,"
        "ruff:select=E|F,prettier:verbose_fix_output=false,yamllint:strict=None,"
        "ruff:ratio=0.5"
    )
    from lintro.utils.tool_options import parse_tool_options

    parsed = parse_tool_options(opt_str)
    assert_that(
        isinstance(parsed["ruff"]["unsafe_fixes"], bool)
        and parsed["ruff"]["unsafe_fixes"],
    ).is_true()
    assert_that(
        isinstance(parsed["ruff"]["line_length"], int)
        and parsed["ruff"]["line_length"] == 88,
    ).is_true()
    assert_that(parsed["ruff"]["target_version"]).is_equal_to("py313")
    assert_that(parsed["ruff"]["select"]).is_equal_to(["E", "F"])
    assert_that(parsed["prettier"]["verbose_fix_output"] is False).is_true()
    assert_that(parsed["yamllint"]["strict"]).is_none()
    assert_that(
        isinstance(parsed["ruff"]["ratio"], float) and parsed["ruff"]["ratio"] == 0.5,
    ).is_true()


def test_executor_unknown_tool(
    monkeypatch: pytest.MonkeyPatch,
    fake_logger: Any,
) -> None:
    """Exit with 1 when an unknown tool is requested.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        fake_logger: Fake logger fixture.
    """
    _stub_logger(monkeypatch, fake_logger)

    def raise_value_error(_tools: str | None, _action: str, **_kwargs: object) -> Never:
        raise ValueError("unknown tool")

    monkeypatch.setattr(te, "get_tools_to_run", raise_value_error, raising=True)
    code = run_lint_tools_simple(
        action="check",
        paths=["."],
        tools="unknown",
        tool_options=None,
        exclude=None,
        include_venv=False,
        group_by="auto",
        output_format="grid",
        verbose=False,
        raw_output=False,
    )
    assert_that(code).is_equal_to(1)


class CallTrackingTool(FakeTool):
    """FakeTool that records whether check() or fix() was invoked.

    Used to prove that ``--dry-run`` executes tools in read-only check mode
    and never invokes ``fix()`` (which would modify files).
    """

    def __init__(self, name: str, can_fix: bool, result: ToolResult) -> None:
        """Initialize the call-tracking tool.

        Args:
            name: Tool name.
            can_fix: Whether fixes are supported.
            result: Result object to return from check/fix.
        """
        super().__init__(name, can_fix, result)
        self.checked = False
        self.fixed = False

    def check(
        self,
        paths: list[str],
        options: dict[str, Any] | None = None,
    ) -> ToolResult:
        """Record that the check path ran and return the stored result.

        Args:
            paths: Target paths (ignored in stub).
            options: Optional tool options.

        Returns:
            ToolResult: Pre-baked result instance.
        """
        self.checked = True
        return self._result

    def fix(
        self,
        paths: list[str],
        options: dict[str, Any] | None = None,
    ) -> ToolResult:
        """Record that the fix path ran and return the stored result.

        Args:
            paths: Target paths (ignored in stub).
            options: Optional tool options.

        Returns:
            ToolResult: Pre-baked result instance.
        """
        self.fixed = True
        return self._result


def _console_texts(fake_logger: Any) -> str:
    """Join all console_output text passed to the fake logger.

    Args:
        fake_logger: FakeLogger instance whose calls were recorded.

    Returns:
        A single string of all console_output text arguments.
    """
    parts: list[str] = []
    for name, args, kwargs in fake_logger.calls:
        if name != "console_output":
            continue
        if "text" in kwargs:
            parts.append(str(kwargs["text"]))
        elif args:
            parts.append(str(args[0]))
    return "\n".join(parts)


def test_executor_dry_run_runs_check_not_fix(
    monkeypatch: pytest.MonkeyPatch,
    fake_logger: Any,
) -> None:
    """Dry-run fmt executes check() and never fix(), signalling exit 1.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        fake_logger: FakeLogger fixture.
    """
    _stub_logger(monkeypatch, fake_logger)
    result = ToolResult(name="ruff", success=True, output="x", issues_count=2)
    tool = CallTrackingTool("ruff", can_fix=True, result=result)
    _setup_tool_manager(monkeypatch, {"ruff": tool})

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
        dry_run=True,
    )

    assert_that(code).is_equal_to(1)
    assert_that(tool.checked).is_true()
    assert_that(tool.fixed).is_false()
    texts = _console_texts(fake_logger)
    assert_that(texts).contains("Dry run - no files modified")
    assert_that(texts).contains("Would fix 2 issues in")


def test_executor_dry_run_clean_reports_nothing(
    monkeypatch: pytest.MonkeyPatch,
    fake_logger: Any,
) -> None:
    """Dry-run fmt on a clean tree reports nothing to fix and exits 0.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        fake_logger: FakeLogger fixture.
    """
    _stub_logger(monkeypatch, fake_logger)
    result = ToolResult(name="ruff", success=True, output="", issues_count=0)
    tool = CallTrackingTool("ruff", can_fix=True, result=result)
    _setup_tool_manager(monkeypatch, {"ruff": tool})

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
        dry_run=True,
    )

    assert_that(code).is_equal_to(0)
    assert_that(tool.checked).is_true()
    assert_that(tool.fixed).is_false()
    texts = _console_texts(fake_logger)
    assert_that(texts).contains("Nothing to fix")


def test_executor_fmt_without_dry_run_invokes_fix(
    monkeypatch: pytest.MonkeyPatch,
    fake_logger: Any,
) -> None:
    """Normal fmt (no dry-run) still invokes fix() and does not regress.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        fake_logger: FakeLogger fixture.
    """
    _stub_logger(monkeypatch, fake_logger)
    result = ToolResult(
        name="ruff",
        success=True,
        output="",
        issues_count=0,
        fixed_issues_count=2,
        remaining_issues_count=0,
    )
    tool = CallTrackingTool("ruff", can_fix=True, result=result)
    _setup_tool_manager(monkeypatch, {"ruff": tool})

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
    assert_that(tool.fixed).is_true()
    assert_that(tool.checked).is_false()
    texts = _console_texts(fake_logger)
    assert_that(texts).does_not_contain("Dry run - no files modified")


def test_executor_dry_run_excludes_non_fixable_issues(
    monkeypatch: pytest.MonkeyPatch,
    fake_logger: Any,
) -> None:
    """Dry-run counts only auto-fixable issues, not all check diagnostics.

    A check-mode result carrying one fixable and one non-fixable issue must
    report a single would-fix issue and exit 1.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        fake_logger: FakeLogger fixture.
    """
    from lintro.parsers.ruff.ruff_issue import RuffIssue

    fixable = RuffIssue(
        file="a.py",
        line=1,
        column=8,
        message="`os` imported but unused",
        code="F401",
        fixable=True,
    )
    non_fixable = RuffIssue(
        file="a.py",
        line=2,
        column=1,
        message="ambiguous variable name",
        code="E741",
        fixable=False,
    )
    _stub_logger(monkeypatch, fake_logger)
    # Ruff reports success=False when it finds any diagnostics; dry-run must
    # not let that alone force a failure exit.
    result = ToolResult(
        name="ruff",
        success=False,
        output="x",
        issues_count=2,
        issues=[fixable, non_fixable],
    )
    _setup_tool_manager(
        monkeypatch,
        {"ruff": CallTrackingTool("ruff", can_fix=True, result=result)},
    )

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
        dry_run=True,
    )

    assert_that(code).is_equal_to(1)
    texts = _console_texts(fake_logger)
    assert_that(texts).contains("Would fix 1 issue in")


def test_executor_dry_run_only_non_fixable_exits_zero(
    monkeypatch: pytest.MonkeyPatch,
    fake_logger: Any,
) -> None:
    """Dry-run with only non-fixable issues reports nothing and exits 0.

    Even though the tool returns ``success=False`` (it found a diagnostic),
    dry-run must exit 0 because a real fmt run would change nothing.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        fake_logger: FakeLogger fixture.
    """
    from lintro.parsers.ruff.ruff_issue import RuffIssue

    non_fixable = RuffIssue(
        file="a.py",
        line=1,
        column=1,
        message="ambiguous variable name",
        code="E741",
        fixable=False,
    )
    _stub_logger(monkeypatch, fake_logger)
    result = ToolResult(
        name="ruff",
        success=False,
        output="x",
        issues_count=1,
        issues=[non_fixable],
    )
    _setup_tool_manager(
        monkeypatch,
        {"ruff": CallTrackingTool("ruff", can_fix=True, result=result)},
    )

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
        dry_run=True,
    )

    assert_that(code).is_equal_to(0)
    texts = _console_texts(fake_logger)
    assert_that(texts).contains("Nothing to fix")
    assert_that(texts).does_not_contain("Would fix")


@pytest.mark.parametrize(
    ("tool_name", "issue"),
    [
        ("prettier", PrettierIssue(file="a.js", message="Would reformat")),
        ("oxfmt", OxfmtIssue(file="a.js", message="Would reformat")),
        ("taplo", TaploIssue(file="a.toml", message="Would reformat")),
        ("sqlfluff", SqlfluffIssue(file="a.sql", message="Would reformat")),
        ("clippy", ClippyIssue(file="a.rs", message="Lint diagnostic")),
    ],
)
def test_executor_dry_run_treats_formatter_issues_without_flag_as_fixable(
    monkeypatch: pytest.MonkeyPatch,
    fake_logger: Any,
    tool_name: str,
    issue: BaseIssue,
) -> None:
    """Formatter issues without a native per-issue flag count as would-fix.

    Declaring a conservative default on BaseIssue must not hide the changes
    these formatters would apply.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        fake_logger: FakeLogger fixture.
        tool_name: Formatter being previewed.
        issue: A formatting diagnostic using its model's default fixability.
    """
    _stub_logger(monkeypatch, fake_logger)
    result = ToolResult(
        name=tool_name,
        success=False,
        output="x",
        issues_count=1,
        issues=[issue],
    )
    tool = CallTrackingTool(tool_name, can_fix=True, result=result)
    _setup_tool_manager(monkeypatch, {tool_name: tool})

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
        dry_run=True,
    )

    assert_that(code).is_equal_to(1)
    assert_that(tool.checked).is_true()
    assert_that(tool.fixed).is_false()
    texts = _console_texts(fake_logger)
    assert_that(texts).contains("Would fix 1 issue in")
    assert_that(texts).does_not_contain("Nothing to fix")


def test_executor_diff_mixed_targets_warns_non_repo_full_scan(
    monkeypatch: pytest.MonkeyPatch,
    fake_logger: Any,
) -> None:
    """Mixed repo/non-repo ``--diff`` targets warn that non-repo paths full-scan.

    Regression for #1618: the changed-file count only covers repository targets,
    so a warning must flag that non-repo targets are scanned in full and the
    count is not the whole scan scope.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        fake_logger: FakeLogger fixture.
    """
    _stub_logger(monkeypatch, fake_logger)
    result = ToolResult(name="ruff", success=True, output="x", issues_count=0)
    tool = CallTrackingTool("ruff", can_fix=True, result=result)
    _setup_tool_manager(monkeypatch, {"ruff": tool})

    import lintro.utils.git_diff as git_diff

    monkeypatch.setattr(
        git_diff,
        "resolve_git_cwd_from_paths",
        lambda paths: {"/repo": ["/repo/src"], None: ["/outside"]},
    )
    monkeypatch.setattr(
        git_diff,
        "get_changed_files_for_paths",
        lambda base, paths: frozenset({"/repo/src/a.py"}),
    )

    run_lint_tools_simple(
        action="check",
        paths=["/repo/src", "/outside"],
        tools="all",
        tool_options=None,
        exclude=None,
        include_venv=False,
        group_by="auto",
        output_format="grid",
        verbose=False,
        raw_output=False,
        dry_run=False,
        diff_base="main",
    )

    texts = _console_texts(fake_logger)
    assert_that(texts).contains("scanned in full (not")
    assert_that(texts).contains("Diff mode: scanning 1 file(s)")


def test_executor_diff_repo_only_targets_no_warning(
    monkeypatch: pytest.MonkeyPatch,
    fake_logger: Any,
) -> None:
    """Repository-only ``--diff`` targets do not emit the mixed-scope warning.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        fake_logger: FakeLogger fixture.
    """
    _stub_logger(monkeypatch, fake_logger)
    result = ToolResult(name="ruff", success=True, output="x", issues_count=0)
    tool = CallTrackingTool("ruff", can_fix=True, result=result)
    _setup_tool_manager(monkeypatch, {"ruff": tool})

    import lintro.utils.git_diff as git_diff

    monkeypatch.setattr(
        git_diff,
        "resolve_git_cwd_from_paths",
        lambda paths: {"/repo": ["/repo/src"]},
    )
    monkeypatch.setattr(
        git_diff,
        "get_changed_files_for_paths",
        lambda base, paths: frozenset({"/repo/src/a.py"}),
    )

    run_lint_tools_simple(
        action="check",
        paths=["/repo/src"],
        tools="all",
        tool_options=None,
        exclude=None,
        include_venv=False,
        group_by="auto",
        output_format="grid",
        verbose=False,
        raw_output=False,
        dry_run=False,
        diff_base="main",
    )

    texts = _console_texts(fake_logger)
    assert_that(texts).does_not_contain("scanned in full")
    assert_that(texts).contains("Diff mode: scanning")
