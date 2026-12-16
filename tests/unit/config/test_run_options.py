"""Exercise YAML run options through the CLI and execution configuration."""

import csv
import json
from pathlib import Path
from typing import cast

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli import cli
from lintro.config import load_config
from lintro.enums.action import Action
from lintro.exceptions.errors import ConfigurationError
from lintro.tools import tool_manager
from lintro.tools.semgrep.definition import SemgrepPlugin
from lintro.utils.config import clear_pyproject_cache
from lintro.utils.execution.tool_configuration import (
    configure_tool_for_execution,
    resolve_run_formatting,
    tool_option_diagnostics,
)
from lintro.utils.run_options import resolve_run_options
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
            "--jobs",
            "2",
            "--verbose",
            "example.py",
        ],
    )
    assert_that(tool._get_effective_timeout()).is_equal_to(123)


@pytest.mark.parametrize("value", ['"1.5"', "bogus"], ids=["fraction", "not_a_size"])
def test_semgrep_yaml_size_semgrep_rejects_fails_the_run(
    project: Path,
    value: str,
) -> None:
    """Keep an unparseable YAML size so the run fails instead of skipping.

    Semgrep rejected these sizes when lintro passed the flag. The value must
    not be dropped as invalid (scanning with no limit) or read as 1 byte
    (skipping every file); check raises, which the executor reports as a
    failed tool (#3650).

    Args:
        project: Isolated config path.
        value: YAML scalar Semgrep rejects as a size.
    """
    project.write_text(f"tools:\n  semgrep:\n    max_target_bytes: {value}\n")
    (project.parent / "big.py").write_text("print(111)\n")
    tool = _semgrep()

    assert_that(tool.options.get("max_target_bytes")).is_equal_to(value.strip('"'))
    assert_that(tool.check).raises(ValueError).when_called_with(
        [str(project.parent / "big.py")],
        {},
    ).contains("is not a size Semgrep accepts")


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
    note = tool_option_diagnostics(load_config())
    assert_that(note[0]["message"]).contains(
        ".lintro-config.yaml",
        "[tool.lintro.semgrep]",
    )
    project.write_text("tools: {semgrep: {jobs: -1, quiet: true}}")
    argv = _semgrep()._build_check_command(["."])
    assert_that(argv[-4:]).is_equal_to(["--jobs", "5", "--quiet", "."])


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
    assert_that(load_config().get_tool_config("semgrep").plugin_options).is_empty()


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
        "--tool-options ruff:select=",
    ).does_not_contain("tools.semgrep.jobs")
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
    all_warnings = json.loads(validation.stdout)["warnings"]
    assert_that(all_warnings).is_length(3)
    assert_that(all_warnings[-1]["message"]).contains("using the retained settings")
    assert_that(diagnostics).is_length(2).is_equal_to(
        [{k: v for k, v in item.items() if v is not None} for item in all_warnings[:2]],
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
            yaml_options=config.get_tool_config(name).plugin_options,
        )
        assert_that(tool.options).described_as(name).is_equal_to(legacy.options)
        if name == "pytest":
            assert_that(tool.definition.run_options).does_not_contain("timeout")
            manager.apply_config_to_tool(tool, yaml_options={"timeout": 89})
            assert_that(tool.options).is_equal_to(legacy.options)
            continue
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
    assert_that(load_config().get_tool_config("semgrep").plugin_options).is_empty()
    assert_that(_semgrep()._build_check_command(["."])[-5:]).is_equal_to(
        ["--severity", "ERROR", "--jobs", "4", "."],
    )


@pytest.mark.parametrize(
    ("toml", "yaml", "expected"),
    [(None, None, 5), (3, None, 3), (None, 2, 2), (3, 2, 2), (None, -1, 5)],
)
def test_global_jobs(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    toml: int | None,
    yaml: int | None,
    expected: int,
) -> None:
    """Global defaults survive only when the project has no usable setting.

    Args:
        project: Project YAML path.
        monkeypatch: Environment isolation.
        toml: Project TOML jobs.
        yaml: Project YAML jobs.
        expected: Resolved worker count.
    """
    user = project.with_name("user.yaml")
    user.write_text("tools: {semgrep: {jobs: 5}}")
    monkeypatch.setenv("LINTRO_GLOBAL_CONFIG", str(user))
    if toml is not None:
        project.with_name("pyproject.toml").write_text(
            f"[tool.lintro.semgrep]\njobs = {toml}\n",
        )
    if yaml is not None:
        project.write_text(f"tools:\n  semgrep:\n    jobs: {yaml}\n")
    assert_that(_semgrep()._build_check_command(["."])[-3:]).is_equal_to(
        ["--jobs", str(expected), "."],
    )
    notes = tool_option_diagnostics(load_config())
    if yaml == -1:
        assert_that(notes[0]["message"]).contains(str(user), str(project))
    elif yaml and toml:
        assert_that(notes[0]["message"]).contains(
            str(project),
            str(project.with_name("pyproject.toml")),
        )
    else:
        assert_that(notes).is_empty()


@pytest.mark.parametrize(
    "value",
    ["-1", "0.1", ".nan", ".inf", "86401", "100000000000000000000"],
)
def test_yaml_timeout_fallback(project: Path, value: str) -> None:
    """Reject unsafe process timeouts without losing a valid TOML value.

    Args:
        project: Project YAML path.
        value: Invalid YAML literal.
    """
    project.with_name("pyproject.toml").write_text(
        "[tool.lintro.semgrep]\ntimeout = 66\n",
    )
    project.write_text(f"tools:\n  semgrep:\n    timeout: {value}\n")
    assert_that(_semgrep()._get_effective_timeout()).is_equal_to(66)
    warning = tool_option_diagnostics(load_config())[0]
    assert_that(warning["message"]).contains(
        "invalid value",
        str(project),
        "pyproject.toml",
    )


def test_global_typo(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: CliRunner,
) -> None:
    """Show the global source and spelling hint even without a project file.

    Args:
        project: Project YAML path.
        monkeypatch: Environment isolation.
        cli_runner: CLI runner.
    """
    user = project.with_name("user.yaml")
    user.write_text("tools: {ruff: {timeout_s: 50}}")
    monkeypatch.setenv("LINTRO_GLOBAL_CONFIG", str(user))
    project.with_name("clean.py").write_text("x = 1\n")
    run = cli_runner.invoke(cli, ["chk", "clean.py", "--tools", "ruff"])
    validation = cli_runner.invoke(cli, ["config", "validate", "--json"])
    assert_that(run.exit_code).described_as(run.output).is_zero()
    assert_that(run.stdout).contains(str(user), "did you mean 'timeout'")
    assert_that(validation.exit_code).described_as(validation.output).is_zero()
    item = json.loads(validation.stdout)["warnings"][0]
    assert_that(item["message"]).contains(str(user))
    assert_that(item["suggestion"]).is_equal_to("timeout")


