"""End-to-end tests for the ``lintro_check`` / ``lintro_format`` MCP tools.

Every test drives a real :class:`mcp.client.Client` over in-memory streams
against the same ``Server`` object the stdio transport serves, and every one
runs the real ``ruff`` binary against a throwaway workspace. Stubbing the
runner would leave the interesting part — that a dry run really does leave the
tree byte-identical — untested.
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TypeVar

import pytest
from assertpy import assert_that
from mcp.client import Client
from mcp.types import CallToolResult, Tool

from lintro.enums.action import Action
from lintro.enums.probe_failure import ProbeFailure
from lintro.mcp.toolkits.lint import build_lint_toolkit
from lintro.models.core.tool_result import ToolResult
from lintro.utils.json_output import create_json_output
from lintro.utils.tool_metadata import ToolNote, with_tool_notes
from tests.unit.mcp.session_helpers import (
    call_tool_with_results,
    payload_from_result,
    run_in_memory_client,
)

_T = TypeVar("_T")

_UNFORMATTED = "import os\nx    =  1\n"
_UNFIXABLE = "undefined_name_here\n"


def _run_session(
    *,
    workspace: Path,
    check: Callable[[Client], Awaitable[_T]],
) -> _T:
    """Run ``check`` against a connected in-memory MCP client.

    Args:
        workspace: Workspace root for the server under test.
        check: Async callback receiving an initialized client.

    Returns:
        Whatever ``check`` returns.
    """
    return run_in_memory_client(workspace=workspace, check=check)


def _payload(result: CallToolResult) -> dict[str, Any]:
    """Extract a tool result payload as a dict.

    Args:
        result: The ``CallToolResult`` returned by ``client.call_tool``.

    Returns:
        The payload the server sent.
    """
    return payload_from_result(result)


def _call(
    *,
    workspace: Path,
    tool: str,
    arguments: dict[str, Any],
) -> tuple[CallToolResult, dict[str, Any]]:
    """Call one MCP tool and return its raw result and decoded payload.

    Args:
        workspace: Workspace root for the server under test.
        tool: Tool name to call.
        arguments: Tool arguments.

    Returns:
        The ``CallToolResult`` and its payload.
    """

    async def _check(
        session: Client,
    ) -> tuple[CallToolResult, dict[str, Any]]:
        result = await session.call_tool(name=tool, arguments=arguments)
        return result, _payload(result)

    return _run_session(workspace=workspace, check=_check)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """Create a throwaway Python workspace with one unformatted module.

    Args:
        tmp_path: Pytest-provided temporary directory.

    Returns:
        Path: The resolved workspace root.
    """
    (tmp_path / "bad.py").write_text(_UNFORMATTED, encoding="utf-8")
    return tmp_path.resolve()


def test_lint_tools_schema_describes_language_scoped_default(
    tmp_path: Path,
) -> None:
    """MCP check/format tools advertise the no-config language-detected default.

    Args:
        tmp_path: Pytest-provided temporary directory.
    """
    specs = {spec.name: spec for spec in build_lint_toolkit(workspace=tmp_path)}
    for name in ("lintro_check", "lintro_format"):
        description = specs[name].input_schema["properties"]["tools"]["description"]
        assert_that(description).contains("language-detected")
        assert_that(description).contains("['all']")


def test_lint_tools_are_listed_with_their_annotations(workspace: Path) -> None:
    """Both tools are advertised with the safety hints their contract implies."""

    async def _check(session: Client) -> dict[str, Tool]:
        listed = await session.list_tools()
        return {tool.name: tool for tool in listed.tools}

    tools = _run_session(workspace=workspace, check=_check)

    assert_that(tools).contains_key("lintro_check", "lintro_format")

    check_hints = tools["lintro_check"].annotations
    assert check_hints is not None
    assert_that(check_hints.read_only_hint).is_true()
    assert_that(check_hints.destructive_hint).is_false()
    assert_that(check_hints.idempotent_hint).is_true()

    format_hints = tools["lintro_format"].annotations
    assert format_hints is not None
    assert_that(format_hints.read_only_hint).is_false()
    assert_that(format_hints.destructive_hint).is_true()
    assert_that(format_hints.idempotent_hint).is_false()


def test_check_returns_structured_findings_and_tool_summary(workspace: Path) -> None:
    """lintro_check reports findings and a per-tool summary, changing nothing."""
    before = (workspace / "bad.py").read_bytes()

    result, payload = _call(
        workspace=workspace,
        tool="lintro_check",
        arguments={"tools": ["ruff"]},
    )

    assert_that(result.is_error).is_false()
    assert_that(payload["findings"]).is_not_empty()
    finding = payload["findings"][0]
    assert_that(finding).contains_key(
        "tool",
        "file",
        "line",
        "column",
        "rule",
        "severity",
        "message",
        "fixable",
    )
    assert_that(finding["tool"]).is_equal_to("ruff")

    summary = payload["tools"][0]
    assert_that(summary["tool"]).is_equal_to("ruff")
    assert_that(summary["status"]).is_equal_to("issues")
    assert_that(summary["issue_count"]).is_greater_than(0)
    assert_that(summary["duration"]).is_greater_than_or_equal_to(0.0)
    assert_that(payload["summary"]["success"]).is_false()
    assert_that((workspace / "bad.py").read_bytes()).is_equal_to(before)


def test_check_on_a_clean_workspace_returns_no_findings(tmp_path: Path) -> None:
    """A workspace with nothing to report yields an empty findings array."""
    (tmp_path / "good.py").write_text("x = 1\n", encoding="utf-8")

    result, payload = _call(
        workspace=tmp_path.resolve(),
        tool="lintro_check",
        arguments={"tools": ["ruff"]},
    )

    assert_that(result.is_error).is_false()
    assert_that(payload["findings"]).is_empty()
    assert_that(payload["summary"]["total_findings"]).is_equal_to(0)
    assert_that(payload["tools"][0]["status"]).is_equal_to("passed")
    assert_that(payload["summary"]["success"]).is_true()


def test_check_respects_the_tools_filter(workspace: Path) -> None:
    """Only the requested tool appears in the per-tool summary."""
    _result, payload = _call(
        workspace=workspace,
        tool="lintro_check",
        arguments={"tools": ["ruff"]},
    )

    assert_that([summary["tool"] for summary in payload["tools"]]).is_equal_to(["ruff"])


def test_check_rejects_an_unknown_tool_with_tool_unavailable(workspace: Path) -> None:
    """An unregistered tool name is refused rather than silently ignored."""
    result, payload = _call(
        workspace=workspace,
        tool="lintro_check",
        arguments={"tools": ["not-a-real-linter"]},
    )

    assert_that(result.is_error).is_true()
    envelope = payload["error"]
    assert_that(envelope["code"]).is_equal_to("tool_unavailable")
    assert_that(envelope["detail"]["tools"]).is_equal_to(["not-a-real-linter"])


def test_check_rejects_an_advisory_tool(workspace: Path) -> None:
    """Advisory AI finders belong to ``lintro review``, not to chk/fmt."""
    result, payload = _call(
        workspace=workspace,
        tool="lintro_check",
        arguments={"tools": ["idiom-review"]},
    )

    assert_that(result.is_error).is_true()
    assert_that(payload["error"]["code"]).is_equal_to("tool_unavailable")
    assert_that(payload["error"]["message"]).contains("advisory")


def test_check_rejects_a_tool_the_workspace_config_disabled(tmp_path: Path) -> None:
    """A requested tool the config turned off is refused, not silently skipped."""
    workspace = tmp_path.resolve()
    (workspace / "bad.py").write_text(_UNFORMATTED, encoding="utf-8")
    (workspace / ".lintro-config.yaml").write_text(
        "tools:\n  ruff:\n    enabled: false\n",
        encoding="utf-8",
    )

    result, payload = _call(
        workspace=workspace,
        tool="lintro_check",
        arguments={"tools": ["ruff"]},
    )

    assert_that(result.is_error).is_true()
    envelope = payload["error"]
    assert_that(envelope["code"]).is_equal_to("tool_unavailable")
    assert_that(envelope["detail"]["skipped"]).contains_key("ruff")


def test_check_rejects_a_path_outside_the_workspace(workspace: Path) -> None:
    """A path argument escaping the workspace is refused before dispatch."""
    result, payload = _call(
        workspace=workspace,
        tool="lintro_check",
        arguments={"paths": ["../elsewhere"], "tools": ["ruff"]},
    )

    assert_that(result.is_error).is_true()
    assert_that(payload["error"]["code"]).is_equal_to("workspace_violation")


def test_check_rejects_arguments_that_violate_the_schema(workspace: Path) -> None:
    """Unknown properties are rejected by the tool's own JSON Schema."""
    result, payload = _call(
        workspace=workspace,
        tool="lintro_check",
        arguments={"nonsense": True},
    )

    assert_that(result.is_error).is_true()
    assert_that(payload["error"]["code"]).is_equal_to("invalid_input")


