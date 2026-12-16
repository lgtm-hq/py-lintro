"""A selected native config replaces the discovered one; verdicts stay true (#3676).

Covers the selectors and failure policies the first classification exposed
under ``tools.<name>``: bandit's ``configfile``, mypy's ``config_file``, and
the exit-code settings lintro's verdict never reads.
"""

import shutil
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli import cli
from lintro.config import load_config
from lintro.enums.action import Action
from lintro.tools import tool_manager
from lintro.utils.config import clear_pyproject_cache
from lintro.utils.execution.tool_configuration import (
    configure_tool_for_execution,
    tool_option_diagnostics,
)
from lintro.utils.unified_config import UnifiedConfigManager

_DOCS = Path(__file__).resolve().parents[3] / "docs" / "tool-options.md"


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


def _configured(name: str) -> Any:
    """Configure a private plugin copy exactly as execution does.

    Args:
        name: Registered tool name.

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
        selected_tools={name},
        lintro_config=load_config(),
    )


def _bandit_project(project: Path, selected: str) -> Any:
    """Configure bandit with a discovered [tool.bandit] and a selected file.

    Args:
        project: Isolated config path.
        selected: Value of ``tools.bandit.configfile``.

    Returns:
        The configured bandit copy.
    """
    project.with_name("pyproject.toml").write_text(
        '[tool.bandit]\nskips = ["B101"]\nexclude_dirs = ["legacy"]\n',
    )
    project.with_name("custom.yaml").write_text("tests: [B602]\n")
    project.write_text(f"tools:\n  bandit:\n    configfile: {selected}\n")
    clear_pyproject_cache()
    return _configured("bandit")


def test_bandit_selected_config_drops_discovered_rules(project: Path) -> None:
    """Run bandit on the selected file only, without pyproject's skips.

    Args:
        project: Isolated config path.
    """
    tool = _bandit_project(project, "custom.yaml")
    argv = tool._build_check_command(["a.py"])
    assert_that(argv[argv.index("-c") + 1]).ends_with("custom.yaml")
    assert_that(argv).does_not_contain("-s").does_not_contain("B101")
    (
        assert_that(tool.exclude_patterns)
        .does_not_contain("legacy/*")
        .does_not_contain("legacy/**/*")
    )


def test_bandit_selecting_the_discovered_file_keeps_its_rules(project: Path) -> None:
    """Keep pyproject's settings when it is the selected file.

    Args:
        project: Isolated config path.
    """
    tool = _bandit_project(project, "pyproject.toml")
    argv = tool._build_check_command(["a.py"])
    assert_that(argv[argv.index("-s") + 1]).is_equal_to("B101")
    assert_that(tool.exclude_patterns).contains("legacy/*")


def test_mypy_scope_comes_from_the_selected_config(project: Path) -> None:
    """Check the selected config's files, not the discovered config's.

    Args:
        project: Isolated config path.
    """
    for folder, body in (("legacy", 'x: int = "s"\n'), ("src", "y: int = 1\n")):
        (project.parent / folder).mkdir()
        (project.parent / folder / "mod.py").write_text(body)
    project.with_name("mypy.ini").write_text("[mypy]\nfiles = legacy\n")
    project.with_name("custom.ini").write_text("[mypy]\nfiles = src\n")
    project.write_text("tools:\n  mypy:\n    config_file: custom.ini\n")
    result = _configured("mypy").check(["."], {})
    assert_that(result.issues_count).is_equal_to(0)
    assert_that(result.success).is_true()


@pytest.mark.parametrize(
    ("tool", "key", "value"),
    [
        ("hadolint", "failure_threshold", "error"),
        ("hadolint", "no_fail", "true"),
        ("yamllint", "strict", "true"),
    ],
)
def test_exit_code_policy_is_reported_as_inert(
    project: Path,
    tool: str,
    key: str,
    value: str,
) -> None:
    """Say that a setting lintro's verdict never reads changes nothing.

    Args:
        project: Isolated config path.
        tool: Tool name.
        key: Exit-code setting.
        value: YAML value.
    """
    project.write_text(f"tools:\n  {tool}:\n    {key}: {value}\n")
    finding = tool_option_diagnostics(load_config())[0]
    assert_that(finding["location"]).is_equal_to(f"tools.{tool}.{key}")
    assert_that(finding["message"]).contains("changes nothing")


@pytest.mark.skipif(shutil.which("hadolint") is None, reason="needs hadolint")
@pytest.mark.parametrize("setting", ["failure_threshold: error", "no_fail: true"])
def test_hadolint_warning_still_fails_and_is_reported(
    project: Path,
    cli_runner: CliRunner,
    setting: str,
) -> None:
    """Keep the warning, the failing exit and the explanation together.

    Args:
        project: Isolated config path.
        cli_runner: CLI runner.
        setting: Exit-code policy written under tools.hadolint.
    """
    project.with_name("Dockerfile").write_text("FROM ubuntu:latest\n")
    project.write_text(f"tools:\n  hadolint:\n    {setting}\n")
    result = cli_runner.invoke(
        cli,
        ["chk", "--tools", "hadolint", "--output-format", "json", "Dockerfile"],
    )
    assert_that(result.exit_code).is_equal_to(1)
    assert_that(result.stdout).contains("DL3007", "changes nothing")


def test_generated_tables_hold_no_inline_html() -> None:
    """Keep placeholders such as tools.<name> from reading as HTML (MD033)."""
    rows = [
        line
        for line in _DOCS.read_text(encoding="utf-8").splitlines()
        if line.startswith("|")
    ]
    prose = [
        "".join(part for index, part in enumerate(row.split("`")) if index % 2 == 0)
        for row in rows
    ]
    assert_that([cell for cell in prose if "<" in cell or ">" in cell]).is_empty()


def test_mypy_selected_config_under_home_sets_the_scope(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Expand ~ in config_file, as the mypy command line does.

    Args:
        project: Isolated config path.
        monkeypatch: Points HOME at a temporary directory.
    """
    home = project.parent / "home"
    (home / "cfg").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    for folder, body in (("legacy", 'x: int = "s"\n'), ("src", "y: int = 1\n")):
        (project.parent / folder).mkdir()
        (project.parent / folder / "mod.py").write_text(body)
    project.with_name("mypy.ini").write_text("[mypy]\nfiles = legacy\n")
    (home / "cfg" / "custom.ini").write_text("[mypy]\nfiles = src\n")
    project.write_text("tools:\n  mypy:\n    config_file: ~/cfg/custom.ini\n")
    result = _configured("mypy").check(["."], {})
    assert_that(result.issues_count).is_equal_to(0)
    assert_that(result.success).is_true()