def test_validation_guidance(project: Path, cli_runner: CliRunner) -> None:
    """Keep literal TOML brackets and compatibility hints in validation.

    Args:
        project: Project YAML path.
        cli_runner: CLI runner.
    """
    project.write_text("""tools:
  ruff: {select: [E], line-length: 88}
  oxlint: {config_file: a}
  ruf: {enabled: true}
  semgrep: {metrics: "off"}
""")
    human = cli_runner.invoke(cli, ["config", "validate"], env={"COLUMNS": "220"})
    assert_that(human.stdout).contains(
        "[tool.lintro.ruff]",
        "Set it in ruff's native config",
        "--tool-options ruff:select=",
    )
    machine = cli_runner.invoke(cli, ["config", "validate", "--json"])
    warnings = json.loads(machine.stdout)["warnings"]
    by_key = {item["location"]: item for item in warnings}
    run = tool_option_diagnostics(load_config(), selected=["ruff"])
    unknown = next(item for item in run if item["code"] == "unknown_tool")
    assert_that(unknown).is_equal_to(by_key["tools"])
    assert_that(by_key["tools.ruff.line-length"]).contains_entry(
        code="deprecated_option",
        suggestion="line_length",
    )
    assert_that(by_key["tools.oxlint.config_file"]).contains_entry(
        suggestion="config",
    )
    assert_that(by_key["tools"]).contains_entry(code="unknown_tool", suggestion="ruff")
    # metrics is a run option since #3676; a valid value draws no warning.
    assert_that(by_key).does_not_contain_key("tools.semgrep.metrics")


@pytest.mark.parametrize("fmt", ["sarif", "csv", "markdown"])
def test_warning_stderr(project: Path, cli_runner: CliRunner, fmt: str) -> None:
    """Keep warnings away from structured stdout.

    Args:
        project: Project YAML path.
        cli_runner: CLI runner.
        fmt: Report format.
    """
    project.write_text("tools: {ruff: {typo: 1}}")
    project.with_name("clean.py").write_text("x = 1\n")
    result = cli_runner.invoke(
        cli,
        ["chk", "clean.py", "--tools", "ruff", "--output-format", fmt],
    )
    assert_that(result.exit_code).described_as(result.output).is_zero()
    assert_that(result.stderr).contains("tools.ruff.typo")
    assert_that(result.stdout).does_not_contain("Configuration warning")
    if fmt == "sarif":
        assert_that(json.loads(result.stdout)["version"]).is_equal_to("2.1.0")
    elif fmt == "csv":
        header = next(csv.reader(result.stdout.splitlines()))
        assert_that(len(header)).is_greater_than(1)
    else:
        assert_that(result.stdout).starts_with("#")


def test_override_visibility(project: Path, cli_runner: CliRunner) -> None:
    """Show only effective overrides, and only in JSON or validation.

    Args:
        project: Project YAML path.
        cli_runner: CLI runner.
    """
    project.write_text("tools: {ruff: {timeout: 30}}")
    project.with_name("pyproject.toml").write_text("[tool.lintro.ruff]\ntimeout=40\n")
    project.with_name("clean.py").write_text("x = 1\n")
    args = ["chk", "clean.py", "--tools", "ruff"]
    human = cli_runner.invoke(cli, args)
    (
        assert_that(human.output)
        .does_not_contain("Configuration warning")
        .does_not_contain("overrides [tool.lintro.ruff]")
    )
    args.extend(["--output-format", "json"])
    report = json.loads(cli_runner.invoke(cli, args).stdout)
    assert_that(report["diagnostics"][0]["code"]).is_equal_to("overridden_option")
    args.extend(["--tool-options", "ruff:timeout=20"])
    assert_that(json.loads(cli_runner.invoke(cli, args).stdout)).does_not_contain(
        "diagnostics",
    )


@pytest.mark.parametrize("command", ["chk", "fmt"])
def test_unknown_allowlist_no_tools(
    project: Path,
    cli_runner: CliRunner,
    command: str,
) -> None:
    """Report misspelled tools even when the allowlist excludes every plugin.

    Args:
        project: Isolated project config.
        cli_runner: Click runner.
        command: Execution verb.
    """
    project.write_text("execution: {enabled_tools: [ruf]}\ntools: {ruf: {timeout: 30}}")
    human = cli_runner.invoke(cli, [command, "."], catch_exceptions=False)
    assert_that(human.exit_code).is_zero()
    assert_that(human.output).contains("unknown tool 'ruf'", "did you mean 'ruff'")
    machine = cli_runner.invoke(
        cli,
        [command, ".", "--output-format", "json"],
        catch_exceptions=False,
    )
    report = json.loads(machine.stdout)
    assert_that(machine.exit_code).is_zero()
    assert_that(report["diagnostics"][0]).contains_entry(
        code="unknown_tool",
        suggestion="ruff",
    )


def test_semgrep_inherited_alias_conflict(project: Path) -> None:
    """Reject conflicting YAML while preserving TOML and valid YAML siblings.

    Args:
        project: Isolated project config.
    """
    project.with_name("pyproject.toml").write_text(
        "[tool.lintro.semgrep]\ntimeout_threshold = 5\n",
    )
    project.write_text("tools: {semgrep: {rule_timeout: 10, jobs: 2}}")
    template = tool_manager.get_tool("semgrep")
    before = template.options.copy()
    notes = tool_option_diagnostics(load_config())
    assert_that(notes).is_length(1)
    assert_that(notes[0]["location"]).is_equal_to("tools.semgrep.rule_timeout")
    assert_that(notes[0]["message"]).contains(
        "invalid value",
        "using the retained settings",
    )
    tool = _semgrep()
    argv = tool._build_check_command(["."])
    assert_that(argv[argv.index("--timeout") + 1]).is_equal_to("5")
    assert_that(argv[argv.index("--jobs") + 1]).is_equal_to("2")
    assert_that(template.options).is_equal_to(before)


