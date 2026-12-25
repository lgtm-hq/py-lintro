"""pytest settings under ``tools.pytest`` work, or are refused (#3676).

Each test goes through the real configuration path: ``.lintro-config.yaml``,
then the plugin as a run configures it, then the command line or the result.
"""

from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli import cli
from lintro.config import load_config
from lintro.enums.action import Action
from lintro.tools import tool_manager
from lintro.tools.pytest.collection import load_flaky_test_history
from lintro.tools.pytest.pytest_command_builder import build_check_command
from lintro.utils.config import clear_pyproject_cache
from lintro.utils.execution.tool_configuration import (
    configure_tool_for_execution,
    tool_option_diagnostics,
)
from lintro.utils.unified_config import UnifiedConfigManager

# Every marker lintro's is_ci_environment() checks.
CI_ENVIRONMENT_VARIABLES = (
    "CI",
    "GITHUB_ACTIONS",
    "GITLAB_CI",
    "JENKINS_URL",
    "CIRCLE_CI",
    "CIRCLECI",
    "TRAVIS",
    "AZURE_HTTP_USER_AGENT",
    "TEAMCITY_VERSION",
    "BUILDKITE",
    "DRONE",
)
_SUITE = "def test_ok():\n    pass\n\n\ndef test_bad():\n    assert 1 == 2\n"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a project with one passing and one failing test.

    Args:
        tmp_path: Temporary project.
        monkeypatch: Directory isolation.

    Returns:
        Path to the YAML file.
    """
    monkeypatch.chdir(tmp_path)
    clear_pyproject_cache()
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_sample.py").write_text(_SUITE)
    return tmp_path / ".lintro-config.yaml"


def _argv(include_venv: bool = False) -> list[str]:
    """Configure pytest as a run does and build its command line.

    Args:
        include_venv: The run-wide ``--include-venv`` setting.

    Returns:
        The pytest command line for one test file.
    """
    tool: Any = configure_tool_for_execution(
        tool=tool_manager.get_tool("pytest"),
        tool_name="pytest",
        config_manager=UnifiedConfigManager(),
        tool_option_dict={},
        exclude=None,
        include_venv=include_venv,
        incremental=False,
        action=Action.CHECK,
        selected_tools={"pytest"},
        lintro_config=load_config(),
    )
    return build_check_command(tool, ["tests/test_sample.py"])[0]


@pytest.mark.parametrize(
    "setting",
    [
        "collect_only: true",
        "list_plugins: true",
        "check_plugins: true",
        "list_fixtures: true",
        "fixture_info: tmp_path",
        "list_markers: true",
        "parametrize_help: true",
    ],
)
def test_yaml_inspection_mode_does_not_replace_the_test_run(
    project: Path,
    cli_runner: CliRunner,
    setting: str,
) -> None:
    """Run the suite, and fail on the failing test, despite a YAML mode.

    Args:
        project: Isolated config path.
        cli_runner: CLI runner.
        setting: One-shot inspection mode written under tools.pytest.
    """
    project.write_text(f"tools:\n  pytest:\n    {setting}\n")
    result = cli_runner.invoke(cli, ["test", "tests"])
    assert_that(result.exit_code).is_not_equal_to(0)
    assert_that(result.output).contains("test_bad", "a one-shot mode")


def test_cli_collect_only_still_lists_tests(
    project: Path,
    cli_runner: CliRunner,
) -> None:
    """Keep the explicit inspection flag working.

    Args:
        project: Isolated config path.
        cli_runner: CLI runner.
    """
    result = cli_runner.invoke(cli, ["test", "tests", "--collect-only"])
    assert_that(result.exit_code).is_equal_to(0)
    assert_that(result.output).contains("Collected 2 test(s)")


@pytest.mark.parametrize(
    "key",
    ["capture", "markers", "keywords", "exitfirst", "last_failed"],
)
def test_unwired_yaml_key_is_reported_not_accepted(project: Path, key: str) -> None:
    """Say that lintro never passes these to pytest.

    Args:
        project: Isolated config path.
        key: Option lintro accepts but does not forward.
    """
    project.write_text(f"tools:\n  pytest:\n    {key}: test_ok\n")
    finding = tool_option_diagnostics(load_config())[0]
    assert_that(finding["location"]).is_equal_to(f"tools.pytest.{key}")
    assert_that(finding["message"]).contains("never passes this option to pytest")
    assert_that(_argv()).does_not_contain("test_ok")


@pytest.mark.parametrize("include_venv", [False, True])
def test_yaml_junitxml_survives_later_options(
    project: Path,
    include_venv: bool,
) -> None:
    """Keep an explicit JUnit path after the run sets include_venv.

    Args:
        project: Isolated config path.
        include_venv: The run-wide setting applied after YAML.
    """
    project.write_text("tools:\n  pytest:\n    junitxml: custom.xml\n")
    argv = _argv(include_venv)
    assert_that(argv[argv.index("--junitxml") + 1]).is_equal_to("custom.xml")
    assert_that(argv).does_not_contain("report.xml")


def test_yaml_auto_junitxml_false_turns_junit_off(project: Path) -> None:
    """Honour auto_junitxml: false instead of reinstating report.xml.

    Args:
        project: Isolated config path.
    """
    project.write_text("tools:\n  pytest:\n    auto_junitxml: false\n")
    assert_that(_argv()).does_not_contain("--junitxml")


def test_invalid_timeout_method_warns_instead_of_breaking_argv(
    project: Path,
) -> None:
    """Reject a timeout method pytest-timeout does not know.

    Args:
        project: Isolated config path.
    """
    project.write_text("tools:\n  pytest:\n    timeout_method: 1\n")
    finding = tool_option_diagnostics(load_config())[0]
    assert_that(finding).contains_entry({"code": "invalid_type"})
    assert_that(finding["message"]).contains("timeout_method must be one of")
    assert_that(_argv()).does_not_contain("1")


def test_yaml_test_timeout_sets_the_per_test_deadline(project: Path) -> None:
    """Accept tools.pytest.test_timeout and pass it to pytest-timeout.

    Args:
        project: Isolated config path.
    """
    project.write_text("tools:\n  pytest:\n    test_timeout: 45\n")
    assert_that(tool_option_diagnostics(load_config())).is_empty()
    argv = _argv()
    assert_that(argv[argv.index("--timeout") + 1]).is_equal_to("45")


@pytest.mark.parametrize("value", ["0", "-1", '"30"', "2.5", "true", "false"])
def test_invalid_yaml_test_timeout_is_reported_and_ignored(
    project: Path,
    value: str,
) -> None:
    """Diagnose an unusable value and keep the run timeout per test.

    Args:
        project: Isolated config path.
        value: YAML scalar pytest-timeout must not receive.
    """
    project.write_text(f"tools:\n  pytest:\n    test_timeout: {value}\n")
    finding = tool_option_diagnostics(load_config())[0]
    assert_that(finding).contains_entry({"code": "invalid_type"})
    assert_that(finding["location"]).is_equal_to("tools.pytest.test_timeout")
    assert_that(finding["message"]).contains("test_timeout must be a positive integer")
    argv = _argv()
    assert_that(argv[argv.index("--timeout") + 1]).is_equal_to("300")


def test_local_run_records_passing_tests_for_flaky_analytics(
    project: Path,
    cli_runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Feed the automatic report.xml to flaky analytics outside CI.

    Args:
        project: Isolated config path.
        cli_runner: CLI runner.
        monkeypatch: Removes the CI markers analytics would otherwise use.
    """
    for name in CI_ENVIRONMENT_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    cli_runner.invoke(cli, ["test", "tests"])
    history = load_flaky_test_history()
    passed = {node: counts for node, counts in history.items() if "test_ok" in node}
    assert_that(list(passed.values())).is_equal_to(
        [{"passed": 1, "failed": 0, "error": 0}],
    )


@pytest.mark.parametrize("in_ci", [False, True], ids=["local", "ci"])
def test_failed_launch_does_not_count_a_stale_report(
    project: Path,
    cli_runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    in_ci: bool,
) -> None:
    """Count a fresh report once, and ignore it after a launch that ran nothing.

    The first run has a failing test, so a fresh report from a failing suite
    is counted. The second run dies on an unknown option before writing a
    report, so the old report.xml must not add another pass.

    Args:
        project: Isolated config path.
        cli_runner: CLI runner.
        monkeypatch: Controls the CI markers and PYTEST_ADDOPTS.
        in_ci: Whether the CI report.xml fallback is active.
    """
    for name in CI_ENVIRONMENT_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    if in_ci:
        monkeypatch.setenv("CI", "true")
    cli_runner.invoke(cli, ["test", "tests"])
    monkeypatch.setenv("PYTEST_ADDOPTS", "--unknown-invalid-option")
    cli_runner.invoke(cli, ["test", "tests"])
    history = load_flaky_test_history()
    passed = [counts["passed"] for node, counts in history.items() if "test_ok" in node]
    assert_that(passed).is_equal_to([1])