def test_format_dry_run_returns_diffs_and_leaves_the_tree_untouched(
    workspace: Path,
) -> None:
    """The default dry run reports a real diff without writing anything."""
    before = (workspace / "bad.py").read_bytes()

    result, payload = _call(
        workspace=workspace,
        tool="lintro_format",
        arguments={"tools": ["ruff"]},
    )

    assert_that(result.is_error).is_false()
    assert_that(payload["dry_run"]).is_true()
    assert_that(payload["changed_files"]).is_equal_to(["bad.py"])

    diff = payload["diffs"][0]
    assert_that(diff["file"]).is_equal_to("bad.py")
    assert_that(diff["diff"]).contains("--- a/bad.py", "+++ b/bad.py", "-import os")
    assert_that((workspace / "bad.py").read_bytes()).is_equal_to(before)


def test_format_apply_writes_the_changes_and_reports_them(workspace: Path) -> None:
    """dry_run=false applies the formatting and still returns the diffs."""
    before = (workspace / "bad.py").read_bytes()

    result, payload = _call(
        workspace=workspace,
        tool="lintro_format",
        arguments={"tools": ["ruff"], "dry_run": False},
    )

    assert_that(result.is_error).is_false()
    assert_that(payload["dry_run"]).is_false()
    assert_that(payload["changed_files"]).is_equal_to(["bad.py"])
    assert_that(payload["diffs"][0]["diff"]).contains("-import os")

    after = (workspace / "bad.py").read_bytes()
    assert_that(after).is_not_equal_to(before)
    assert_that(after.decode("utf-8")).does_not_contain("import os")