@pytest.mark.parametrize("cwd_yaml", ["tools: {ruf: {timeout: 3}}", "tools: []"])
def test_explicit_toml_validation_context(
    project: Path,
    cli_runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    cwd_yaml: str,
) -> None:
    """Validate the requested TOML and its inherited options away from cwd.

    Args:
        project: Unrelated current project.
        cli_runner: Click runner.
        monkeypatch: Global configuration isolation.
        cwd_yaml: Unrelated YAML that must never be discovered.
    """
    project.write_text(cwd_yaml)
    project.with_name("pyproject.toml").write_text(
        "[tool.lintro.semgrep]\ntimeout_threshold = 10\n",
    )
    other = project.parent / "other"
    other.mkdir()
    target = other / "custom.toml"
    target.write_text("[tool.lintro.semgrep]\ntimeout_threshold = 5\n")
    user = project.with_name("user.yaml")
    user.write_text("tools: {semgrep: {rule_timeout: 10, jobs: 2}}")
    monkeypatch.setenv("LINTRO_GLOBAL_CONFIG", str(user))
    result = cli_runner.invoke(
        cli,
        ["config", "validate", "--path", str(target), "--json"],
        catch_exceptions=False,
    )
    assert_that(result.exit_code).described_as(result.output).is_zero()
    report = json.loads(result.stdout)
    assert_that(report["warnings"]).is_length(1)
    assert_that(report["warnings"][0]["location"]).is_equal_to(
        "tools.semgrep.rule_timeout",
    )
    assert_that(report["warnings"][0]["message"]).contains("invalid value", str(user))


@pytest.mark.parametrize("section", ["tool", "tool.lintro"])
def test_explicit_toml_requires_tables(project: Path, section: str) -> None:
    """Reject scalar TOML sections with a configuration error.

    Args:
        project: Isolated project path.
        section: Table replaced with a scalar.
    """
    target = project.with_name("custom.toml")
    target.write_text(f"{section} = false\n")
    with pytest.raises(ConfigurationError, match="must be a mapping"):
        load_config(config_path=target)


def test_cli_sibling_repairs_probe(project: Path) -> None:
    """Retain YAML timeout when CLI repairs an invalid TOML sibling.

    Args:
        project: Isolated project config.
    """
    project.with_name("pyproject.toml").write_text("[tool.lintro.semgrep]\njobs=-1\n")
    project.write_text("tools: {semgrep: {timeout: 123}}")
    notes = tool_option_diagnostics(load_config(), overrides={"semgrep": {"jobs": 3}})
    assert_that(notes).is_empty()
    tool = _semgrep(cli_jobs=3)
    assert_that(tool.options["timeout"]).is_equal_to(123)
    assert_that(tool.options["jobs"]).is_equal_to(3)


@pytest.mark.parametrize("command", ["chk", "fmt"])
def test_diagnostics_files_match_stdout(
    project: Path,
    cli_runner: CliRunner,
    command: str,
) -> None:
    """Replace stale output and JSON artifacts on a diagnostics-only run.

    Args:
        project: Isolated project config.
        cli_runner: Click runner.
        command: Execution verb.
    """
    project.write_text(
        "execution: {enabled_tools: [ruf], artifacts: [json]}\ntools: {ruf: {timeout: 30}}",
    )
    output = project.with_name("report.json")
    artifact = project.parent / ".lintro/artifacts/json/results.json"
    artifact.parent.mkdir(parents=True)
    for target in (output, artifact):
        target.write_text("stale")
    result = cli_runner.invoke(
        cli,
        [command, ".", "--output-format", "json", "--output", str(output)],
        catch_exceptions=False,
    )
    assert_that(result.exit_code).described_as(result.output).is_zero()
    report = json.loads(result.stdout)
    assert_that(report["diagnostics"]).is_not_empty()
    for target in (output, artifact):
        saved = json.loads(target.read_text())
        assert_that(saved["diagnostics"]).is_equal_to(report["diagnostics"])
        assert_that(saved["results"]).is_equal_to(report["results"])
        assert_that(saved["summary"]["total_issues"]).is_equal_to(
            report["summary"]["total_issues"],
        )


@pytest.mark.parametrize(
    "global_yaml",
    ["tools: {ruff: {auto_install: invalid}}", "{}"],
)
def test_global_schema_before_merge(
    project: Path,
    cli_runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    global_yaml: str,
) -> None:
    """Validate hidden global structure while keeping empty globals valid.

    Args:
        project: Isolated project config.
        cli_runner: Click runner.
        monkeypatch: Global config isolation.
        global_yaml: Global source content.
    """
    project.write_text("tools: {ruff: {auto_install: false, typo: 1}}")
    user = project.with_name("user.yaml")
    user.write_text(global_yaml)
    monkeypatch.setenv("LINTRO_GLOBAL_CONFIG", str(user))
    result = cli_runner.invoke(cli, ["config", "validate", "--json"])
    report = json.loads(result.stdout)
    if global_yaml == "{}":
        assert_that(result.exit_code).is_zero()
    else:
        with pytest.raises(ConfigurationError, match="auto_install") as error:
            load_config()
        assert_that(str(error.value)).contains(str(user))
        assert_that(result.exit_code).is_not_zero()
        assert_that(report["errors"][0]["message"]).contains("auto_install", str(user))
        assert_that(report["warnings"][0]["location"]).is_equal_to("tools.ruff.typo")


def test_explicit_yaml_project_context(project: Path, cli_runner: CliRunner) -> None:
    """Resolve inherited options and attribution beside the requested YAML.

    Args:
        project: Unrelated current project.
        cli_runner: Click runner.
    """
    project.write_text("tools: []")
    project.with_name("pyproject.toml").write_text(
        "[tool.lintro.semgrep]\ntimeout_threshold=10\n",
    )
    other = project.parent / "other"
    other.mkdir()
    target = other / "custom.yaml"
    target.write_text("tools: {semgrep: {rule_timeout: 10, timeout: 123}}")
    toml = other / "pyproject.toml"
    toml.write_text("[tool.lintro.semgrep]\ntimeout_threshold=5\ntimeout=40\n")
    result = cli_runner.invoke(
        cli,
        ["config", "validate", "--path", str(target), "--json"],
        catch_exceptions=False,
    )
    assert_that(result.exit_code).described_as(result.output).is_zero()
    warnings = json.loads(result.stdout)["warnings"]
    assert_that(warnings).is_length(2)
    assert_that(warnings[0]["message"]).contains("invalid value", str(target))
    assert_that(warnings[1]["message"]).contains(str(toml), str(target))


