"""astro-check on a project without its packages fails without prompting (#3630).

Run against the real ``astro`` binary on PATH. The ``bunx``/``npx`` launchers
are not accepted here: they would fetch astro itself, and this test points the
package registries at a closed port so that nothing can be downloaded on the
user's behalf.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from assertpy import assert_that

from tests.integration._tools import require_tool

if TYPE_CHECKING:
    from lintro.plugins.base import BaseToolPlugin

pytestmark = require_tool("astro")

#: A local port nothing listens on, so any registry request fails at once.
_CLOSED_REGISTRY: str = "http://127.0.0.1:9/"

#: What an install into the project would leave behind.
_INSTALL_TRACES: frozenset[str] = frozenset(
    {"node_modules", "package.json", "package-lock.json", "bun.lock", "bun.lockb"},
)


@pytest.fixture
def bare_astro_project(tmp_path: Path) -> Path:
    """Create an Astro project with no package.json and no node_modules.

    Args:
        tmp_path: Temporary directory provided by pytest.

    Returns:
        Path to the project root.
    """
    (tmp_path / "astro.config.mjs").write_text("export default {};\n")
    pages = tmp_path / "src" / "pages"
    pages.mkdir(parents=True)
    (pages / "index.astro").write_text(
        "---\nconst x: number = 1;\n---\n<p>{x}</p>\n",
    )
    return tmp_path


def test_project_without_packages_is_an_execution_failure(
    get_plugin: Callable[[str], BaseToolPlugin],
    bare_astro_project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No pass, no prompt, and nothing installed into the project.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        bare_astro_project: Project lacking @astrojs/check and typescript.
        monkeypatch: Pytest fixture used to close the package registries.
    """
    monkeypatch.setenv("npm_config_registry", _CLOSED_REGISTRY)
    monkeypatch.setenv("BUN_CONFIG_REGISTRY", _CLOSED_REGISTRY)

    result = get_plugin("astro-check").check(
        [str(bare_astro_project)],
        {"timeout": 90},
    )

    installed = sorted(
        p.name for p in bare_astro_project.rglob("*") if p.name in _INSTALL_TRACES
    )
    assert_that(result.success).is_false()
    assert_that(result.timed_out).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.output or "").does_not_contain("Continue?")
    assert_that(result.output or "").contains("astro check did not run")
    assert_that(installed).is_empty()
