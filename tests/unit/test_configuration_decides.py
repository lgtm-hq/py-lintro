"""Settings live in the configuration files, not in scripts (#4015)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from assertpy import assert_that

_REPO_ROOT = Path(__file__).resolve().parents[2]
#: A time limit for one tool. The limit of a whole pytest run is not allowed in
#: the configuration of Lintro, so a script has to bring it.
_LIMIT = re.compile(r"\b(?!pytest:)[a-z_-]+:\s*timeout\s*=\s*\d+")


def test_no_script_or_workflow_brings_a_time_limit_for_a_tool() -> None:
    """CI and local runs use the limits of the configuration."""
    files = [
        *(_REPO_ROOT / ".github").rglob("*.y*ml"),
        *(_REPO_ROOT / "scripts").rglob("*.sh"),
        _REPO_ROOT / "justfile",
        _REPO_ROOT / "docker-compose.yml",
    ]
    found = [
        f"{path.relative_to(_REPO_ROOT)}: {match}"
        for path in files
        for match in _LIMIT.findall(path.read_text(encoding="utf-8"))
    ]

    assert_that(found).described_as("move these to .lintro-config.yaml").is_empty()


@pytest.mark.parametrize(
    "tool",
    ["bandit", "black", "gitleaks", "mypy", "pydoclint", "semgrep", "typos"],
)
def test_the_configuration_has_a_time_limit_for_slow_tools(tool: str) -> None:
    """Lintro's defaults are too short for a repository of this size.

    Args:
        tool: Name of a tool that ran out of time before.
    """
    text = (_REPO_ROOT / ".lintro-config.yaml").read_text(encoding="utf-8")

    assert_that(yaml.safe_load(text)["tools"][tool]).contains_key("timeout")
