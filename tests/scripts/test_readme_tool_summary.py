"""The README supported-tools summary is generated from the registry (#2182)."""

from __future__ import annotations

from pathlib import Path
from types import ModuleType

import pytest
from assertpy import assert_that

from lintro.enums.execution_class import ExecutionClass
from lintro.enums.tool_type import ToolType
from lintro.plugins.protocol import ToolDefinition
from tests.module_helpers import load_fresh_module

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO_ROOT / "scripts" / "generate-readme-tool-summary.py"
_README = _REPO_ROOT / "README.md"


@pytest.fixture
def generator(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Load the generator script as a module.

    Args:
        monkeypatch: Restores ``sys.modules`` after the test.

    Returns:
        The generator module.
    """
    return load_fresh_module(
        monkeypatch,
        path=_SCRIPT,
        name="generate_readme_tool_summary",
    )


def test_readme_tool_summary_matches_the_registry(generator: ModuleType) -> None:
    """Fail when README.md is not regenerated after a tool is added or changed."""
    readme = _README.read_text(encoding="utf-8")
    block = generator.render_summary(generator.registered_definitions())

    assert_that(generator.splice(readme, block)).is_equal_to(readme)


def test_summary_counts_each_tool_once(generator: ModuleType) -> None:
    """A tool with several ToolType flags lands in one category only."""
    definitions = [
        ToolDefinition(name="alpha", description="a", can_fix=True),
        ToolDefinition(
            name="beta",
            description="b",
            tool_type=ToolType.LINTER | ToolType.SECURITY,
        ),
        ToolDefinition(
            name="gamma",
            description="c",
            tool_type=ToolType.LINTER | ToolType.FORMATTER,
            can_fix=True,
        ),
        ToolDefinition(
            name="delta",
            description="d",
            execution_class=ExecutionClass.ADVISORY,
        ),
    ]

    block = generator.render_summary(definitions)
    rows = [
        [cell.strip() for cell in line.strip("|").split("|")]
        for line in block.splitlines()
        if line.startswith("| ") and not line.startswith("| -")
    ]

    assert_that(block).contains("Lintro wraps **4 tools**; 2 of them can fix")
    assert_that(rows).is_equal_to(
        [
            ["Category", "Count", "Tools"],
            ["Linters", "1", "`alpha`"],
            ["Lint + format", "1", "`gamma`"],
            ["Security", "1", "`beta`"],
            ["AI (advisory, opt-in)", "1", "`delta`"],
        ],
    )


def test_splice_rejects_a_readme_without_markers(generator: ModuleType) -> None:
    """A README that lost its markers is an error, not a silent no-op."""
    with pytest.raises(ValueError, match="exactly one tool-summary block"):
        generator.splice("# Title\n", "block\n")