@pytest.mark.parametrize(
    ("content", "code", "location"),
    [
        (b"tool=false\n", "invalid_type", "tool"),
        (b"[tool]\nlintro=false\n", "invalid_type", "tool.lintro"),
        (b"[not-toml", "parse_error", None),
        (b"\xff", "parse_error", None),
        (None, "parse_error", None),
    ],
)
def test_explicit_yaml_invalid_companion(
    project: Path,
    cli_runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    content: bytes | None,
    code: str,
    location: str | None,
) -> None:
    """Report companion parse, read and shape failures in structured output.

    Args:
        project: Unrelated current project.
        cli_runner: Click runner.
        monkeypatch: Simulated unreadable companion.
        content: Companion bytes, or None for a read failure.
        code: Expected structured error code.
        location: Expected table location, or the companion path.
    """
    other = project.parent / "other"
    other.mkdir()
    target = other / "a.yaml"
    target.write_text("tools: {ruff: {timeout: 30}}")
    companion = other / "pyproject.toml"
    companion.write_bytes(content or b"[tool.lintro.ruff]\n")
    if content is None:
        original = Path.read_text

        def read_text(
            path: Path,
            encoding: str | None = None,
            errors: str | None = None,
        ) -> str:
            if path == companion:
                raise PermissionError("companion is unreadable")
            return original(path, encoding=encoding, errors=errors)

        monkeypatch.setattr(Path, "read_text", read_text)
    result = cli_runner.invoke(
        cli,
        ["config", "validate", "--path", str(target), "--json"],
        catch_exceptions=False,
    )
    assert_that(result.exit_code).described_as(result.output).is_equal_to(1)
    report = json.loads(result.stdout)
    assert_that(report["errors"]).is_length(1)
    error = report["errors"][0]
    assert_that(error["code"]).is_equal_to(code)
    assert_that(error["location"]).is_equal_to(location or str(companion))
    assert_that(error["message"]).contains(str(companion))
    assert_that(report["warnings"]).is_empty()

    with pytest.raises(ConfigurationError, match=str(companion)):
        load_config(config_path=target)


@pytest.mark.parametrize(
    "content",
    ["tool=false\n", "[tool.lintro.ruff]\ntimeout=40\n"],
)
def test_symlink_companion_source(
    project: Path,
    cli_runner: CliRunner,
    content: str,
) -> None:
    """Use the resolved YAML directory for companion validation.

    Args:
        project: Isolated project path.
        cli_runner: Click runner.
        content: Companion table content.
    """
    shared = project.parent / "shared"
    shared.mkdir()
    target = shared / "base.yaml"
    target.write_text("tools: {ruff: {timeout: 30}}")
    companion = shared / "pyproject.toml"
    companion.write_text(content)
    other = project.parent / "other"
    other.mkdir()
    link = other / "custom.yaml"
    link.symlink_to(target)
    result = cli_runner.invoke(
        cli,
        ["config", "validate", "--path", str(link), "--json"],
        catch_exceptions=False,
    )
    report = json.loads(result.stdout)
    if content.startswith("tool=false"):
        assert_that(result.exit_code).is_equal_to(1)
        assert_that(report["errors"][0]["message"]).contains(str(companion))
    else:
        assert_that(result.exit_code).is_zero()
        assert_that(report["warnings"][0]["message"]).contains(str(companion))


