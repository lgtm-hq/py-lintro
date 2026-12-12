"""Exercise YAML run options through the CLI and execution configuration."""

import json
from pathlib import Path
from typing import cast

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli import cli
from lintro.config import load_config
from lintro.enums.action import Action
from lintro.tools import tool_manager
from lintro.tools.semgrep.definition import SemgrepPlugin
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


def _semgrep(cli_jobs: int | None = None) -> SemgrepPlugin:
    """Configure a private Semgrep copy exactly as execution does.

    Args:
        cli_jobs: Optional command-line override.

    Returns:
        Configured plugin.
    """
    return cast(
        SemgrepPlugin,
        configure_tool_for_execution(
            tool=tool_manager.get_tool("semgrep"),
            tool_name="semgrep",
            config_manager=UnifiedConfigManager(),
            tool_option_dict={"semgrep": {"jobs": cli_jobs}} if cli_jobs else {},
            exclude=None,
            include_venv=False,
            incremental=False,
            action=Action.CHECK,
            selected_tools={"semgrep"},
            lintro_config=load_config(),
        ),
    )


def test_semgrep_yaml_command(project: Path) -> None:
    """Verify every declared flag and the outer timeout.

    Args:
        project: Isolated config path.
    """
    project.write_text("""tools:
  semgrep:
    timeout: 123
    jobs: 2
    rule_timeout: 7
    rule_timeout_threshold: 4
    max_target_bytes: 2MB
    metrics: on
    verbose: true
""")
    tool = _semgrep()
    argv = tool._build_check_command(["example.py"])
    assert_that(argv[argv.index("--timeout") :]).is_equal_to(
        [
            "--timeout",
            "7",
            "--timeout-threshold",
            "4",
            "--max-target-bytes=2MB",
            "--metrics",
            "on",
            "--jobs",
            "2",
            "--verbose",
            "example.py",
        ],
    )
    assert_that(tool._get_effective_timeout()).is_equal_to(123)


def test_semgrep_precedence(project: Path) -> None:
    """Check all three sources and fallback for a rejected key.

    Args:
        project: Isolated config path.
    """
    project.with_name("pyproject.toml").write_text("[tool.lintro.semgrep]\njobs = 5\n")
    project.write_text("tools: {semgrep: {jobs: 2, quiet: true}}")
    assert_that(_semgrep()._build_check_command(["."])[-4:]).is_equal_to(
        ["--jobs", "2", "--quiet", "."],
    )
    assert_that(_semgrep(cli_jobs=3).options["jobs"]).is_equal_to(3)
    note = tool_option_diagnostics("semgrep", {"jobs": 2})
    assert_that(note[0]["message"]).contains(
        ".lintro-config.yaml",
        "[tool.lintro.semgrep]",
    )
    project.write_text("tools: {semgrep: {jobs: -1, quiet: true}}")
    argv = _semgrep()._build_check_command(["."])
    assert_that(argv).contains("--quiet").does_not_contain("--jobs")


def test_legacy_config_preserves_command(project: Path) -> None:
    """An existing structural block leaves the command untouched.

    Args:
        project: Isolated config path.
    """
    before = _semgrep()._build_check_command(["."])
    project.write_text(
        "tools: {semgrep: {enabled: true, rule_packs: [], auto_install: false}}",
    )
    assert_that(_semgrep()._build_check_command(["."])).is_equal_to(before)
    assert_that(load_config().get_tool_config("semgrep")._plugin_options).is_empty()


@pytest.mark.parametrize("command", ["chk", "fmt"])
def test_run_diagnostics(project: Path, cli_runner: CliRunner, command: str) -> None:
    """Show one warning and matching structured findings without failing.

    Args:
        project: Isolated config path.
        cli_runner: Click test runner.
        command: Lintro verb.
    """
    project.write_text("""tools:
  ruff:
    select: [E]
    typo: true
  semgrep:
    jobs: 0
    timeout: 30
""")
    project.with_name("clean.py").write_text("x = 1\n")
    args = [command, "clean.py", "--tools", "ruff"]
    human = cli_runner.invoke(cli, args, catch_exceptions=False)
    assert_that(human.exit_code).described_as(human.output).is_zero()
    warnings = [
        line for line in human.output.splitlines() if "Configuration warning:" in line
    ]
    assert_that(warnings).is_length(1)
    assert_that(warnings[0]).contains(
        "tools.ruff.select",
        "native config",
        "tools.ruff.typo: unknown option",
        "tools.semgrep.jobs",
        "using the default",
    )
    machine = cli_runner.invoke(
        cli,
        [*args, "--output-format", "json"],
        catch_exceptions=False,
    )
    assert_that(machine.exit_code).is_zero()
    diagnostics = json.loads(machine.stdout)["diagnostics"]
    validation = cli_runner.invoke(
        cli,
        ["config", "validate", "--json"],
        catch_exceptions=False,
    )
    assert_that(validation.exit_code).is_zero()
    assert_that(diagnostics).is_length(3).is_equal_to(
        [
            {k: v for k, v in item.items() if k != "suggestion"}
            for item in json.loads(validation.stdout)["warnings"]
        ],
    )


def test_common_timeout_and_legacy_options(project: Path) -> None:
    """Check execution inputs for every plugin before and after the new overlay.

    Args:
        project: Isolated config path.
    """
    names = tool_manager.get_tool_names()
    project.write_text(
        "tools:\n" + "".join(f"  {n}: {{enabled: true}}\n" for n in names),
    )
    config = load_config()
    manager = UnifiedConfigManager()
    for name in names:
        tool = tool_manager.get_tool(name).copy_for_execution()
        tool.reset_options()
        legacy = tool.copy_for_execution()
        manager.apply_config_to_tool(legacy)
        manager.apply_config_to_tool(
            tool,
            yaml_options=config.get_tool_config(name)._plugin_options,
        )
        assert_that(tool.options).described_as(name).is_equal_to(legacy.options)
        assert_that(tool.definition.run_options).contains("timeout")
        manager.apply_config_to_tool(tool, yaml_options={"timeout": 89})
        assert_that(tool._get_effective_timeout()).described_as(name).is_equal_to(89)


def test_toml_only_is_not_a_yaml_override(project: Path) -> None:
    """Keep legacy TOML options in their original configuration path.

    Args:
        project: Isolated config path.
    """
    project.with_name("pyproject.toml").write_text(
        "[tool.lintro.semgrep]\njobs = 4\nseverity = 'ERROR'\n",
    )
    assert_that(load_config().get_tool_config("semgrep")._plugin_options).is_empty()
    assert_that(_semgrep()._build_check_command(["."])[-5:]).is_equal_to(
        ["--severity", "ERROR", "--jobs", "4", "."],
    )