def test_bandit_explicit_value_equal_to_discovered_survives_configfile(
    project: Path,
) -> None:
    """Keep an explicit skip even when it matches pyproject's value.

    Args:
        project: Isolated config path.
    """
    tool = _bandit_project(project, "pyproject.toml").copy_for_execution()
    tool.reset_options()
    tool.set_options(skips="B101")
    tool.set_options(configfile="custom.yaml")
    argv = tool._build_check_command(["a.py"])
    assert_that(argv[argv.index("-s") + 1]).is_equal_to("B101")
    assert_that(tool.exclude_patterns).does_not_contain("legacy/*")


def test_mypy_dot_tilde_config_is_the_project_file(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Read ./~/mypy.ini from the project, as mypy's --config-file does.

    Args:
        project: Isolated config path.
        monkeypatch: Points HOME at a directory with a different mypy.ini.
    """
    home = project.parent / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for folder, body in (("bad", 'x: int = "s"\n'), ("good", "y: int = 1\n")):
        (project.parent / folder).mkdir()
        (project.parent / folder / "mod.py").write_text(body)
    (project.parent / "~").mkdir()
    (project.parent / "~" / "mypy.ini").write_text("[mypy]\nfiles = bad\n")
    (home / "mypy.ini").write_text("[mypy]\nfiles = good\n")
    project.write_text("tools:\n  mypy:\n    config_file: ./~/mypy.ini\n")
    result = _configured("mypy").check(["."], {})
    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.success).is_false()


@pytest.mark.parametrize(
    "files",
    ["src, more", "\n    src\n    more"],
    ids=["comma", "newline"],
)
def test_mypy_selected_ini_with_several_directories(project: Path, files: str) -> None:
    """Check every directory a selected INI lists, as mypy reads the list.

    Args:
        project: Isolated config path.
        files: INI ``files`` value naming two directories.
    """
    for folder, body in (("src", "y: int = 1\n"), ("more", 'x: int = "s"\n')):
        (project.parent / folder).mkdir()
        (project.parent / folder / "mod.py").write_text(body)
    project.with_name("custom.ini").write_text(f"[mypy]\nfiles = {files}\n")
    project.write_text("tools:\n  mypy:\n    config_file: custom.ini\n")
    result = _configured("mypy").check(["."], {})
    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.issues[0].file).contains("more")


def test_bandit_rejected_update_leaves_the_plugin_unchanged(project: Path) -> None:
    """Keep discovered rules and exclusions when the update is rejected.

    Args:
        project: Isolated config path.
    """
    tool = _bandit_project(project, "pyproject.toml").copy_for_execution()
    tool.reset_options()
    before = (dict(tool.options), list(tool.exclude_patterns))
    with pytest.raises(ValueError, match="Timeout"):
        tool.set_options(configfile="custom.yaml", timeout="invalid")
    assert_that((dict(tool.options), list(tool.exclude_patterns))).is_equal_to(before)
    tool.set_options(configfile="custom.yaml")
    argv = tool._build_check_command(["a.py"])
    assert_that(argv).does_not_contain("-s")
