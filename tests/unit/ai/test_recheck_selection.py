"""Preserve the tool selection across AI generation, application and refinement."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from assertpy import assert_that

from lintro.ai.apply import apply_fixes
from lintro.ai.config import AIConfig
from lintro.ai.display.fixes import render_fixes_annotations
from lintro.ai.fix import generate_fixes
from lintro.ai.fix_context import validate_and_read_file
from lintro.ai.metadata.helpers import suggestion_to_payload
from lintro.ai.models import AIFixSuggestion
from lintro.ai.orchestrator import _resolve_issue_path
from lintro.ai.pipeline import _verify_and_refine
from lintro.ai.providers.base import AIResponse
from lintro.ai.refinement import refine_unverified_fixes
from lintro.ai.validation import validate_applied_fixes, verify_fixes
from lintro.models.core.tool_result import ToolResult

from .conftest import MockAIProvider, MockIssue


def _response(value: int) -> AIResponse:
    """Build a local reply that changes the first line.

    Args:
        value: Replacement value.

    Returns:
        Offline provider response.
    """
    return AIResponse(
        model="mock",
        content=json.dumps(
            {"original_code": "x = 1", "suggested_code": f"x = {value}"},
        ),
    )


async def test_selected_name_without_extra_refinement(
    tmp_path: Path,
    ai_config: AIConfig,
) -> None:
    """Only the link is checked and only its validated destination is written.

    Args:
        tmp_path: Workspace root.
        ai_config: Offline configuration.
    """
    target = tmp_path / "generated" / "a.py"
    target.parent.mkdir()
    target.write_text("x = 1\n")
    link = tmp_path / "source.py"
    link.symlink_to(target)
    issue = MockIssue(file=link.name, line=1, code="E501")
    selected = _resolve_issue_path(
        file=issue.file,
        workspace_root=tmp_path,
        cwd=str(tmp_path),
    )
    assert_that(selected).is_equal_to(link)
    provider = MockAIProvider(responses=[_response(2), _response(3)])
    # Prime a content-keyed cache under the other spelling.
    fixes = []
    for file in (target, link):
        fixes = await generate_fixes(
            [replace(issue, file=str(file))],
            provider,
            tool_name="black",
            workspace_root=tmp_path,
            enable_cache=True,
        )
        assert_that(fixes[0].file).is_equal_to(str(target))
        assert_that(fixes[0].selected_file).is_equal_to(str(file))
    assert_that(provider.calls).is_length(1)
    applied = apply_fixes(fixes, workspace_root=tmp_path)
    assert_that(target.read_text()).is_equal_to("x = 2\n")

    report = ToolResult(
        name="black",
        success=False,
        cwd=str(tmp_path),
        issues=[issue],
        issues_count=1,
    )
    tool = MagicMock()
    tool.copy_for_execution.return_value = tool
    tool.check.return_value = report
    with patch("lintro.tools.tool_manager.get_tool", return_value=tool):
        combined = verify_fixes(
            applied_suggestions=applied,
            by_tool={"black": (report, [replace(issue, file=str(selected))])},
            workspace_root=tmp_path,
        )
        if combined is None:
            pytest.fail("The combined check did not run")
        refined, _ = await refine_unverified_fixes(
            applied_suggestions=applied,
            validation=combined,
            provider=provider,
            ai_config=ai_config,
            workspace_root=tmp_path,
        )
        standalone = validate_applied_fixes(applied, workspace_root=tmp_path)
        assert_that(refined).is_empty()
        assert_that(provider.calls).is_length(1)

    assert_that(suggestion_to_payload(applied[0]).file).is_equal_to(str(link))
    assert_that(link.is_symlink()).is_true()
    assert_that(target.read_text()).is_equal_to("x = 2\n")
    assert_that([c.args[0] for c in tool.check.call_args_list]).is_equal_to(
        [[str(link)], [str(link)]],
    )
    for result in (combined, standalone):
        if result is None:
            pytest.fail("No verification result")
        assert_that(
            (result.verified, result.unverified, result.new_issues),
        ).is_equal_to(
            (0, 1, 0),
        )


def test_workspace_escape_is_refused_before_reading(tmp_path: Path) -> None:
    """A link outside the workspace never becomes a fix input.

    Args:
        tmp_path: Parent of the workspace.
    """
    root = tmp_path / "workspace"
    root.mkdir()
    target = tmp_path / "outside.py"
    target.write_text("x = 1\n")
    (root / "source.py").symlink_to(target)
    issue = MockIssue(file="source.py", line=1)
    cache: dict[str, str | None] = {}
    assert_that(
        _resolve_issue_path(file=issue.file, cwd=None, workspace_root=root),
    ).is_none()
    assert_that(validate_and_read_file(issue, cache, threading.Lock(), root)).is_none()
    assert_that(cache).is_empty()


@pytest.mark.parametrize("style", ["rules", "reordered", "no-rule", "brackets"])
async def test_batch_keeps_each_directory_selection(
    tmp_path: Path,
    style: str,
) -> None:
    """Generate once for a destination and retain each selected name.

    Args:
        tmp_path: Workspace root.
        style: How the replies name the rule. The CLI schema has no field for it.
    """
    reordered = style == "reordered"
    folder = tmp_path / "pkg"
    folder.mkdir()
    (tmp_path / "alias").symlink_to(folder, target_is_directory=True)
    target = folder / "a.py"
    target.write_text("x = 1\nx = 1\n")
    names = [tmp_path / "alias" / "a.py", target]
    issues = [
        MockIssue(
            file=str(file),
            line=line,
            code="F401" if reordered and file == target else "E501",
        )
        for file in names
        for line in (1, 2)
    ]
    replies = issues[::-1] if reordered else issues
    rules = {"no-rule": "", "brackets": "[{}]"}
    reply = AIResponse(
        model="mock",
        content=json.dumps(
            [
                {
                    "original_code": "x = 1",
                    "suggested_code": "x = 2",
                    "line": issue.line,
                    "code": rules.get(style, "{}").format(issue.code),
                }
                for issue in replies
            ],
        ),
    )
    provider = MockAIProvider(responses=[reply])
    fixes = await generate_fixes(
        issues,
        provider,
        tool_name="black",
        workspace_root=tmp_path,
    )
    assert_that(provider.calls).is_length(1)
    assert_that(fixes).is_length(len(issues))
    assert_that([(fix.selected_file, fix.line, fix.code) for fix in fixes]).is_equal_to(
        [
            (issue.file, issue.line, issue.code)
            for issue in sorted(replies, key=lambda item: item.line)
        ],
    )
    assert_that({fix.file for fix in fixes}).is_equal_to({str(target)})


async def test_batch_reply_for_no_single_input_is_asked_again(tmp_path: Path) -> None:
    """A reply on another line could belong to either name, so none is lost.

    Args:
        tmp_path: Workspace root.
    """
    target = tmp_path / "a.py"
    target.write_text("x = 1\n")
    (tmp_path / "link.py").symlink_to(target)
    names = [str(tmp_path / "link.py"), str(target)]
    issues = [MockIssue(file=name, line=1, code="E501") for name in names]
    fix = {"original_code": "x = 1", "suggested_code": "x = 2"}
    batch = json.dumps([fix | {"line": 7}] * 2)
    replies = [batch, json.dumps(fix), json.dumps(fix)]
    provider = MockAIProvider(
        responses=[AIResponse(model="mock", content=reply) for reply in replies],
    )

    fixes = await generate_fixes(
        issues,
        provider,
        tool_name="black",
        max_workers=1,
        workspace_root=tmp_path,
    )

    assert_that(provider.calls).is_length(3)
    assert_that([fix.selected_file for fix in fixes]).is_equal_to(names)


def test_annotations_target_diff_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GitHub needs the repository file where the changed lines live."""
    monkeypatch.chdir(tmp_path)
    fix = AIFixSuggestion(file="pkg/a.py", selected_file="al/a.py", line=3)
    assert_that(render_fixes_annotations([fix])).contains("file=pkg/a.py,line=3")