def test_format_reports_only_the_findings_it_could_not_fix(tmp_path: Path) -> None:
    """After a fix run the findings array is the residue, not the whole run."""
    workspace = tmp_path.resolve()
    (workspace / "bad.py").write_text(_UNFORMATTED + _UNFIXABLE, encoding="utf-8")

    _result, payload = _call(
        workspace=workspace,
        tool="lintro_format",
        arguments={"tools": ["ruff"]},
    )

    rules = {finding["rule"] for finding in payload["findings"]}
    assert_that(rules).contains("F821")
    assert_that(rules).does_not_contain("F401")
    assert_that(payload["tools"][0]["net_resolved"]).is_greater_than(0)
    assert_that(payload["tools"][0]["fixed_count"]).is_greater_than(0)


def test_format_on_a_clean_workspace_reports_no_changes(tmp_path: Path) -> None:
    """Nothing to format means no changed files and no diffs."""
    workspace = tmp_path.resolve()
    (workspace / "good.py").write_text("x = 1\n", encoding="utf-8")

    result, payload = _call(
        workspace=workspace,
        tool="lintro_format",
        arguments={"tools": ["ruff"]},
    )

    assert_that(result.is_error).is_false()
    assert_that(payload["changed_files"]).is_empty()
    assert_that(payload["diffs"]).is_empty()


def test_check_does_not_leave_run_logs_in_the_workspace(workspace: Path) -> None:
    """A read-only tool keeps its promise: no .lintro directory is created."""
    result, _payload = _call(
        workspace=workspace,
        tool="lintro_check",
        arguments={"tools": ["ruff"]},
    )

    assert_that(result.is_error).is_false()
    assert_that((workspace / ".lintro").exists()).is_false()


def test_a_call_does_not_leak_the_log_directory_override(workspace: Path) -> None:
    """LINTRO_LOG_DIR is restored, so the redirect cannot follow other callers."""
    before = os.environ.get("LINTRO_LOG_DIR")

    _call(workspace=workspace, tool="lintro_check", arguments={"tools": ["ruff"]})

    assert_that(os.environ.get("LINTRO_LOG_DIR")).is_equal_to(before)


def test_a_call_restores_the_working_directory(workspace: Path) -> None:
    """The process cwd is anchored for the run and handed back afterwards."""
    before = Path.cwd()

    _call(workspace=workspace, tool="lintro_check", arguments={"tools": ["ruff"]})

    assert_that(Path.cwd()).is_equal_to(before)


def test_format_rejects_a_tool_that_cannot_format(workspace: Path) -> None:
    """Asking a check-only tool to format is refused, not silently downgraded."""
    result, payload = _call(
        workspace=workspace,
        tool="lintro_format",
        arguments={"tools": ["bandit"]},
    )

    assert_that(result.is_error).is_true()
    assert_that(payload["error"]["code"]).is_equal_to("tool_unavailable")


