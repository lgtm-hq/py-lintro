"""YAML merge precedence through the public config entry points."""

from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.config.config_loader import load_config
from lintro.config.config_validator import validate_config_file


@pytest.mark.parametrize("first", [True, False])
def test_tool_merge_precedence(tmp_path: Path, first: bool) -> None:
    """The first tool wins unless a local setting overrides it.

    Args:
        tmp_path: Temporary config directory.
        first: Enabled state of the first tool.
    """
    path = tmp_path / ".lintro-config.yaml"
    path.write_text(
        f"""tools:
  black: &a {{enabled: {first}}}
  mypy: &b {{enabled: {not first}}}
  ruff: {{<<: [*a, *b]}}
  bandit: {{enabled: {not first}, <<: [*a, *b]}}
""",
        encoding="utf-8",
    )
    config = load_config(config_path=path)
    assert_that(config.tools["ruff"].enabled).is_equal_to(first)
    assert_that(config.tools["bandit"].enabled).is_equal_to(not first)


def test_validator_checks_winning_merge_value(tmp_path: Path) -> None:
    """Warn about the unknown tool in the first mapping.

    Args:
        tmp_path: Temporary config directory.
    """
    path = tmp_path / ".lintro-config.yaml"
    path.write_text(
        "execution:\n  <<: [{enabled_tools: [unknown_tool]}, {enabled_tools: [ruff]}]\n",
        encoding="utf-8",
    )
    result = validate_config_file(path)
    assert_that([w.message for w in result.warnings]).contains(
        "unknown tool 'unknown_tool'",
    )
