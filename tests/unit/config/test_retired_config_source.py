"""The retired ``tools.<name>.config_source`` key warns and never reaches a tool."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import cast

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli import cli
from lintro.config import clear_config_cache, load_config
from lintro.enums.action import Action
from lintro.tools import tool_manager
from lintro.tools.yamllint.definition import YamllintPlugin
from lintro.utils.config import clear_pyproject_cache
from lintro.utils.execution.tool_configuration import (
    configure_tool_for_execution,
    tool_option_diagnostics,
)
from lintro.utils.run_options import CONFIG_SELECTORS
from lintro.utils.unified_config import UnifiedConfigManager

WARNING = "Configuration warning: tools.{name}.config_source: retired and ignored."


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create an isolated project whose home holds the global config tier.

    Args:
        tmp_path: Temporary project.
        monkeypatch: Directory, home and global-config isolation.

    Returns:
        Path to the project directory.
    """
    home = tmp_path / "home"
    home.mkdir()
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    # The suite disables the global tier; these tests need it read from home.
    monkeypatch.delenv("LINTRO_GLOBAL_CONFIG", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.chdir(root)
    clear_pyproject_cache()
    clear_config_cache()
    return root


def _yamllint_config_args(project: Path) -> list[str]:
    """Configure yamllint as execution does and return its config arguments.

    Args:
        project: Project directory holding ``sample.yaml``.

    Returns:
        The ``--config-file`` arguments yamllint would receive.
    """
    sample = project / "sample.yaml"
    sample.write_text("key: value\n")
    tool = cast(
        YamllintPlugin,
        configure_tool_for_execution(
            tool=tool_manager.get_tool("yamllint"),
            tool_name="yamllint",
            config_manager=UnifiedConfigManager(),
            tool_option_dict={},
            exclude=None,
            include_venv=False,
            incremental=False,
            action=Action.CHECK,
            selected_tools={"yamllint"},
            lintro_config=load_config(),
        ),
    )
    config_args, _, _ = tool._config_invocation(str(sample))
    return config_args


def test_legacy_key_alone_is_reported_and_not_forwarded(project: Path) -> None:
    """The key is kept out of plugin options and named in one finding.

    Args:
        project: Isolated project directory.
    """
    (project / ".lintro-config.yaml").write_text(
        "tools:\n  yamllint:\n    config_source: legacy.yaml\n",
    )

    config = load_config()
    findings = tool_option_diagnostics(config)

    assert_that(dict(config.get_tool_config("yamllint").plugin_options)).is_empty()
    assert_that(findings).is_length(1)
    assert_that(findings[0]["code"]).is_equal_to("deprecated_option")
    assert_that(findings[0]["location"]).is_equal_to(
        "tools.yamllint.config_source",
    )
    assert_that(findings[0]["message"]).contains(
        "never changed which config file yamllint loads",
        "--tool-options yamllint:config_file=<path>",
        "[tool.lintro.yamllint] config_file",
    )


def test_legacy_key_on_tool_without_selector_suggests_none(project: Path) -> None:
    """A tool without its own config option gets no selector suggestion.

    Args:
        project: Isolated project directory.
    """
    (project / ".lintro-config.yaml").write_text(
        "tools:\n  ruff:\n    config_source: ruff.toml\n",
    )

    finding = tool_option_diagnostics(load_config())[0]

    assert_that(finding["message"]).contains(
        "Remove this key. Use native config discovery where supported.",
    )
    assert_that(finding["message"]).does_not_contain("--tool-options", "tools.ruff.")


def test_legacy_key_leaves_tool_config_args_unchanged(project: Path) -> None:
    """Adding the legacy key does not change what yamllint is told to load.

    Args:
        project: Isolated project directory.
    """
    (project / "legacy.yaml").write_text("extends: default\n")
    config_file = project / ".lintro-config.yaml"
    config_file.write_text("tools:\n  yamllint:\n    enabled: true\n")
    before = _yamllint_config_args(project)

    config_file.write_text(
        "tools:\n  yamllint:\n    enabled: true\n    config_source: legacy.yaml\n",
    )

    assert_that(_yamllint_config_args(project)).is_equal_to(before)
    assert_that(before).is_empty()


def test_real_selector_wins_unchanged_next_to_legacy_key(project: Path) -> None:
    """The plugin's own selector is used as written, and the key still warns.

    Args:
        project: Isolated project directory.
    """
    (project / "legacy.yaml").write_text("extends: default\n")
    (project / "real.yaml").write_text("extends: relaxed\n")
    (project / "pyproject.toml").write_text(
        '[tool.lintro.yamllint]\nconfig_file = "real.yaml"\n',
    )
    (project / ".lintro-config.yaml").write_text(
        "tools:\n  yamllint:\n    config_source: legacy.yaml\n",
    )

    config_args = _yamllint_config_args(project)
    findings = tool_option_diagnostics(load_config())

    assert_that(config_args).is_equal_to(
        ["--config-file", str((project / "real.yaml").resolve())],
    )
    assert_that([item["location"] for item in findings]).is_equal_to(
        ["tools.yamllint.config_source"],
    )


def test_run_warns_once_per_tool_on_stderr(project: Path) -> None:
    """Both tiers set the key, yet each running tool warns exactly once.

    Args:
        project: Isolated project directory.
    """
    (Path.home() / ".lintro-config.yaml").write_text(
        "tools:\n  yamllint:\n    config_source: global.yaml\n",
    )
    (project / ".lintro-config.yaml").write_text(
        "tools:\n"
        "  yamllint:\n"
        "    config_source: legacy.yaml\n"
        "  ruff:\n"
        "    config_source: ruff.toml\n",
    )
    (project / "sample.yaml").write_text("key: value\n")

    result = CliRunner().invoke(
        cli,
        ["chk", "--tools", "yamllint,ruff", "--output-format", "json", "."],
    )

    for name in ("yamllint", "ruff"):
        assert_that(result.stderr.count(WARNING.format(name=name))).is_equal_to(1)
    assert_that(result.stdout).does_not_contain("config_source: retired")


def test_config_report_drops_per_tool_source_and_keeps_provenance(
    project: Path,
) -> None:
    """Human and JSON reports keep top-level provenance and nothing per tool.

    Args:
        project: Isolated project directory.
    """
    (project / ".lintro-config.yaml").write_text(
        "tools:\n  yamllint:\n    config_source: legacy-marker.yaml\n",
    )
    runner = CliRunner()

    human = runner.invoke(cli, ["config"])
    machine = runner.invoke(cli, ["config", "--json"])
    data = json.loads(machine.stdout)

    assert_that(human.stdout).contains("Config Source:")
    assert_that(human.stdout.count("Config Source")).is_equal_to(1)
    assert_that(human.stdout).does_not_contain("legacy-marker.yaml")
    assert_that(data["config_source"]).ends_with(".lintro-config.yaml")
    assert_that(machine.stdout).does_not_contain("legacy-marker.yaml")
    assert_that(
        [
            name
            for name, tool in data["tool_configs"].items()
            if "config_source" in tool
        ],
    ).is_empty()


@pytest.mark.parametrize(("tool_name", "selector"), sorted(CONFIG_SELECTORS.items()))
def test_suggested_selector_is_a_real_plugin_option(
    tool_name: str,
    selector: str,
) -> None:
    """Every suggested selector exists on its plugin.

    Args:
        tool_name: Registered tool name.
        selector: Option the warning suggests.
    """
    tool = tool_manager.get_tool(tool_name)
    accepted = set(tool.definition.default_options) | set(
        inspect.signature(tool.set_options).parameters,
    )

    assert_that(accepted).contains(selector)


def test_mixed_tool_spellings_warn_once(project: Path) -> None:
    """Two spellings of one tool across tiers still produce one warning.

    Args:
        project: Isolated project directory.
    """
    (Path.home() / ".lintro-config.yaml").write_text(
        "tools:\n  svelte_check:\n    config_source: global.yaml\n",
    )
    (project / ".lintro-config.yaml").write_text(
        "tools:\n  svelte-check:\n    config_source: local.yaml\n",
    )

    findings = tool_option_diagnostics(load_config())
    result = CliRunner().invoke(
        cli,
        ["chk", "--tools", "svelte-check", "--output-format", "json", "."],
    )

    assert_that(
        [item["location"] for item in findings if item["code"] == "deprecated_option"],
    ).is_equal_to(["tools.svelte-check.config_source"])
    assert_that(
        result.stderr.count(WARNING.format(name="svelte-check")),
    ).is_equal_to(1)