def test_global_only_ignores_companion(
    project: Path,
    cli_runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Do not adopt a TOML file beside the global source.

    Args:
        project: Isolated project path.
        cli_runner: Click runner.
        monkeypatch: Home and global source isolation.
    """
    home = project.parent / "home"
    home.mkdir()
    user = home / ".lintro-config.yaml"
    user.write_text("tools: {ruff: {timeout: 30}}")
    (home / "pyproject.toml").write_text("tool=false\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("LINTRO_GLOBAL_CONFIG", str(user))
    result = cli_runner.invoke(
        cli,
        ["config", "validate", "--json"],
        catch_exceptions=False,
    )
    assert_that(result.exit_code).described_as(result.output).is_zero()
    assert_that(json.loads(result.stdout)["errors"]).is_empty()


def test_grid_diagnostics_refresh_json_artifact(
    project: Path,
    cli_runner: CliRunner,
) -> None:
    """Refresh JSON artifacts without emitting a document on grid stdout.

    Args:
        project: Isolated project config.
        cli_runner: Click runner.
    """
    project.write_text(
        "execution: {enabled_tools: [ruf], artifacts: [json]}\ntools: {ruf: {timeout: 30}}",
    )
    artifact = project.parent / ".lintro/artifacts/json/results.json"
    artifact.parent.mkdir(parents=True)
    artifact.write_text("stale")
    result = cli_runner.invoke(
        cli,
        ["chk", ".", "--output-format", "grid"],
        catch_exceptions=False,
    )
    assert_that(result.exit_code).described_as(result.output).is_zero()
    report = json.loads(artifact.read_text())
    assert_that(report["diagnostics"]).is_not_empty()
    assert_that(report["results"]).is_empty()
    (
        assert_that(result.stdout)
        .does_not_contain('"diagnostics"')
        .does_not_contain('"results"')
    )


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("multiple", [False, True])
def test_yaml_siblings_repair_inherited_values(
    project: Path,
    reverse: bool,
    multiple: bool,
) -> None:
    """Repair inherited invalid values before probing any YAML sibling.

    Args:
        project: Isolated project config.
        reverse: Reverse the YAML declaration order.
        multiple: Repair several invalid inherited values together.
    """
    inherited = "jobs=-1\n" + ("rule_timeout=-1\n" if multiple else "")
    project.with_name("pyproject.toml").write_text(
        "[tool.lintro.semgrep]\n" + inherited,
    )
    entries = ["timeout: 123", "jobs: 2"]
    if multiple:
        entries.append("rule_timeout: 7")
    if reverse:
        entries.reverse()
    project.write_text("tools: {semgrep: {" + ", ".join(entries) + "}}")
    notes = tool_option_diagnostics(load_config())
    assert_that([n["code"] for n in notes]).contains_only("overridden_option")
    assert_that(len(notes)).is_equal_to(2 if multiple else 1)
    tool = _semgrep()
    assert_that(tool.options["timeout"]).is_equal_to(123)
    assert_that(tool.options["jobs"]).is_equal_to(2)
    if multiple:
        assert_that(tool.options["rule_timeout"]).is_equal_to(7)


@pytest.mark.parametrize("source", ["yaml", "toml", "global_only"])
@pytest.mark.parametrize("warning", ["execution: {max_worker: 4}", "executoin: {}"])
def test_global_non_tool_warnings(
    project: Path,
    cli_runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    warning: str,
) -> None:
    """Keep global schema warnings once alongside plugin diagnostics.

    Args:
        project: Isolated project config.
        cli_runner: Click runner.
        monkeypatch: Global source isolation.
        source: Project source format or absence.
        warning: Unknown global schema key.
    """
    user = project.with_name("user.yaml")
    user.write_text(warning + "\ntools: {ruff: {typo: 1}}")
    monkeypatch.setenv("LINTRO_GLOBAL_CONFIG", str(user))
    if source == "yaml":
        project.write_text("tools: {semgrep: {jobs: 2}}")
    elif source == "toml":
        project.with_name("pyproject.toml").write_text(
            "[tool.lintro.semgrep]\njobs=2\n",
        )
    result = cli_runner.invoke(cli, ["config", "validate", "--json"])
    assert_that(result.exit_code).described_as(result.output).is_zero()
    warnings = json.loads(result.stdout)["warnings"]
    assert_that(warnings).is_length(2)
    assert_that([w["location"] for w in warnings]).contains("tools.ruff.typo")
    for item in warnings:
        assert_that(item["message"]).contains(str(user))


def test_invalid_timeout_keeps_multiple_yaml_repairs(project: Path) -> None:
    """Reject only the invalid timeout while repairing both inherited values.

    Args:
        project: Isolated project config.
    """
    project.with_name("pyproject.toml").write_text(
        "[tool.lintro.semgrep]\njobs=-1\nrule_timeout=-1\n",
    )
    project.write_text(
        "tools: {semgrep: {jobs: 2, rule_timeout: 7, timeout: -1}}",
    )
    notes = tool_option_diagnostics(load_config())
    invalid = [note for note in notes if note["code"] == "invalid_type"]
    assert_that([note["location"] for note in invalid]).is_equal_to(
        ["tools.semgrep.timeout"],
    )
    tool = _semgrep()
    assert_that(tool.options["jobs"]).is_equal_to(2)
    assert_that(tool.options["rule_timeout"]).is_equal_to(7)
    assert_that(tool._get_effective_timeout()).is_equal_to(300)


def test_project_repair_preserves_global_timeout(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validate global settings with repairs supplied by project YAML.

    Args:
        project: Isolated project config.
        monkeypatch: Global source isolation.
    """
    user = project.with_name("user.yaml")
    user.write_text("tools: {semgrep: {timeout: 123}}")
    monkeypatch.setenv("LINTRO_GLOBAL_CONFIG", str(user))
    project.with_name("pyproject.toml").write_text(
        "[tool.lintro.semgrep]\njobs=-1\n",
    )
    project.write_text("tools: {semgrep: {jobs: 2}}")
    notes = tool_option_diagnostics(load_config())
    assert_that([note["code"] for note in notes]).is_equal_to(["overridden_option"])
    tool = _semgrep()
    assert_that(tool.options["jobs"]).is_equal_to(2)
    assert_that(tool._get_effective_timeout()).is_equal_to(123)


@pytest.mark.parametrize("reverse", [False, True])
def test_alias_conflict_keeps_multiple_repairs(reverse: bool) -> None:
    """Keep valid repairs when an unreplaced alias rejects another sibling.

    Args:
        reverse: Reverse the replacement declaration order.
    """
    effective = {"jobs": -1, "rule_timeout_threshold": -1, "timeout_threshold": 5}
    entries = [("jobs", 2), ("rule_timeout_threshold", 7), ("rule_timeout", 10)]
    if reverse:
        entries.reverse()
    notes = resolve_run_options(
        tool_manager.get_tool("semgrep"),
        dict(entries),
        effective,
    )
    assert_that(effective).is_equal_to(
        {"jobs": 2, "rule_timeout_threshold": 7, "timeout_threshold": 5},
    )
    invalid = [note["location"] for note in notes if note["code"] == "invalid_type"]
    assert_that(invalid).is_equal_to(["tools.semgrep.rule_timeout"])


@pytest.mark.parametrize("filename", ["pyproject.toml", "custom.toml"])
@pytest.mark.parametrize("name", ["ruff", "black"])
@pytest.mark.parametrize("cli_timeout", [None, 55])
@pytest.mark.parametrize("present", [False, True])
def test_explicit_toml_execution_snapshot(
    project: Path,
    filename: str,
    name: str,
    cli_timeout: int | None,
    present: bool,
) -> None:
    """Keep explicit TOML options isolated from cwd and subsequent file edits.

    Args:
        project: Isolated project path.
        filename: Explicit TOML filename.
        name: Tool to configure.
        cli_timeout: Optional highest-priority timeout.
        present: Whether the explicit source includes the selected tool.
    """
    project.with_name("pyproject.toml").write_text(
        f"[tool.lintro.{name}]\ntimeout=70\n",
    )
    other = project.parent / "other"
    other.mkdir()
    target = other / filename
    target.write_text(
        f"[tool.lintro.{name}]\ntimeout=40\n" if present else "[tool.lintro]\n",
    )
    template = tool_manager.get_tool(name).copy_for_execution()
    template.reset_options()
    default_timeout = template.options["timeout"]
    template.set_options(timeout=60)
    config = load_config(config_path=target)
    manager = UnifiedConfigManager()
    target.write_text("invalid TOML [")
    configured = configure_tool_for_execution(
        tool=template,
        tool_name=name,
        config_manager=manager,
        tool_option_dict={name: {"timeout": cli_timeout}} if cli_timeout else {},
        exclude=None,
        include_venv=False,
        incremental=False,
        action=Action.CHECK,
        selected_tools={name},
        lintro_config=config,
    )
    expected = 40 if present else default_timeout
    assert configured.options["timeout"] == (cli_timeout or expected)
    assert manager.get_tool_config(name).lintro_tool_config["timeout"] == 70
    config.tools[name] = config.get_tool_config(name)
    config.tools[name]._global_options = {"timeout": -1}
    findings = tool_option_diagnostics(config)
    assert len(findings) == 1
    assert findings[0]["location"] == f"tools.{name}.timeout"


@pytest.mark.parametrize("global_tier", [False, True])
@pytest.mark.parametrize("value", [10, -1])
def test_shadowed_yaml_checks_value_without_cli_conflict(
    global_tier: bool,
    value: int,
) -> None:
    """Validate shadowed values independently of effective CLI aliases.

    Args:
        global_tier: Whether the shadowed value belongs to the global tier.
        value: Valid or invalid source value.
    """
    effective: dict[str, object] = {}
    options = {"rule_timeout": value}
    findings = resolve_run_options(
        tool_manager.get_tool("semgrep"),
        {} if global_tier else options,
        effective,
        global_options=options if global_tier else {},
        cli={"rule_timeout": 5, "timeout_threshold": 5},
    )
    assert bool(findings) == (value == -1)
    assert effective == {}
    tool = tool_manager.get_tool("semgrep").copy_for_execution()
    tool.reset_options()
    tool.set_options(**effective, rule_timeout=5, timeout_threshold=5)
    assert tool.options["rule_timeout"] == 5


@pytest.mark.parametrize("project_value", [None, -1, 5])
def test_global_alias_conflict_only_skipped_for_valid_project(
    project_value: int | None,
) -> None:
    """Reject a conflicting global fallback when the project value is invalid.

    Args:
        project_value: Project replacement for the global timeout.
    """
    effective: dict[str, object] = {"timeout_threshold": 5}
    notes = resolve_run_options(
        tool_manager.get_tool("semgrep"),
        {"rule_timeout": project_value},
        effective,
        global_options={"rule_timeout": 10},
    )
    assert effective == (
        {"timeout_threshold": 5, "rule_timeout": 5}
        if project_value == 5
        else {"timeout_threshold": 5}
    )
    assert len(notes) == (0 if project_value == 5 else 2)


@pytest.mark.parametrize("key", ["line_length", "line-length"])
@pytest.mark.parametrize("tool_specific", [False, True])
@pytest.mark.parametrize("value", [100, "bad", True, -1])
def test_explicit_toml_line_length(
    project: Path,
    key: str,
    value: object,
    tool_specific: bool,
) -> None:
    """Use valid explicit line lengths without cwd fallback.

    Args:
        project: Isolated project path.
        key: Supported TOML spelling.
        value: Candidate line length.
        tool_specific: Whether the value belongs to the tool section.
    """
    project.with_name("pyproject.toml").write_text("[tool.ruff]\nline-length=120\n")
    manager = UnifiedConfigManager()
    tool = tool_manager.get_tool("black").copy_for_execution()
    tool.reset_options()
    default = tool.options.get("line_length")
    if tool_specific and not (type(value) is int and value > 0):
        with pytest.raises(ValueError, match="positive integer"):
            manager.apply_config_to_tool(tool, toml_options={"black": {key: value}})
        return
    manager.apply_config_to_tool(
        tool,
        toml_options={"black": {key: value}} if tool_specific else {key: value},
    )
    assert tool.options.get("line_length") == (
        100 if type(value) is int and value == 100 else default
    )


@pytest.mark.parametrize("yaml_present", [False, True])
@pytest.mark.parametrize("global_length", ["line_length=99\n", ""])
def test_automatic_toml_keeps_ruff_line_length(
    project: Path,
    global_length: str,
    yaml_present: bool,
) -> None:
    """Ordinary discovery keeps native Ruff line length fallback.

    Args:
        project: Isolated project path.
        global_length: Optional Lintro global setting.
        yaml_present: Discover YAML with a TOML companion.
    """
    project.with_name("pyproject.toml").write_text(
        f"[tool.lintro]\n{global_length}[tool.ruff]\nline-length=120\n",
    )
    if yaml_present:
        project.write_text("tools: {black: {enabled: true}}")
    config = load_config()
    if not yaml_present:
        assert config._toml_options is None
    tool = configure_tool_for_execution(
        tool=tool_manager.get_tool("black"),
        tool_name="black",
        config_manager=UnifiedConfigManager(),
        tool_option_dict={},
        exclude=None,
        include_venv=False,
        incremental=False,
        action=Action.CHECK,
        selected_tools={"black"},
        lintro_config=config,
    )
    assert tool.options["line_length"] == (99 if global_length else 120)


@pytest.mark.parametrize("ruff", [False, {"format": False}])
def test_explicit_toml_formatting_ignores_cwd(
    project: Path,
    ruff: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Resolve formatting using only mapping-safe explicit options.

    Args:
        project: Isolated project path.
        ruff: Explicit Ruff section or disabled flag.
        monkeypatch: Probe replacement.
    """
    from lintro.utils.execution import tool_configuration

    project.with_name("pyproject.toml").write_text(
        "[tool.lintro.ruff]\nformat=true\n",
    )
    target = project.with_name("explicit.toml")
    target.write_text("[tool.lintro]\n")
    config = load_config(config_path=target)
    config._toml_options = {"ruff": ruff}
    captured = {}

    def resolve(*args: object, **kwargs: object) -> None:
        captured.update(kwargs)

    monkeypatch.setattr(tool_configuration, "resolve_python_formatting", resolve)
    resolve_run_formatting(
        {"ruff", "black"},
        action=Action.CHECK,
        paths=[str(project.parent)],
        config_manager=UnifiedConfigManager(),
        lintro_config=config,
    )
    assert captured["ruff_options"] == (ruff if isinstance(ruff, dict) else {})


@pytest.mark.parametrize("change_cwd", [False, True])
def test_automatic_toml_diagnostics_use_snapshot(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    change_cwd: bool,
) -> None:
    """Keep automatic diagnostics independent of stale caches and cwd.

    Args:
        project: Isolated project path.
        monkeypatch: Environment and directory isolation.
        change_cwd: Whether to leave the loaded project.
    """
    from lintro.utils.config import load_lintro_tool_config

    global_file = project.parent / "global.yaml"
    global_file.write_text("tools:\n  ruff:\n    timeout: 20\n")
    monkeypatch.setenv("LINTRO_GLOBAL_CONFIG", str(global_file))
    toml = project.with_name("pyproject.toml")
    toml.write_text("[tool.lintro.ruff]\nline_length='bad'\n")
    assert load_lintro_tool_config("ruff")["line_length"] == "bad"
    toml.write_text("[tool.lintro.ruff]\ntimeout=40\n")
    config = load_config()
    toml.write_text("invalid TOML [")
    if change_cwd:
        other = project.parent / "other"
        other.mkdir()
        monkeypatch.chdir(other)
    assert tool_option_diagnostics(config) == []
    config.tools["ruff"]._global_options = {"timeout": -1}
    notes = tool_option_diagnostics(config)
    assert len(notes) == 1
    assert str(toml) in notes[0]["message"]


def test_explicit_toml_normalization_matches_validation(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Use valid global timeouts despite discarded explicit line lengths.

    Args:
        project: Isolated project path.
        monkeypatch: Global configuration isolation.
    """
    from lintro.config.config_validator import validate_config_file

    global_file = project.parent / "global.yaml"
    global_file.write_text("tools:\n  ruff:\n    timeout: 20\n")
    monkeypatch.setenv("LINTRO_GLOBAL_CONFIG", str(global_file))
    target = project.with_name("explicit.toml")
    target.write_text(
        "[tool.lintro]\nline_length=120\n[tool.lintro.ruff]\nline_length='bad'\n",
    )
    config = load_config(config_path=target)
    configured = configure_tool_for_execution(
        tool=tool_manager.get_tool("ruff"),
        tool_name="ruff",
        config_manager=UnifiedConfigManager(),
        tool_option_dict={},
        exclude=None,
        include_venv=False,
        incremental=False,
        action=Action.CHECK,
        selected_tools={"ruff"},
        lintro_config=config,
    )
    assert configured.options["timeout"] == 20
    assert tool_option_diagnostics(config) == []
    result = validate_config_file(target, check_options=tool_option_diagnostics)
    assert not result.errors
    assert not any(note.location == "tools.ruff.timeout" for note in result.warnings)


@pytest.mark.parametrize("tool_length", [None, 100])
def test_explicit_prettier_line_length(
    project: Path,
    tool_length: int | None,
) -> None:
    """Preserve Prettier overrides without injecting global line length.

    Args:
        project: Isolated project path.
        tool_length: Optional tool-specific override.
    """
    target = project.with_name("explicit.toml")
    target.write_text(
        "[tool.lintro]\nline_length=120\n[tool.lintro.prettier]\n"
        + (f"line_length={tool_length}\n" if tool_length else ""),
    )
    config = load_config(config_path=target)
    tool = tool_manager.get_tool("prettier").copy_for_execution()
    tool.reset_options()
    default = tool.options.get("line_length")
    manager = UnifiedConfigManager()
    assert not manager.get_tool_config("prettier").is_injectable
    manager.apply_config_to_tool(tool, toml_options=config._toml_options)
    assert tool.options.get("line_length") == (tool_length or default)


@pytest.mark.parametrize("companion", [False, True])
@pytest.mark.parametrize("symlink", [False, True])
@pytest.mark.parametrize("cli_timeout", [None, 55])
def test_yaml_execution_uses_resolved_companion(
    project: Path,
    companion: bool,
    symlink: bool,
    cli_timeout: int | None,
) -> None:
    """Keep execution and diagnostics on one immutable YAML companion snapshot.

    Args:
        project: Unrelated current project.
        companion: Whether the selected YAML has a companion.
        symlink: Select the YAML through a link in the current project.
        cli_timeout: Optional highest-priority timeout.
    """
    project.with_name("pyproject.toml").write_text(
        "[tool.lintro.ruff]\ntimeout=70\nformat=true\n",
    )
    other = project.parent.with_name(project.parent.name + "-other")
    other.mkdir()
    target = other / "custom.yaml"
    target.write_text("tools: {ruff: {enabled: true}}")
    toml = other / "pyproject.toml"
    if companion:
        toml.write_text("[tool.lintro.ruff]\ntimeout=40\nformat=false\n")
    selected = project if symlink else target
    if symlink:
        selected.symlink_to(target)
    template = tool_manager.get_tool("ruff").copy_for_execution()
    template.reset_options()
    default_timeout = template.options["timeout"]
    template.set_options(timeout=60)
    config = load_config(config_path=selected)
    manager = UnifiedConfigManager()
    toml.write_text("[invalid TOML")
    configured = configure_tool_for_execution(
        tool=template,
        tool_name="ruff",
        config_manager=manager,
        tool_option_dict={"ruff": {"timeout": cli_timeout}} if cli_timeout else {},
        exclude=None,
        include_venv=False,
        incremental=False,
        action=Action.CHECK,
        selected_tools={"ruff"},
        lintro_config=config,
    )
    assert configured.options["timeout"] == (
        cli_timeout or (40 if companion else default_timeout)
    )
    config.tools["ruff"]._plugin_options = {"timeout": 30}
    findings = tool_option_diagnostics(config)
    assert bool(findings) == companion
    if companion:
        assert str(toml) in findings[0]["message"]
    decision = resolve_run_formatting(
        {"ruff", "black"},
        action=Action.CHECK,
        paths=[str(other)],
        config_manager=manager,
        lintro_config=config,
    )
    assert decision is not None
    assert decision.ruff_format is False


@pytest.mark.parametrize("native_toml", [False, True])
@pytest.mark.parametrize("allow_fallback", [False, True])
def test_ancestor_yaml_preserves_invocation_settings(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    native_toml: bool,
    allow_fallback: bool,
) -> None:
    """Keep nested native and Lintro settings when YAML comes from an ancestor.

    Args:
        project: Root YAML path.
        monkeypatch: Invocation directory isolation.
        native_toml: Use native TOML or a standalone yamllint configuration.
        allow_fallback: Structural TOML fallback does not disable plugin options.
    """
    project.write_text("tools: {black: {enabled: true}, semgrep: {enabled: true}}")
    nested = project.parent / "services" / "api"
    nested.mkdir(parents=True)
    if native_toml:
        (nested / "pyproject.toml").write_text(
            "[tool.ruff]\nline-length=115\n"
            "[tool.lintro.semgrep]\njobs=4\n"
            "[tool.lintro.black]\ntimeout=77\n",
        )
    else:
        (nested / ".yamllint").write_text("rules: {line-length: {max: 111}}")
    monkeypatch.chdir(nested)
    clear_pyproject_cache()
    config = load_config(allow_pyproject_fallback=allow_fallback)
    assert config._toml_path == (
        str(nested / "pyproject.toml") if native_toml else None
    )
    assert Path.cwd() == nested
    assert config.config_path == str(project)
    for name in (("black", "semgrep") if native_toml else ("yamllint",)):
        configured = configure_tool_for_execution(
            tool=tool_manager.get_tool(name),
            tool_name=name,
            config_manager=UnifiedConfigManager(),
            tool_option_dict={},
            exclude=None,
            include_venv=False,
            incremental=False,
            action=Action.CHECK,
            selected_tools={name},
            lintro_config=config,
        )
        if name == "black":
            assert configured.options["line_length"] == 115
            assert configured.options["timeout"] == 77
        elif name == "yamllint":
            assert configured.options["line_length"] == 111
        else:
            assert configured.options["jobs"] == 4
    assert tool_option_diagnostics(config) == []


@pytest.mark.parametrize("project_unknown", [None, False, True])
def test_unknown_tool_sources_include_empty_mappings(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    project_unknown: bool | None,
) -> None:
    """Attribute misspellings to every declaring tier, even empty mappings.

    Args:
        project: Optional project YAML.
        monkeypatch: Global source isolation.
        project_unknown: Whether a project exists and also declares the typo.
    """
    global_file = project.parent / "global.yaml"
    global_file.write_text("tools: {ruf: {}}")
    monkeypatch.setenv("LINTRO_GLOBAL_CONFIG", str(global_file))
    if project_unknown is not None:
        project.write_text("tools: {ruf: {}}" if project_unknown else "output: {}")
    findings = tool_option_diagnostics(load_config())
    paths = [global_file, project] if project_unknown else [global_file]
    assert [item["message"] for item in findings] == [
        f"unknown tool 'ruf' ({path})" for path in paths
    ]


def test_explicit_global_is_loaded_once(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: CliRunner,
) -> None:
    """An explicit global path retains its tier and ignores project fallback.

    Args:
        project: Unrelated project YAML.
        monkeypatch: Global source isolation.
        cli_runner: CLI validation runner.
    """
    home = project.parent / "home"
    home.mkdir()
    global_file = home / "global.yaml"
    global_file.write_text("tools: {ruf: {}, ruff: {unknown_option: 20, timeout: 30}}")
    (home / "pyproject.toml").write_text("tool=false")
    project.write_text("tools: {ruff: {timeout: 99}}")
    monkeypatch.setenv("LINTRO_GLOBAL_CONFIG", str(global_file))
    config = load_config(global_file)
    assert config.config_path is None
    assert config._toml_path is None
    assert config._toml_options == {}
    assert config.tools["ruff"].global_options["timeout"] == 30
    assert config.tools["ruff"].plugin_options == {}
    result = cli_runner.invoke(
        cli,
        ["config", "validate", "--path", str(global_file), "--json"],
        catch_exceptions=False,
    )
    report = json.loads(result.stdout)
    assert report["errors"] == []
    assert len(report["warnings"]) == 2
    assert all(str(global_file) in item["message"] for item in report["warnings"])


def test_invalid_auto_toml_does_not_blame_global(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: CliRunner,
) -> None:
    """Retain the TOML error when the global tier contains valid run options.

    Args:
        project: Project directory without YAML.
        monkeypatch: Global source isolation.
        cli_runner: CLI validation runner.
    """
    global_file = project.parent / "global.yaml"
    global_file.write_text("tools: {ruff: {timeout: 20}}")
    monkeypatch.setenv("LINTRO_GLOBAL_CONFIG", str(global_file))
    toml = project.with_name("pyproject.toml")
    toml.write_text("[tool.lintro]\nline_length='bad'\n")
    result = cli_runner.invoke(cli, ["config", "validate", "--json"])
    report = json.loads(result.stdout)
    assert result.exit_code == 1
    assert any("line_length" in item["message"] for item in report["errors"])
    assert all(str(global_file) not in item["message"] for item in report["errors"])


def test_invalid_auto_tool_line_length_keeps_global_timeout(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: CliRunner,
) -> None:
    """Normalize malformed automatic per-tool lengths like explicit TOML.

    Args:
        project: Isolated project path.
        monkeypatch: Global configuration isolation.
        cli_runner: CLI validation runner.
    """
    global_file = project.parent / "global.yaml"
    global_file.write_text("tools: {ruff: {timeout: 20}}")
    monkeypatch.setenv("LINTRO_GLOBAL_CONFIG", str(global_file))
    toml = project.with_name("pyproject.toml")
    toml.write_text(
        "[tool.lintro.ruff]\nline_length='bad'\n[tool.ruff]\nline-length=120\n",
    )
    result = cli_runner.invoke(cli, ["config", "validate", "--json"])
    report = json.loads(result.stdout)
    assert result.exit_code == 0
    assert report["valid"] is True
    assert report["errors"] == []
    assert report["warnings"] == []
    configured = configure_tool_for_execution(
        tool=tool_manager.get_tool("ruff"),
        tool_name="ruff",
        config_manager=UnifiedConfigManager(),
        tool_option_dict={},
        exclude=None,
        include_venv=False,
        incremental=False,
        action=Action.CHECK,
        selected_tools={"ruff"},
        lintro_config=load_config(),
    )
    assert configured.options["timeout"] == 20
    assert configured.options["line_length"] == 120


@pytest.mark.parametrize("value", ["'bad'", "0", "-5", "true", "false"])
@pytest.mark.parametrize("companion", [False, True])
def test_invalid_automatic_width_keeps_native_and_global_timeout(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    value: str,
    companion: bool,
) -> None:
    """Keep a native width without attributing invalid TOML to YAML.

    Args:
        project: Isolated project path.
        monkeypatch: Global configuration isolation.
        value: Invalid TOML width.
        companion: Whether a YAML project has a TOML companion.
    """
    global_file = project.parent / "global.yaml"
    global_file.write_text("tools:\n  ruff:\n    timeout: 20\n")
    monkeypatch.setenv("LINTRO_GLOBAL_CONFIG", str(global_file))
    if companion:
        project.write_text("tools:\n  ruff:\n    enabled: true\n")
    project.with_name("pyproject.toml").write_text(
        f"[tool.lintro.ruff]\nline_length={value}\n[tool.ruff]\nline-length=120\n",
    )
    config = load_config()
    tool = tool_manager.get_tool("ruff").copy_for_execution()
    UnifiedConfigManager().apply_config_to_tool(
        tool,
        toml_options=(
            config._toml_options if companion else config._discovered_toml_options
        ),
        native_line_length=True,
        global_options=config.get_tool_config("ruff").global_options,
    )
    assert tool.options["timeout"] == 20
    assert tool.options["line_length"] == 120
    assert tool_option_diagnostics(config) == []


@pytest.mark.parametrize(
    "yaml_name,toml_name",
    [("pip-audit", "pip_audit"), ("pip_audit", "pip-audit")],
)
@pytest.mark.parametrize("selected", [None, "pip_audit", "pip-audit", "ruff"])
@pytest.mark.parametrize("cli", [False, True, "both"])
def test_tool_alias_diagnostics_and_execution(
    project: Path,
    yaml_name: str,
    toml_name: str,
    selected: str | None,
    cli: bool | str,
) -> None:
    """Use either tool spelling for selection, TOML and CLI options.

    Args:
        project: Isolated project path.
        yaml_name: YAML spelling.
        toml_name: Opposite TOML and CLI spelling.
        selected: Optional diagnostic filter.
        cli: Whether CLI supersedes both files.
    """
    project.write_text(f"tools:\n  {yaml_name}:\n    unknown_key: 1\n    timeout: 95\n")
    project.with_name("pyproject.toml").write_text(
        f"[tool.lintro.{toml_name}]\ntimeout=40\n",
    )
    config = load_config(config_path=project)
    overrides: dict[str, dict[str, object]] = (
        {toml_name: {"timeout": 55}} if cli else {}
    )
    if cli == "both":
        overrides = {"pip_audit": {"timeout": 55}, "pip-audit": {"timeout": 60}}
    notes = tool_option_diagnostics(
        config,
        selected=[selected] if selected else None,
        overrides=overrides,
    )
    assert len(notes) == (0 if selected == "ruff" else 1 if cli else 2)
    assert all(str(project) in note["message"] for note in notes)
    tool = configure_tool_for_execution(
        tool=tool_manager.get_tool("pip-audit"),
        tool_name="pip-audit",
        config_manager=UnifiedConfigManager(),
        tool_option_dict=overrides,
        exclude=None,
        include_venv=False,
        incremental=False,
        action=Action.CHECK,
        selected_tools={"pip-audit"},
        lintro_config=config,
    )
    assert tool.options["timeout"] == (55 if cli else 95)


def test_cli_fallback_does_not_claim_invalid_toml(project: Path) -> None:
    """Attribute the retained timeout to CLI when both files are invalid.

    Args:
        project: Isolated project path.
    """
    project.write_text("tools:\n  pip-audit:\n    timeout: -1\n")
    project.with_name("pyproject.toml").write_text(
        "[tool.lintro.pip_audit]\ntimeout=-2\n",
    )
    config = load_config(config_path=project)
    notes = tool_option_diagnostics(config, overrides={"pip_audit": {"timeout": 55}})
    assert len(notes) == 1
    assert "using the command-line override" in notes[0]["message"]
    assert str(project) in notes[0]["message"]
