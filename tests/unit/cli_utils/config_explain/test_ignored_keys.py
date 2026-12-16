"""``lintro config explain`` lists every key the run ignores, and why (#3677).

The reasons come from the option classification of #3676, the same text a
normal run prints as a warning.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from tests.unit.cli_utils.config_explain._helpers import explain, sources

PY_FILE = {"src/app.py": "VALUE = 1\n"}


@pytest.mark.parametrize(
    ("tool", "block", "code", "reason"),
    [
        pytest.param(
            "ruff",
            "select: [E]",
            "ignored_option",
            "a rule, not applied from .lintro-config.yaml. Set it in ruff's "
            "native config",
            id="rule",
        ),
        pytest.param(
            "bandit",
            "quiet: true",
            "ignored_option",
            "not applied from .lintro-config.yaml: lintro passes -q unless "
            "verbose is set",
            id="cli-only",
        ),
        pytest.param(
            "ruff",
            "no_such_option: 90",
            "unknown_option",
            "unknown option",
            id="unknown",
        ),
        pytest.param(
            "semgrep",
            "config_source: .semgrep.yml",
            "deprecated_option",
            "retired and ignored",
            id="retired",
        ),
        pytest.param(
            "semgrep",
            "jobs: many",
            "invalid_type",
            "invalid value",
            id="invalid-value",
        ),
    ],
)
@pytest.mark.usefixtures("no_version_gate")
def test_ignored_key_is_listed_with_its_reason(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    tool: str,
    block: str,
    code: str,
    reason: str,
) -> None:
    """Each key the run does not apply appears with the run's own reason.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        tool: Tool whose block holds the key.
        block: The key and value under ``tools.<tool>``.
        code: Expected diagnostic code.
        reason: Text the reason starts with or contains.
    """
    key = block.split(":", 1)[0]
    project({**PY_FILE, ".lintro-config.yaml": f"tools:\n  {tool}:\n    {block}\n"})

    document = explain(cli_runner, tool)

    entries = [
        item
        for item in document["ignored"]
        if item["location"] == f"tools.{tool}.{key}"
    ]
    assert_that(entries).is_length(1)
    assert_that(entries[0]["code"]).is_equal_to(code)
    assert_that(entries[0]["message"]).contains(reason)


@pytest.mark.usefixtures("no_version_gate")
def test_ignored_rule_does_not_change_the_effective_value(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
) -> None:
    """A rule set under ``tools.ruff`` stays at the plugin default.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
    """
    project({**PY_FILE, ".lintro-config.yaml": "tools:\n  ruff:\n    select: [E]\n"})

    document = explain(cli_runner, "ruff")

    select = next(o for o in document["options"] if o["name"] == "select")
    assert_that(select["value"]).is_none()
    assert_that(select["kind"]).is_equal_to("rule")
    assert_that(sources(document)["select"]).is_equal_to(("plugin-default", None))
    assert_that(document["command"]["commands"][0]["argv"]).does_not_contain(
        "--select",
    )


@pytest.mark.usefixtures("no_version_gate")
def test_applied_override_is_not_listed_as_ignored(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
) -> None:
    """A YAML value that overrides ``[tool.lintro.<name>]`` is applied, not ignored.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
    """
    project(
        {
            **PY_FILE,
            "pyproject.toml": "[tool.lintro.ruff]\ntimeout = 20\n",
            ".lintro-config.yaml": "tools:\n  ruff:\n    timeout: 45\n",
        },
    )

    document = explain(cli_runner, "ruff")

    assert_that(document["ignored"]).is_empty()
    assert_that(sources(document)["timeout"]).is_equal_to(
        ("lintro-config", "tools.ruff.timeout"),
    )
