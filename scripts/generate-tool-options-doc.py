#!/usr/bin/env python3
"""Generate docs/tool-options.md from each plugin's option classification."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from lintro.plugins.discovery import discover_builtin_tools
from lintro.plugins.option_docs import render_tool_options
from lintro.plugins.registry import ToolRegistry

_REPO_ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_OUTPUT = _REPO_ROOT / "docs" / "tool-options.md"


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments.

    Returns:
        Parsed arguments.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Write the per-tool option tables generated from each plugin's "
            "option_kinds declaration. Run `uv run lintro fmt` afterwards so "
            "Prettier aligns the tables."
        ),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=_DEFAULT_OUTPUT,
        help="Output path for the generated page.",
    )
    return parser.parse_args()


def main() -> int:
    """Generate the page.

    Returns:
        Process exit code.
    """
    args = parse_args()
    discover_builtin_tools()
    definitions = (
        ToolRegistry.get(name).definition for name in ToolRegistry.get_names()
    )
    args.output.write_text(render_tool_options(definitions), encoding="utf-8")
    print(f"Generated {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
