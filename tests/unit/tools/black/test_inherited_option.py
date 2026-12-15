"""Config loading marks a length that only the root ``[tool.black]`` supplied (#3079).

Black's own configuration would give the same number, so it is not a request
made to lintro, and a nested project's length must be able to replace it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

from lintro.tools.black.definition import BlackPlugin
from lintro.utils.config_priority import INHERITED_LINE_LENGTH_OPTION
from lintro.utils.unified_config_manager import UnifiedConfigManager


def _apply(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pyproject: str,
    cli: dict[str, Any] | None = None,
) -> BlackPlugin:
    """Load a project's configuration onto a fresh Black plugin.

    Args:
        tmp_path: Project directory.
        monkeypatch: Moves the working directory into the project.
        pyproject: Contents of the project's ``pyproject.toml``.
        cli: Command-line option overrides, if any.

    Returns:
        The configured plugin.
    """
    (tmp_path / "pyproject.toml").write_text(pyproject)
    monkeypatch.chdir(tmp_path)
    plugin = BlackPlugin()
    UnifiedConfigManager().apply_config_to_tool(plugin, cli_overrides=cli)
    return plugin


def test_root_black_length_is_marked_inherited(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the native ``[tool.black]`` supplies the value: it is inherited.

    Args:
        tmp_path: Project directory.
        monkeypatch: Working-directory isolation.
    """
    plugin = _apply(tmp_path, monkeypatch, "[tool.black]\nline-length = 88\n")

    assert_that(plugin.options["line_length"]).is_equal_to(88)
    assert_that(plugin.options.get(INHERITED_LINE_LENGTH_OPTION)).is_true()


@pytest.mark.parametrize(
    ("pyproject", "cli", "expected"),
    [
        pytest.param(
            "[tool.black]\nline-length = 88\n[tool.lintro.black]\nline_length = 90\n",
            None,
            90,
            id="lintro-tool-table",
        ),
        pytest.param(
            "[tool.black]\nline-length = 88\n[tool.lintro]\nline_length = 91\n",
            None,
            91,
            id="lintro-global",
        ),
        pytest.param(
            "[tool.black]\nline-length = 88\n[tool.ruff]\nline-length = 100\n",
            None,
            100,
            id="ruff-source-of-truth",
        ),
        pytest.param(
            "[tool.black]\nline-length = 88\n",
            {"line_length": 88},
            88,
            id="command-line",
        ),
    ],
)
def test_requested_lengths_are_not_inherited(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pyproject: str,
    cli: dict[str, Any] | None,
    expected: int,
) -> None:
    """A value someone asked lintro for is explicit, even when it equals the root's.

    Args:
        tmp_path: Project directory.
        monkeypatch: Working-directory isolation.
        pyproject: Contents of the project's ``pyproject.toml``.
        cli: Command-line option overrides, if any.
        expected: The ``line_length`` option the plugin ends up with.
    """
    plugin = _apply(tmp_path, monkeypatch, pyproject, cli)

    assert_that(plugin.options["line_length"]).is_equal_to(expected)
    assert_that(plugin.options).does_not_contain_key(INHERITED_LINE_LENGTH_OPTION)
