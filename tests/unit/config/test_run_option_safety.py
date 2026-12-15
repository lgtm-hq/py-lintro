"""Run options read from YAML are wired, validated and safe (#3676).

Each case was a key the first classification accepted under
``tools.<name>`` that then lost findings, crashed or was overwritten.
"""

import json
import shutil
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli import cli
from lintro.config import load_config
from lintro.enums.action import Action
from lintro.models.core.tool_snapshot import ToolSnapshot
from lintro.tools import tool_manager
from lintro.utils.config import clear_pyproject_cache
from lintro.utils.execution.tool_configuration import (
    configure_tool_for_execution,
    tool_option_diagnostics,
)
from lintro.utils.unified_config import UnifiedConfigManager


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create an isolated project.

    Args:
        tmp_path: Temporary project.
        monkeypatch: Directory isolation.

    Returns:
        Path to the YAML file.
    """
    monkeypatch.chdir(tmp_path)
    clear_pyproject_cache()
    return tmp_path / ".lintro-config.yaml"


def _configured(name: str, selected: set[str] | None = None) -> Any:
    """Configure a private plugin copy exactly as execution does.

    Args:
        name: Registered tool name.
        selected: Tools selected for the run; defaults to the tool alone.

    Returns:
        The configured plugin copy.
    """
    return configure_tool_for_execution(
        tool=tool_manager.get_tool(name),
        tool_name=name,
        config_manager=UnifiedConfigManager(),
        tool_option_dict={},
        exclude=None,
        include_venv=False,
        incremental=False,
        action=Action.CHECK,
        selected_tools=selected or {name},
        lintro_config=load_config(),
    )


def _finding(location: str) -> dict[str, str]:
    """Return the run diagnostic for one key.

    Args:
        location: Dotted key, such as ``tools.bandit.quiet``.

    Returns:
        The single diagnostic reported for that key.
    """
    findings = tool_option_diagnostics(load_config())
    return next(item for item in findings if item["location"] == location)


@pytest.mark.skipif(shutil.which("hadolint") is None, reason="needs hadolint")
def test_hadolint_yaml_format_cannot_hide_findings(
    project: Path,
    cli_runner: CliRunner,
) -> None:
    """Keep DL3007 and the failing exit when YAML asks for JSON output.

    Args:
        project: Isolated config path.
        cli_runner: CLI runner.
    """
    project.with_name("Dockerfile").write_text("FROM ubuntu:latest\n")
    project.write_text(
        "tools:\n  hadolint:\n    format: json\n    failure_threshold: error\n",
    )
    result = cli_runner.invoke(
        cli,
        ["chk", "--tools", "hadolint", "--output-format", "json", "Dockerfile"],
    )
    assert_that(result.exit_code).is_equal_to(1)
    assert_that(result.stdout).contains("DL3007")


def test_hadolint_yaml_format_is_refused_with_its_reason(project: Path) -> None:
    """Hand hadolint the tty format lintro parses, and say why.

    Args:
        project: Isolated config path.
    """
    project.write_text("tools:\n  hadolint:\n    format: json\n")
    argv = _configured("hadolint")._build_command()
    assert_that(argv[argv.index("--format") + 1]).is_equal_to("tty")
    assert_that(_finding("tools.hadolint.format")["message"]).contains(
        "parses only hadolint's tty output",
    )


def test_commitlint_message_source_stays_on_the_command_line(project: Path) -> None:
    """Refuse a stdin source that the run decides before reading YAML.

    Args:
        project: Isolated config path.
    """
    project.write_text("tools:\n  commitlint:\n    message_from: stdin\n")
    assert_that(_configured("commitlint").options["message_from"]).is_equal_to("last")
    assert_that(_finding("tools.commitlint.message_from")["message"]).contains(
        "--tool-options commitlint:message_from=stdin",
    )


def test_bandit_yaml_verbose_runs_and_reports(project: Path) -> None:
    """Pass one verbosity flag, so bandit runs and its finding is reported.

    Args:
        project: Isolated config path.
    """
    sample = project.with_name("sample.py")
    sample.write_text("def check(value):\n    assert value\n")
    project.write_text("tools:\n  bandit:\n    verbose: true\n")
    tool = _configured("bandit")
    argv = tool._build_check_command([str(sample)])
    assert_that(argv).contains("-v").does_not_contain("-q")
    result = tool.check([str(sample)], {})
    assert_that([issue.test_id for issue in result.issues]).contains("B101")


def test_bandit_quiet_false_is_reported_as_inert(project: Path) -> None:
    """Say that quiet cannot turn off the -q lintro needs.

    Args:
        project: Isolated config path.
    """
    project.write_text("tools:\n  bandit:\n    quiet: false\n")
    argv = _configured("bandit")._build_check_command(["a.py"])
    assert_that(argv.count("-q")).is_equal_to(1)
    assert_that(_finding("tools.bandit.quiet")["message"]).contains(
        "changes nothing",
    )


@pytest.mark.parametrize(
    ("key", "value"),
    [("severity", "2"), ("confidence", "off")],
)
def test_bandit_non_string_level_falls_back_with_a_warning(
    project: Path,
    cli_runner: CliRunner,
    key: str,
    value: str,
) -> None:
    """Report YAML ints and booleans as invalid instead of crashing.

    Args:
        project: Isolated config path.
        cli_runner: CLI runner.
        key: Bandit level option.
        value: YAML scalar that does not parse to a string.
    """
    project.write_text(f"tools:\n  bandit:\n    {key}: {value}\n")
    result = cli_runner.invoke(cli, ["config", "validate", "--json"])
    warnings = json.loads(result.stdout)["warnings"]
    by_key = {item["location"]: item for item in warnings}
    assert_that(by_key[f"tools.bandit.{key}"]).contains_entry(
        {"code": "invalid_type"},
    )
    assert_that(_configured("bandit").options[key]).is_none()


@pytest.mark.parametrize(
    ("evidence", "value"),
    [
        (ToolSnapshot(name="black", available=True, version_check_passed=True), True),
        (ToolSnapshot(name="black"), False),
    ],
    ids=["black-runnable-enable", "black-missing-disable"],
)
def test_ruff_yaml_format_policy_decides_ownership(
    project: Path,
    evidence: ToolSnapshot,
    value: bool,
) -> None:
    """Use tools.ruff.format and format_check when Black is selected too.

    Args:
        project: Isolated config path.
        evidence: Black's capability snapshot.
        value: Explicit YAML setting, the opposite of Black's default.
    """
    flag = str(value).lower()
    project.write_text(
        f"tools:\n  ruff:\n    format: {flag}\n    format_check: {flag}\n",
    )
    with patch(
        "lintro.utils.tool_snapshots.get_tool_snapshot",
        return_value=evidence,
    ):
        options = _configured("ruff", {"ruff", "black"}).options
    assert_that(options).contains_entry({"format": value}, {"format_check": value})


@pytest.mark.parametrize("name", ["oxlint", "oxfmt"])
def test_include_venv_guidance_points_at_the_global_flag(
    project: Path,
    name: str,
) -> None:
    """Point at --include-venv, the only setting that is not overwritten.

    Args:
        project: Isolated config path.
        name: Plugin with an include_venv option.
    """
    project.write_text(f"tools:\n  {name}:\n    include_venv: true\n")
    message = _finding(f"tools.{name}.include_venv")["message"]
    assert_that(message).contains("pass --include-venv")
    assert_that(message).does_not_contain("--tool-options")
