"""Pytest configuration for astro-check tests."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from unittest.mock import patch

import pytest

from lintro.tools.astro_check.definition import AstroCheckPlugin


@pytest.fixture
def astro_check_plugin() -> Generator[AstroCheckPlugin, None, None]:
    """Provide an AstroCheckPlugin instance for testing.

    Yields:
        AstroCheckPlugin: An AstroCheckPlugin instance with version check mocked.
    """
    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        yield AstroCheckPlugin()


@pytest.fixture
def astro_project(tmp_path: Path) -> Path:
    """Create a minimal Astro project with dependencies installed.

    A non-empty ``node_modules`` ensures the plugin does not short-circuit on
    dependency installation, so the subprocess invocation is exercised.

    Args:
        tmp_path: Temporary directory provided by pytest.

    Returns:
        Path to the project root.
    """
    (tmp_path / "astro.config.mjs").write_text("export default {};")
    (tmp_path / "package.json").write_text('{"name": "site"}')
    src = tmp_path / "src"
    src.mkdir()
    (src / "index.astro").write_text("---\n---\n<h1>hi</h1>\n")
    node_modules = tmp_path / "node_modules" / "astro"
    node_modules.mkdir(parents=True)
    (node_modules / "package.json").write_text('{"name": "astro"}')
    return tmp_path
