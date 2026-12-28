"""Tests for the init command."""

from pathlib import Path

import pytest
import yaml
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli import cli
from lintro.cli_utils.commands.init import init_command
from lintro.config.config_loader import load_config

# The user settings here differ from what ``lintro init`` generates for a Python
# project, so an overwrite cannot pass for a merge. ``mypy`` is a generated tool
# with user settings, ``ruff`` is enabled in both lists, and ``prettier`` is
# only enabled here.
EXISTING_PROJECT_CONFIG = """\
enforce:
  line_length: 100
execution:
  enabled_tools: [ruff, prettier]
  fail_fast: true
  max_workers: 3
defaults:
  prettier:
    singleQuote: true
tools:
  mypy:
    enabled: false
    auto_install: false
  prettier:
    enabled: true
"""


def test_init_command_help() -> None:
    """Test that init command displays help."""
    runner = CliRunner()
    result = runner.invoke(cli, ["init", "--help"])
    assert_that(result.exit_code).is_equal_to(0)
    assert_that(result.output).contains("Initialize Lintro configuration")
    assert_that(result.output).contains("--with-native-configs")


def test_init_creates_minimal_config() -> None:
    """Test that init --minimal creates minimal config."""
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(init_command, ["--minimal"])
        assert_that(result.exit_code).is_equal_to(0)
        assert_that(Path(".lintro-config.yaml").exists()).is_true()

        content = Path(".lintro-config.yaml").read_text()
        assert_that(content).contains("line_length: 88")
        # Minimal config should be shorter
        assert_that(len(content)).is_less_than(500)


def test_init_overwrites_with_force() -> None:
    """Test that init --force overwrites existing config."""
    runner = CliRunner()
    with runner.isolated_filesystem():
        # Create existing config
        Path(".lintro-config.yaml").write_text("existing: true")

        result = runner.invoke(init_command, ["--force"])
        assert_that(result.exit_code).is_equal_to(0)

        # Content should be replaced
        content = Path(".lintro-config.yaml").read_text()
        assert_that(content).contains("line_length: 88")
        assert_that(content).does_not_contain("existing: true")


def test_with_native_configs_creates_all_files() -> None:
    """Test that --with-native-configs creates native tool config files."""
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(init_command, ["--with-native-configs"])
        assert_that(result.exit_code).is_equal_to(0)

        # Check all files were created
        assert_that(Path(".lintro-config.yaml").exists()).is_true()
        assert_that(Path(".markdownlint-cli2.jsonc").exists()).is_true()


def test_markdownlint_config_has_correct_content() -> None:
    """Test that .markdownlint-cli2.jsonc has correct content."""
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(init_command, ["--with-native-configs"])
        assert_that(result.exit_code).is_equal_to(0)

        # Use string assertions since JSONC files may contain comments
        content = Path(".markdownlint-cli2.jsonc").read_text()
        assert_that(content).contains('"config"')
        assert_that(content).contains("MD013")


def test_native_configs_skips_existing_without_force() -> None:
    """Test that native configs are skipped if they exist without --force."""
    runner = CliRunner()
    with runner.isolated_filesystem():
        # Create existing markdownlint config
        Path(".markdownlint-cli2.jsonc").write_text('{"existing": true}')

        result = runner.invoke(init_command, ["--with-native-configs"])
        assert_that(result.exit_code).is_equal_to(0)
        assert_that(result.output).contains("Skipped .markdownlint-cli2.jsonc")

        # Original content should be preserved
        content = Path(".markdownlint-cli2.jsonc").read_text()
        assert_that(content).is_equal_to('{"existing": true}')


def test_output_shows_all_created_files() -> None:
    """Test that output lists all created files."""
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(init_command, ["--with-native-configs"])
        assert_that(result.exit_code).is_equal_to(0)
        # Should show multiple files were created
        assert_that(result.output).matches(r"Created \d+ files")
        assert_that(result.output).contains(".lintro-config.yaml")
        assert_that(result.output).contains(".markdownlint-cli2.jsonc")


def test_init_via_cli() -> None:
    """Test that init works via the main CLI."""
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(cli, ["init"])
        assert_that(result.exit_code).is_equal_to(0)
        assert_that(Path(".lintro-config.yaml").exists()).is_true()


def test_init_always_prints_detected_line_in_empty_project() -> None:
    """The Detected line prints even when no languages are detected.

    Regression test for #1423: init output must be consistent across runs;
    an empty project shows "Detected: none" rather than dropping the line.
    """
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(init_command, [])
        assert_that(result.exit_code).is_equal_to(0)
        assert_that(result.output).contains("Detected:")
        assert_that(result.output).contains("Profile:")


