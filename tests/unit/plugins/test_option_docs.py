"""The per-tool option tables in the docs come from the declarations (#3676)."""

from pathlib import Path

from assertpy import assert_that

from lintro.plugins.discovery import discover_builtin_tools
from lintro.plugins.option_docs import render_tool_options
from lintro.plugins.protocol import RULE, RUN, ToolDefinition, no_native_home
from lintro.plugins.registry import ToolRegistry

_PAGE = Path(__file__).resolve().parents[3] / "docs" / "tool-options.md"


def _normalized(markdown: str) -> list[str]:
    """Reduce Markdown to what Prettier cannot change.

    Prettier pads table cells and reflows prose, so tables compare cell by
    cell and prose compares word by word.

    Args:
        markdown: Page text.

    Returns:
        Table rows and prose words, in order.
    """
    tokens: list[str] = []
    for raw in markdown.splitlines():
        line = raw.strip()
        if not line.startswith("|"):
            tokens.extend(line.split())
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if all(cell and set(cell) <= {"-", ":"} for cell in cells):
            cells = ["---"] * len(cells)
        tokens.append(" | ".join(cells).strip())
    return tokens


def test_tool_options_page_matches_the_declarations() -> None:
    """Fail when docs/tool-options.md is not regenerated after a change."""
    discover_builtin_tools()
    definitions = [
        ToolRegistry.get(name).definition for name in ToolRegistry.get_names()
    ]
    expected = _normalized(render_tool_options(definitions))
    assert_that(_normalized(_PAGE.read_text(encoding="utf-8"))).is_equal_to(expected)


def test_each_kind_names_where_the_option_belongs() -> None:
    """Point run options at YAML, rules at native files, CLI-only at the flag."""
    definition = ToolDefinition(
        name="probe",
        description="Probe",
        native_configs=[".probe.toml"],
        option_kinds={
            "jobs": RUN,
            "rules": RULE,
            "skip": no_native_home("the probe reads no config file"),
            "deadline": RUN.because("means two things", cli_only=True),
        },
    )
    rows = [
        token
        for token in _normalized(render_tool_options([definition]))
        if token.startswith("`") and " | " in token
    ]
    assert_that(rows).is_equal_to(
        [
            "`deadline` | run | `--tool-options probe:deadline=…` | means two things",
            "`jobs` | run | `tools.probe.jobs` |",
            "`rules` | rule | `.probe.toml` |",
            "`skip` | rule-without-native-home | `tools.probe.skip` | "
            "the probe reads no config file",
        ],
    )