async def test_refined_fix_rechecks_workspace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ai_config: AIConfig,
) -> None:
    """A clean process-directory namesake cannot confirm a broken refinement."""
    monkeypatch.chdir(tmp_path)
    Path("a.py").write_text("x = 1\n")
    root = tmp_path / "workspace"
    root.mkdir()
    target = root / "a.py"
    target.write_text("x = 2\n")
    issue = MockIssue(file="a.py", line=1, code="F401")
    broken = ToolResult(
        name="ruff",
        success=False,
        issues=[issue],
        issues_count=1,
        cwd=str(root),
    )
    clean = ToolResult(
        name="ruff",
        success=True,
        inspected_paths=frozenset({str(tmp_path / "a.py")}),
    )
    fix = AIFixSuggestion(
        file="a.py",
        line=1,
        code="F401",
        tool_name="ruff",
        original_code="x = 1",
        suggested_code="x = 2",
    )
    tool = MagicMock()
    tool.copy_for_execution.return_value = tool
    tool.check.side_effect = lambda files, options: (
        broken if str(target) in files else clean
    )
    with patch("lintro.tools.tool_manager.get_tool", return_value=tool):
        result = await _verify_and_refine(
            applied_suggestions=[fix],
            by_tool={"ruff": (broken, [issue])},
            provider=MockAIProvider(responses=[_response(3)]),
            ai_config=ai_config,
            logger=MagicMock(),
            is_json=True,
            workspace_root=root,
            telemetry=MagicMock(),
            budget=MagicMock(),
        )
    if result is None:
        pytest.fail("No recheck")
    assert_that(target.read_text()).is_equal_to("x = 3\n")
    assert_that((result.verified, result.unverified)).is_equal_to((0, 1))
    assert_that(tool.check.call_args.args[0]).is_equal_to([str(target)])
