"""``lintro config explain`` shows the argv a real run executes (#3677).

Each test explains a tool, then runs ``lintro check`` for real with only the
tool's subprocess replaced, and compares the two. The run's argv is recorded
where the plugin spawns it, so it comes from the same builder the run uses.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from tests.unit.cli_utils.config_explain._helpers import (
    Spawned,
    explain,
    explained_argv,
    run_check,
)

FIXTURE_FILES = {
    ".lintro-config.yaml": (
        "execution:\n"
        "  enabled_tools: [ruff, semgrep, prettier]\n"
        "tools:\n"
        "  ruff:\n"
        "    timeout: 45\n"
        "  semgrep:\n"
        "    jobs: 2\n"
        "    rule_timeout: 7\n"
    ),
    "pyproject.toml": "[tool.ruff]\nline-length = 100\n",
    ".prettierrc": "{}\n",
    ".semgrep.yml": "rules: []\n",
    "src/app.py": "VALUE = 1\n",
    "src/util.py": "OTHER = 2\n",
    "docs/guide.md": "# Guide\n",
}


@pytest.mark.parametrize(
    ("tool", "target", "tool_options"),
    [
        pytest.param("ruff", "src", (), id="ruff"),
        pytest.param("semgrep", "src", (), id="semgrep"),
        pytest.param("prettier", "docs", (), id="prettier"),
        pytest.param(
            "semgrep",
            "src",
            ("--tool-options", "semgrep:jobs=4"),
            id="semgrep-cli-override",
        ),
    ],
)
@pytest.mark.usefixtures("no_version_gate")
def test_fixture_project_explained_argv_is_the_run_argv(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    spawned: Spawned,
    tool: str,
    target: str,
    tool_options: tuple[str, ...],
) -> None:
    """The commands explain shows are the commands the run spawns.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        spawned: Records spawned commands.
        tool: Tool to explain and run.
        target: Scan target inside the project.
        tool_options: ``--tool-options`` given to both commands.
    """
    project(FIXTURE_FILES)
    document = explain(cli_runner, tool, "--path", target, *tool_options)
    spawned.calls.clear()

    run_check(cli_runner, target, tool, *tool_options)

    assert_that(document["command"]["status"]).is_equal_to("resolved")
    assert_that(spawned.of(tool)).is_not_empty()
    assert_that(explained_argv(document)).is_equal_to(spawned.of(tool))


@pytest.mark.parametrize(
    ("tool", "target", "tools"),
    [
        # A default run here selects Black too, which decides Ruff's
        # formatting; the run names both so it applies the same decision.
        pytest.param("ruff", "lintro/enums", "ruff,black", id="ruff"),
        pytest.param("semgrep", "lintro/enums", "semgrep", id="semgrep"),
        pytest.param("prettier", "docs/adr", "prettier", id="prettier"),
    ],
)
@pytest.mark.usefixtures("no_version_gate")
def test_repository_explained_argv_is_the_run_argv(
    in_repo: Path,
    cli_runner: CliRunner,
    spawned: Spawned,
    tool: str,
    target: str,
    tools: str,
) -> None:
    """In this repository, explain shows the argv ``lintro check`` runs.

    Args:
        in_repo: Repository root, the working directory.
        cli_runner: Click runner.
        spawned: Records spawned commands.
        tool: Tool to explain.
        target: Scan target inside the repository.
        tools: ``--tools`` for the real run.
    """
    document = explain(cli_runner, tool, "--path", target)
    spawned.calls.clear()

    run_check(cli_runner, target, tools)

    assert_that(document["config"]["file"]).is_equal_to(
        str(in_repo / ".lintro-config.yaml"),
    )
    assert_that(spawned.of(tool)).is_not_empty()
    assert_that(explained_argv(document)).is_equal_to(spawned.of(tool))
