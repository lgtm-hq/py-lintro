"""The command ``lintro config explain`` shows is the one that finds the issues.

One test per tool family (#3677): a Python linter (ruff), a security scanner
(semgrep) and a formatter (prettier). Each explains the tool for a fixture
project, runs the explained argv itself, and checks it reports the same
number of issues as lintro's own check of the same files.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404 - runs the explained, fixed tool argv
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli import cli
from lintro.config import load_config
from lintro.config.config_loader import clear_config_cache
from lintro.enums.action import Action
from lintro.parsers.prettier.prettier_parser import parse_prettier_output
from lintro.tools import tool_manager
from lintro.utils.config import clear_pyproject_cache
from lintro.utils.execution.tool_configuration import configure_tool_for_execution
from lintro.utils.unified_config import UnifiedConfigManager
from tests.integration._tools import require_tool

SEMGREP_RULES = """\
rules:
  - id: no-eval
    pattern: eval(...)
    message: eval is not allowed
    languages: [python]
    severity: ERROR
"""


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Provide an isolated project as the working directory.

    Args:
        tmp_path: Temporary directory.
        monkeypatch: Isolates the working directory and environment.

    Yields:
        Path: The project root.
    """
    root = (tmp_path / "project").resolve()
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.delenv("SEMGREP_RULES", raising=False)
    clear_config_cache()
    clear_pyproject_cache()
    yield root
    clear_config_cache()
    clear_pyproject_cache()


def _write(root: Path, files: dict[str, str]) -> None:
    """Write project files.

    Args:
        root: Project root.
        files: Relative path to text.
    """
    for name, text in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def _explained_commands(tool: str, target: str) -> list[dict[str, Any]]:
    """Return the commands ``lintro config explain`` shows.

    Args:
        tool: Tool to explain.
        target: Scan target.

    Returns:
        The ``command.commands`` entries of the JSON report.
    """
    result = CliRunner().invoke(
        cli,
        ["config", "explain", tool, "--path", target, "--output", "json"],
    )
    document = json.loads(result.stdout)
    assert_that(document["command"]["status"]).is_equal_to("resolved")
    commands: list[dict[str, Any]] = document["command"]["commands"]
    return commands


def _run(command: dict[str, Any]) -> subprocess.CompletedProcess[str]:
    """Run one explained command as it is shown.

    Args:
        command: An explained command.

    Returns:
        The finished process.
    """
    return subprocess.run(  # nosec B603 - argv from lintro's own plan, shell=False
        command["argv"],
        cwd=command["cwd"],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )


def _lintro_issue_count(tool: str, target: str) -> int:
    """Check the target the way a run does and count the issues.

    Args:
        tool: Tool to run.
        target: Scan target.

    Returns:
        The issues lintro's check reports.
    """
    configured = configure_tool_for_execution(
        tool=tool_manager.get_tool(tool),
        tool_name=tool,
        config_manager=UnifiedConfigManager(),
        tool_option_dict={},
        exclude=None,
        include_venv=False,
        incremental=False,
        action=Action.CHECK,
        selected_tools={tool},
        lintro_config=load_config(),
    )
    return configured.check([target], {}).issues_count


@require_tool("ruff")
def test_explained_ruff_command_finds_the_run_issues(project: Path) -> None:
    """Ruff run by hand with the explained argv reports lintro's findings.

    Args:
        project: Project root.
    """
    _write(
        project,
        {
            ".lintro-config.yaml": "tools:\n  ruff:\n    format_check: false\n",
            "pkg/mod.py": "import os\n",
        },
    )

    commands = _explained_commands("ruff", "pkg")
    findings = json.loads(_run(commands[0]).stdout)

    assert_that(commands).is_length(1)
    assert_that([item["code"] for item in findings]).contains("F401")
    assert_that(len(findings)).is_equal_to(_lintro_issue_count("ruff", "pkg"))


@require_tool("semgrep")
def test_explained_semgrep_command_finds_the_run_issues(project: Path) -> None:
    """Semgrep run by hand with the explained argv reports lintro's findings.

    Args:
        project: Project root.
    """
    _write(
        project,
        {
            "app/.semgrep.yml": SEMGREP_RULES,
            "app/bad.py": 'eval("1")\n',
            "app/good.py": "VALUE = 1\n",
        },
    )

    commands = _explained_commands("semgrep", "app")
    report = json.loads(_run(commands[0]).stdout)

    assert_that(commands[0]["argv"]).contains("--config")
    assert_that([r["check_id"] for r in report["results"]]).is_length(1)
    assert_that(len(report["results"])).is_equal_to(
        _lintro_issue_count("semgrep", "app"),
    )


@require_tool("prettier")
def test_explained_prettier_command_finds_the_run_issues(project: Path) -> None:
    """Prettier run by hand with the explained argv reports lintro's findings.

    Args:
        project: Project root.
    """
    _write(
        project,
        {
            ".prettierrc": "{}\n",
            "docs/messy.md": "#   Title\n\n*  item\n",
            "docs/clean.md": "# Clean\n",
        },
    )

    commands = _explained_commands("prettier", "docs")
    process = _run(commands[0])
    issues = parse_prettier_output(output=process.stdout + process.stderr)

    assert_that(process.returncode).is_equal_to(1)
    assert_that(issues).is_length(1)
    assert_that(len(issues)).is_equal_to(_lintro_issue_count("prettier", "docs"))
