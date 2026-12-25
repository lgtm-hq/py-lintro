"""Tests for lintro init command."""

from pathlib import Path

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli_utils.commands.init import (
    DEFAULT_CONFIG_TEMPLATE,
    MINIMAL_CONFIG_TEMPLATE,
    init_command,
)
from lintro.config.config_loader import load_config


@pytest.fixture
def runner() -> CliRunner:
    """Create a Click test runner.

    Returns:
        CliRunner: A Click test runner instance.
    """
    return CliRunner()


def test_creates_minimal_template(
    runner: CliRunner,
    tmp_path: Path,
) -> None:
    """Should use minimal template with --minimal flag.

    Args:
        runner: Click test runner instance.
        tmp_path: Temporary directory path for test files.
    """
    with runner.isolated_filesystem(temp_dir=tmp_path):
        runner.invoke(init_command, ["--minimal", "--static"])

        config_file = Path(".lintro-config.yaml")
        content = config_file.read_text()

        # Minimal template should be shorter
        assert_that(content).contains("# Lintro Configuration (Minimal)")
        # But still have core sections
        assert_that(content).contains("enforce:")
        assert_that(content).contains("tools:")
        # Minimal doesn't have all tools
        assert_that(content).does_not_contain("bandit:")


def test_refuses_to_overwrite_existing(
    runner: CliRunner,
    tmp_path: Path,
) -> None:
    """Should refuse to overwrite existing file without --force.

    Args:
        runner: Click test runner instance.
        tmp_path: Temporary directory path for test files.
    """
    with runner.isolated_filesystem(temp_dir=tmp_path):
        # Create existing file (not a valid YAML mapping)
        Path(".lintro-config.yaml").write_text("existing content")

        result = runner.invoke(init_command, ["--static"])

        assert_that(result.exit_code).is_equal_to(1)
        assert_that(result.output).contains("--force")

        # Original content should be preserved
        content = Path(".lintro-config.yaml").read_text()
        assert_that(content).is_equal_to("existing content")


def test_force_overwrites_existing(
    runner: CliRunner,
    tmp_path: Path,
) -> None:
    """Should overwrite existing file with --force.

    Args:
        runner: Click test runner instance.
        tmp_path: Temporary directory path for test files.
    """
    with runner.isolated_filesystem(temp_dir=tmp_path):
        # Create existing file
        Path(".lintro-config.yaml").write_text("existing content")

        result = runner.invoke(init_command, ["--force", "--static"])

        assert_that(result.exit_code).is_equal_to(0)
        assert_that(result.output).contains("Created .lintro-config.yaml")

        # Should have new template content
        content = Path(".lintro-config.yaml").read_text()
        assert_that(content).contains("enforce:")


def test_custom_output_path(
    runner: CliRunner,
    tmp_path: Path,
) -> None:
    """Should create file at custom path with --output.

    Args:
        runner: Click test runner instance.
        tmp_path: Temporary directory path for test files.
    """
    with runner.isolated_filesystem(temp_dir=tmp_path):
        result = runner.invoke(
            init_command,
            ["--output", "custom-config.yaml", "--static"],
        )

        assert_that(result.exit_code).is_equal_to(0)
        assert_that(result.output).contains("Created custom-config.yaml")

        config_file = Path("custom-config.yaml")
        assert_that(config_file.exists()).is_true()


def test_shows_next_steps(
    runner: CliRunner,
    tmp_path: Path,
) -> None:
    """Should show helpful next steps.

    Args:
        runner: Click test runner instance.
        tmp_path: Temporary directory path for test files.
    """
    with runner.isolated_filesystem(temp_dir=tmp_path):
        result = runner.invoke(init_command, ["--static"])

        assert_that(result.output).contains("Next steps:")
        assert_that(result.output).contains("lintro config")
        assert_that(result.output).contains("lintro check")


def test_default_template_is_valid_yaml() -> None:
    """Default template should be valid YAML."""
    import yaml

    parsed = yaml.safe_load(DEFAULT_CONFIG_TEMPLATE)

    assert_that(parsed).contains("enforce")
    assert_that(parsed).contains("execution")
    assert_that(parsed).contains("tools")


def test_minimal_template_is_valid_yaml() -> None:
    """Minimal template should be valid YAML."""
    import yaml

    parsed = yaml.safe_load(MINIMAL_CONFIG_TEMPLATE)

    assert_that(parsed).contains("enforce")
    assert_that(parsed).contains("tools")


def test_default_template_has_sensible_defaults() -> None:
    """Default template should have sensible default values."""
    import yaml

    parsed = yaml.safe_load(DEFAULT_CONFIG_TEMPLATE)

    assert_that(parsed["enforce"]["line_length"]).is_equal_to(88)
    assert_that(parsed["enforce"]["target_python"]).is_equal_to("py313")
    assert_that(parsed["tools"]["ruff"]["enabled"]).is_true()
    assert_that(parsed["defaults"]["mypy"]["strict"]).is_true()
    assert_that(parsed["defaults"]["mypy"]["ignore_missing_imports"]).is_true()


def test_static_init_explains_format_ownership(
    runner: CliRunner,
    tmp_path: Path,
) -> None:
    """``--static`` writes the contending ruff+black pair, so it must explain it.

    The template enables both, which is exactly the pair the ownership notice
    exists to describe; printing it only on the detected path would omit it
    from the one config guaranteed to contain the contention.

    Args:
        runner: Click test runner instance.
        tmp_path: Temporary directory path for test files.
    """
    with runner.isolated_filesystem(temp_dir=tmp_path):
        result = runner.invoke(init_command, ["--static"])

        assert_that(result.exit_code).is_equal_to(0)
        assert_that(result.output).contains("Format ownership:")
        assert_that(result.output).contains("owns FORMAT")
        assert_that(result.output).contains("execution.precedence")


def test_init_omits_the_notice_when_nothing_contends(
    runner: CliRunner,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A config whose tools never contend gets no ownership line.

    Args:
        runner: Click test runner instance.
        tmp_path: Temporary directory path for test files.
        monkeypatch: Pytest monkeypatch fixture.
    """
    import lintro.cli_utils.commands.init as init_module

    monkeypatch.setattr(init_module, "format_ownership_notice", lambda _names: [])

    with runner.isolated_filesystem(temp_dir=tmp_path):
        result = runner.invoke(init_command, ["--static"])

        # Without this the negative assertion below is satisfied by any run
        # that crashed before reaching the notice.
        assert_that(result.exit_code).is_equal_to(0)
        assert_that(result.output).does_not_contain("Format ownership:")


@pytest.mark.parametrize("args", [["--minimal"], ["--minimal", "--static"]])
def test_minimal_presets_load(
    runner: CliRunner,
    tmp_path: Path,
    args: list[str],
) -> None:
    """Both minimal presets round-trip through the real config loader.

    Args:
        runner: Click test runner instance.
        tmp_path: Temporary directory path for test files.
        args: Options selecting the preset.
    """
    config_file = tmp_path / ".lintro-config.yaml"

    result = runner.invoke(init_command, [*args, "--output", str(config_file)])

    assert_that(result.exit_code).is_equal_to(0)
    config = load_config(config_path=config_file)
    assert_that(config.config_path).is_equal_to(str(config_file))
    assert_that(config.enforce.line_length).is_equal_to(88)
