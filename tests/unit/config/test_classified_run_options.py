"""Forward classified run options from ``.lintro-config.yaml`` (#3676).

Each test writes a ``tools.<name>`` block, configures the plugin exactly as a
run does, and reads the command line the tool would receive.
"""

from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

from lintro.config import load_config
from lintro.enums.action import Action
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
    monkeypatch.delenv("SEMGREP_RULES", raising=False)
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


def _flag_value(argv: list[str], flag: str) -> str:
    """Return the argument that follows a flag.

    Args:
        argv: Command line.
        flag: Flag to look up.

    Returns:
        The flag's value.
    """
    return argv[argv.index(flag) + 1]


def test_semgrep_rule_source_and_metrics_come_from_yaml(project: Path) -> None:
    """Select Semgrep's rule source in YAML, which lets metrics be turned off.

    Args:
        project: Isolated config path.
    """
    project.with_name("rules.yml").write_text("rules: []\n")
    project.write_text(
        "tools:\n  semgrep:\n    config: rules.yml\n    metrics: 'off'\n",
    )
    argv = _configured("semgrep")._build_check_command(["example.py"])
    assert_that(_flag_value(argv, "--config")).is_equal_to("rules.yml")
    assert_that(argv).does_not_contain("auto")
    assert_that(_flag_value(argv, "--metrics")).is_equal_to("off")


def test_mypy_config_selector_and_cache_come_from_yaml(project: Path) -> None:
    """Point mypy at a config file and cache directory from YAML.

    Args:
        project: Isolated config path.
    """
    project.with_name("custom.ini").write_text("[mypy]\n")
    project.write_text(
        "tools:\n  mypy:\n    config_file: custom.ini\n    cache_dir: .mycache\n",
    )
    argv = _configured("mypy")._build_command(["a.py"])
    assert_that(_flag_value(argv, "--config-file")).ends_with("custom.ini")
    assert_that(_flag_value(argv, "--cache-dir")).is_equal_to(".mycache")


def test_pip_audit_ignore_list_without_native_home_comes_from_yaml(
    project: Path,
) -> None:
    """Keep pip-audit's ignore list in YAML, since pip-audit has no config file.

    Args:
        project: Isolated config path.
    """
    project.write_text(
        "tools:\n  pip_audit:\n    ignore_vulns: [GHSA-aaaa-bbbb-cccc]\n",
    )
    argv = _configured("pip_audit")._build_command()
    assert_that(_flag_value(argv, "--ignore-vuln")).is_equal_to(
        "GHSA-aaaa-bbbb-cccc",
    )
    assert_that(tool_option_diagnostics(load_config())).is_empty()


def test_cppcheck_rules_without_native_home_come_from_yaml(project: Path) -> None:
    """Apply cppcheck's language standard from YAML, as it reads no config file.

    Args:
        project: Isolated config path.
    """
    project.write_text("tools:\n  cppcheck:\n    std: c11\n    inconclusive: true\n")
    argv = _configured("cppcheck")._build_command(["a.c"])
    assert_that(argv).contains("--std=c11", "--inconclusive")


def test_shellcheck_threshold_applies_and_rule_list_stays_native(
    project: Path,
) -> None:
    """Apply the reporting threshold from YAML and leave the rule list out.

    Args:
        project: Isolated config path.
    """
    project.write_text(
        "tools:\n  shellcheck:\n    severity: error\n    exclude: [SC2086]\n",
    )
    argv = _configured("shellcheck")._build_command()
    assert_that(_flag_value(argv, "--severity")).is_equal_to("error")
    assert_that(argv).does_not_contain("SC2086")
    findings = tool_option_diagnostics(load_config())
    assert_that([item["location"] for item in findings]).is_equal_to(
        ["tools.shellcheck.exclude"],
    )
    assert_that(findings[0]["message"]).contains("a rule", ".shellcheckrc")


def test_rule_key_names_the_native_config(project: Path) -> None:
    """Tell a user who sets a ruff rule in YAML where it belongs.

    Args:
        project: Isolated config path.
    """
    project.write_text("tools:\n  ruff:\n    select: [E]\n")
    finding = tool_option_diagnostics(load_config())[0]
    assert_that(finding).contains_entry({"code": "ignored_option"})
    assert_that(finding["message"]).contains(
        "a rule, not applied from .lintro-config.yaml",
        "pyproject.toml",
    )
    assert_that(_configured("ruff").options.get("select")).is_none()


def test_cli_only_run_option_gives_its_reason(project: Path) -> None:
    """Explain why pytest's timeout is not read from YAML.

    Args:
        project: Isolated config path.
    """
    project.write_text("tools:\n  pytest:\n    timeout: 60\n")
    finding = tool_option_diagnostics(load_config())[0]
    assert_that(finding["location"]).is_equal_to("tools.pytest.timeout")
    assert_that(finding["message"]).contains(
        "per-test deadline",
        "--tool-options pytest:timeout=",
    )


def test_idiom_review_yaml_enabled_stays_the_enable_flag(project: Path) -> None:
    """Keep the reserved ``enabled`` key away from idiom-review's opt-in.

    Args:
        project: Isolated config path.
    """
    project.write_text(
        "tools:\n  idiom-review:\n    enabled: true\n    max_files: 3\n",
    )
    options = _configured("idiom-review").options
    assert_that(options["enabled"]).is_false()
    assert_that(options["max_files"]).is_equal_to(3)


def test_semgrep_reserved_rule_packs_key_reaches_the_plugin(project: Path) -> None:
    """Hand the reserved ``rule_packs`` key to Semgrep's option of that name.

    Args:
        project: Isolated config path.
    """
    project.write_text("tools:\n  semgrep:\n    rule_packs: [python/none-coercion]\n")
    options = _configured("semgrep").options
    assert_that(options["rule_packs"]).is_equal_to(["python/none-coercion"])