def test_init_merges_into_existing_project_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Plain ``init`` adds missing entries and keeps every existing setting.

    Args:
        tmp_path: Temporary directory path for test files.
        monkeypatch: Pytest monkeypatch fixture.
    """
    runner = CliRunner()
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    fresh_file = tmp_path / "fresh.yaml"
    Path("app.py").touch()
    fresh_result = runner.invoke(cli, ["init", "--output", str(fresh_file)])
    assert_that(fresh_result.exit_code).is_equal_to(0)
    fresh = yaml.safe_load(fresh_file.read_text(encoding="utf-8"))

    config_file = Path(".lintro-config.yaml")
    config_file.write_text(EXISTING_PROJECT_CONFIG, encoding="utf-8")
    existing = yaml.safe_load(EXISTING_PROJECT_CONFIG)
    # Guard the premise: init has entries to add, and one to leave alone.
    assert_that(fresh["tools"]).contains("black", "mypy", "ruff")
    assert_that(fresh["tools"]).does_not_contain("prettier")
    assert_that(fresh["execution"]["enabled_tools"]).contains("black", "ruff")
    assert_that(fresh["execution"]["enabled_tools"]).does_not_contain("prettier")

    result = runner.invoke(cli, ["init"])

    assert_that(result.exit_code).is_equal_to(0)
    merged = yaml.safe_load(config_file.read_text(encoding="utf-8"))

    # User-managed keys survive, and no generated value replaces them.
    assert_that(merged["enforce"]).is_equal_to(existing["enforce"])
    assert_that(merged["defaults"]).is_equal_to(existing["defaults"])
    assert_that(merged["execution"]["fail_fast"]).is_true()
    assert_that(merged["execution"]["max_workers"]).is_equal_to(3)

    # Existing tool settings survive and the missing entries appear.
    assert_that(merged["tools"]).is_equal_to(fresh["tools"] | existing["tools"])

    # Enabled tools are the union of both lists, each named once.
    enabled_tools = merged["execution"]["enabled_tools"]
    assert_that(enabled_tools).does_not_contain_duplicates()
    assert_that(set(enabled_tools)).is_equal_to(
        set(existing["execution"]["enabled_tools"])
        | set(fresh["execution"]["enabled_tools"]),
    )

    # The merged file is still a config lintro accepts.
    loaded = load_config(config_path=config_file)
    assert_that(loaded.enforce.line_length).is_equal_to(100)


def test_init_leaves_a_merged_project_config_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second plain ``init`` finds nothing to add and keeps the same bytes.

    Args:
        tmp_path: Temporary directory path for test files.
        monkeypatch: Pytest monkeypatch fixture.
    """
    runner = CliRunner()
    monkeypatch.chdir(tmp_path)
    Path("app.py").touch()
    config_file = Path(".lintro-config.yaml")
    config_file.write_text(EXISTING_PROJECT_CONFIG, encoding="utf-8")

    first = runner.invoke(cli, ["init"])
    assert_that(first.exit_code).is_equal_to(0)
    assert_that(" ".join(first.output.split())).contains("Merged new entries")
    merged_bytes = config_file.read_bytes()

    second = runner.invoke(cli, ["init"])

    assert_that(second.exit_code).is_equal_to(0)
    assert_that(" ".join(second.output.split())).contains("already up to date")
    assert_that(config_file.read_bytes()).is_equal_to(merged_bytes)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        pytest.param(b"tools: [ruff\r\n", "Could not parse", id="malformed"),
        pytest.param(b"- ruff\r\n- black\r\n", "not a YAML mapping", id="sequence"),
        pytest.param(b"# to do\r\n", "not a YAML mapping", id="comment-only"),
    ],
)
def test_init_refuses_unmergeable_project_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    content: bytes,
    message: str,
) -> None:
    """Plain ``init`` rejects a config it cannot merge and leaves its bytes alone.

    Args:
        tmp_path: Temporary directory path for test files.
        monkeypatch: Pytest monkeypatch fixture.
        content: Existing file content; CRLF endings expose a text-mode rewrite.
        message: Text that names the reason for the refusal.
    """
    runner = CliRunner()
    monkeypatch.chdir(tmp_path)
    config_file = Path(".lintro-config.yaml")
    config_file.write_bytes(content)

    result = runner.invoke(cli, ["init"])

    assert_that(result.exit_code).is_equal_to(1)
    assert_that(" ".join(result.output.split())).contains(message)
    assert_that(result.output).contains("--force")
    assert_that(config_file.read_bytes()).is_equal_to(content)
