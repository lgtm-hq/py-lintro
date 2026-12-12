"""Lintro's own Semgrep gate runs with two jobs, set where lintro reads it.

Tool options come from ``[tool.lintro.<tool>]`` in ``pyproject.toml`` (or
``--tool-options``). A ``tools.semgrep`` block in ``.lintro-config.yaml`` keeps
only its structural keys, so an option written there is dropped without effect
(#3613).
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import yaml
from assertpy import assert_that

_REPO_ROOT = Path(__file__).resolve().parents[2]


def test_semgrep_jobs_is_set_in_pyproject() -> None:
    """The two-jobs setting lives in the table lintro loads tool options from."""
    pyproject = tomllib.loads(
        (_REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"),
    )

    assert_that(pyproject["tool"]["lintro"]["semgrep"]).contains_entry({"jobs": 2})


def test_lintro_config_yaml_carries_no_semgrep_options() -> None:
    """No Semgrep option sits in the YAML block that would silently drop it."""
    config = yaml.safe_load(
        (_REPO_ROOT / ".lintro-config.yaml").read_text(encoding="utf-8"),
    )

    semgrep_block = (config.get("tools") or {}).get("semgrep") or {}

    assert_that(semgrep_block).does_not_contain_key("jobs", "incomplete")