def _gap_results() -> list[ToolResult]:
    """Build results for a clean, a noted, a skipped and an unavailable tool.

    Returns:
        The four results, in run order.
    """
    return [
        ToolResult(name="clean", success=True),
        ToolResult(
            name="semgrep",
            success=True,
            metadata=with_tool_notes(
                {},
                [
                    ToolNote(
                        summary="2 symlinks skipped",
                        message="a.py and b.py are symlinks and were not scanned",
                    ),
                ],
            ),
        ),
        ToolResult(name="hadolint", skipped=True, skip_reason="no Dockerfile"),
        ToolResult(
            name="ghost",
            success=True,
            unavailable_reason="ghost not found",
            probe_failure=ProbeFailure.BINARY_MISSING,
        ),
    ]


def test_check_carries_notes_and_did_not_run_reasons(
    workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A noted, skipped or unavailable tool cannot read as a plain pass."""
    payload = call_tool_with_results(
        workspace=workspace,
        monkeypatch=monkeypatch,
        results=_gap_results(),
    )

    by_name = {entry["tool"]: entry for entry in payload["tools"]}
    assert_that(by_name["semgrep"]["status"]).is_equal_to("passed")
    assert_that(by_name["semgrep"]["notes"]).is_length(1)
    assert_that(by_name["semgrep"]["notes"][0]["summary"]).is_equal_to(
        "2 symlinks skipped",
    )
    assert_that(by_name["hadolint"]["status"]).is_equal_to("skipped")
    assert_that(by_name["hadolint"]["skipped"]).is_true()
    assert_that(by_name["hadolint"]["skip_reason"]).is_equal_to("no Dockerfile")
    assert_that(by_name["ghost"]["status"]).is_equal_to("unavailable")
    assert_that(by_name["ghost"]["unavailable"]).is_true()
    assert_that(by_name["ghost"]["unavailable_reason"]).is_equal_to("ghost not found")
    assert_that(by_name["ghost"]["probe_failure"]).is_equal_to("binary_missing")


def test_check_clean_tool_entry_is_unchanged(
    workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A clean, complete tool keeps exactly its four original keys."""
    payload = call_tool_with_results(
        workspace=workspace,
        monkeypatch=monkeypatch,
        results=_gap_results(),
    )

    clean = next(entry for entry in payload["tools"] if entry["tool"] == "clean")
    assert_that(clean).is_equal_to(
        {"tool": "clean", "status": "passed", "issue_count": 0, "duration": None},
    )


def test_check_tool_entries_agree_with_the_json_report(
    workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every reason and note in the MCP payload matches the JSON report's."""
    results = _gap_results()
    payload = call_tool_with_results(
        workspace=workspace,
        monkeypatch=monkeypatch,
        results=results,
    )
    report = create_json_output(
        action=Action.CHECK,
        results=results,
        total_issues=0,
        total_fixed=0,
        total_remaining=0,
        exit_code=0,
    )

    for entry, json_entry in zip(payload["tools"], report["results"], strict=True):
        assert_that(entry["tool"]).is_equal_to(json_entry["tool"])
        for key in ("skipped", "unavailable", "unavailable_reason", "probe_failure"):
            if json_entry.get(key):
                assert_that(entry[key]).is_equal_to(json_entry[key])
        assert_that(entry.get("notes")).is_equal_to(
            json_entry.get("metadata", {}).get("notes"),
        )


@pytest.mark.parametrize("tool", ["lintro_check", "lintro_format"])
def test_empty_workspace_reports_no_files_not_a_plain_pass(
    tmp_path: Path,
    tool: str,
) -> None:
    """A run that found no files is ``not_run`` with ``no_files``, not passed.

    Matches the JSON report's ``status`` for the same tool (#3579).
    """
    _, payload = _call(
        workspace=tmp_path.resolve(),
        tool=tool,
        arguments={"tools": ["ruff"]},
    )

    entry = payload["tools"][0]
    assert_that(entry["tool"]).is_equal_to("ruff")
    assert_that(entry["status"]).is_equal_to("not_run")
    assert_that(entry["no_files"]).is_true()
    assert_that(entry).does_not_contain_key("skipped", "skip_reason")


@pytest.mark.parametrize("tool", ["lintro_check", "lintro_format"])
def test_run_that_checked_files_does_not_claim_no_files(
    workspace: Path,
    tool: str,
) -> None:
    """A run that inspected files carries no ``no_files`` key and ran."""
    _, payload = _call(
        workspace=workspace,
        tool=tool,
        arguments={"tools": ["ruff"]},
    )

    assert_that(payload["tools"][0]).does_not_contain_key("no_files")
    assert_that(payload["tools"][0]["status"]).is_not_equal_to("not_run")
