"""Lintro's own Semgrep gate runs with two jobs and fails incomplete scans.

The setting lives under ``tools.semgrep`` in ``.lintro-config.yaml``. Fewer
jobs keep Semgrep's load-dependent fixpoint timeouts rare (#3613).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.config import load_config
from lintro.enums.action import Action
from lintro.tools import tool_manager
from lintro.utils.config import clear_pyproject_cache
from lintro.utils.execution.tool_configuration import configure_tool_for_execution
from lintro.utils.unified_config import UnifiedConfigManager

_REPO_ROOT = Path(__file__).resolve().parents[2]


def test_repository_semgrep_gate_options(monkeypatch: pytest.MonkeyPatch) -> None:
    """The repository's own configuration reaches the Semgrep plugin.

    Args:
        monkeypatch: Runs the resolution from the repository root.
    """
    monkeypatch.chdir(_REPO_ROOT)
    clear_pyproject_cache()

    tool = configure_tool_for_execution(
        tool=tool_manager.get_tool("semgrep"),
        tool_name="semgrep",
        config_manager=UnifiedConfigManager(),
        tool_option_dict={},
        exclude=None,
        include_venv=False,
        incremental=False,
        action=Action.CHECK,
        selected_tools={"semgrep"},
        lintro_config=load_config(),
    )

    assert_that(tool.options).contains_entry({"jobs": 2}, {"incomplete": "fail"})
