"""Native inspection evidence for AI rechecks of multiple files."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.ai.models import AIFixSuggestion
from lintro.ai.validation import validate_applied_fixes, verify_fixes
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.base_issue import BaseIssue
from lintro.tools import tool_manager
from tests.integration._tools import require_tool


@require_tool("black")
@pytest.mark.parametrize(
    "setting",
    ["project", "exclude", "extend-exclude", "include", "force-exclude"],
)
def test_black_multiline_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    setting: str,
) -> None:
    """Only native verdicts count and reach the published report."""
    monkeypatch.chdir(tmp_path)
    if setting == "project":
        config = (Path(__file__).resolve().parents[3] / "pyproject.toml").read_text()
    else:
        pattern = r"\.py$" if setting == "include" else "hidden | build"
        regex = f"(?x)\n( {pattern} )\n"
        if setting == "exclude":
            regex += 'Found input source: "a.py"\nwould reformat a.py\n'
        config = f"[tool.black]\n{setting} = {json.dumps(regex)}\n"
    Path("pyproject.toml").write_text(config)
    Path("a.py").write_text("x = 1\n")
    Path("b.py").write_text("x=1\n")
    issues = [BaseIssue(file=name, line=1) for name in ("a.py", "b.py")]
    original = ToolResult(name="black", success=False, issues=issues, issues_count=2)
    grouped = {"black": (original, issues)}
    validation = verify_fixes(
        applied_suggestions=[
            AIFixSuggestion(file=i.file, line=1, tool_name="black") for i in issues
        ],
        by_tool=grouped,
        workspace_root=tmp_path,
    )
    if validation is None:
        pytest.fail("No Black check")
    assert_that((validation.verified, validation.unverified)).is_equal_to((1, 1))
    assert_that(grouped["black"][0].output).starts_with("would reformat b.py")


@require_tool("ruff")
def test_ruff_formatter_exclusion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A format-only exclusion still permits verification of lint fixes."""
    monkeypatch.chdir(tmp_path)
    Path("pyproject.toml").write_text(
        '[tool.ruff]\nforce-exclude = true\n[tool.ruff.format]\nexclude = ["a.py"]\n',
    )
    files = [str(tmp_path / name) for name in ("a.py", "b.py")]
    for file in files:
        Path(file).write_text("x = 1\n")
    baseline = (
        tool_manager.get_tool("ruff")
        .copy_for_execution()
        .check(
            files,
            {"_baseline_coverage": True},
        )
    )
    assert_that(baseline.inspected_paths).is_equal_to(frozenset({files[1]}))
    result = validate_applied_fixes(
        [
            AIFixSuggestion(file=file, line=1, tool_name="ruff", code=code)
            for file in files
            for code in ("F401", "FORMAT")
        ],
        workspace_root=tmp_path,
    )
    if result is None:
        pytest.fail("No Ruff check")
    assert_that((result.verified, result.unverified)).is_equal_to((3, 1))
    assert_that(result.details[0]).starts_with("[FORMAT] a.py:")
