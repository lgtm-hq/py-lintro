"""Unit tests for Semgrep plugin options."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

from lintro.tools.semgrep.definition import (
    SEMGREP_DEFAULT_CONFIG,
    SEMGREP_DEFAULT_TIMEOUT,
    SemgrepPlugin,
)

# =============================================================================
# Tests for SemgrepPlugin default options
# =============================================================================


@pytest.mark.parametrize(
    ("option_name", "expected_value"),
    [
        ("timeout", SEMGREP_DEFAULT_TIMEOUT),
        ("config", SEMGREP_DEFAULT_CONFIG),
        ("exclude", None),
        ("include", None),
        ("severity", None),
        ("timeout_threshold", None),
        ("rule_timeout", None),
        ("rule_timeout_threshold", None),
        ("exclude_rule", None),
        ("max_target_bytes", None),
        ("metrics", None),
        ("incomplete", "fail"),
        ("jobs", None),
        ("verbose", False),
        ("quiet", False),
    ],
    ids=[
        "timeout_equals_default",
        "config_equals_auto",
        "exclude_is_none",
        "include_is_none",
        "severity_is_none",
        "timeout_threshold_is_none",
        "rule_timeout_is_none",
        "rule_timeout_threshold_is_none",
        "exclude_rule_is_none",
        "max_target_bytes_is_none",
        "metrics_is_none",
        "incomplete_is_fail",
        "jobs_is_none",
        "verbose_is_false",
        "quiet_is_false",
    ],
)
def test_default_options_values(
    semgrep_plugin: SemgrepPlugin,
    option_name: str,
    expected_value: object,
) -> None:
    """Default options have correct values.

    Args:
        semgrep_plugin: The SemgrepPlugin instance to test.
        option_name: The name of the option to check.
        expected_value: The expected value for the option.
    """
    assert_that(
        semgrep_plugin.definition.default_options[option_name],
    ).is_equal_to(expected_value)


# =============================================================================
# Tests for SemgrepPlugin.set_options method - valid options
# =============================================================================


@pytest.mark.parametrize(
    ("option_name", "option_value"),
    [
        ("config", "auto"),
        ("config", "p/python"),
        ("config", "p/javascript"),
        ("config", "/path/to/rules.yaml"),
        ("exclude", ["test_*.py", "vendor/*"]),
        ("include", ["src/*.py", "lib/*.py"]),
        ("severity", "INFO"),
        ("severity", "WARNING"),
        ("severity", "ERROR"),
        ("jobs", 4),
        ("jobs", 1),
        ("rule_timeout", 30),
        ("rule_timeout", 0),
        ("rule_timeout_threshold", 3),
        ("rule_timeout_threshold", 0),
        ("exclude_rule", ["rule.one", "rule.two"]),
        ("max_target_bytes", 0),
        ("max_target_bytes", 2000000),
        ("max_target_bytes", "1.5MB"),
        ("max_target_bytes", "512KiB"),
        ("metrics", "on"),
        ("metrics", "off"),
        ("verbose", True),
        ("quiet", True),
    ],
    ids=[
        "config_auto",
        "config_python_ruleset",
        "config_javascript_ruleset",
        "config_custom_path",
        "exclude_patterns",
        "include_patterns",
        "severity_info",
        "severity_warning",
        "severity_error",
        "jobs_4",
        "jobs_1",
        "rule_timeout_30",
        "rule_timeout_0",
        "rule_timeout_threshold_3",
        "rule_timeout_threshold_0",
        "exclude_rule_list",
        "max_target_bytes_0",
        "max_target_bytes_int",
        "max_target_bytes_decimal_unit",
        "max_target_bytes_binary_unit",
        "metrics_on",
        "metrics_off",
        "verbose_true",
        "quiet_true",
    ],
)
def test_set_options_valid(
    semgrep_plugin: SemgrepPlugin,
    option_name: str,
    option_value: object,
) -> None:
    """Set valid options correctly.

    Args:
        semgrep_plugin: The SemgrepPlugin instance to test.
        option_name: The name of the option to set.
        option_value: The value to set for the option.
    """
    semgrep_plugin.set_options(**{option_name: option_value})  # type: ignore[arg-type]

    # Severity is normalized to uppercase
    expected: object
    if option_name == "severity" and isinstance(option_value, str):
        expected = option_value.upper()
    else:
        expected = option_value

    assert_that(semgrep_plugin.options.get(option_name)).is_equal_to(expected)


def test_set_options_severity_lowercase(semgrep_plugin: SemgrepPlugin) -> None:
    """Set severity option with lowercase value normalizes to uppercase.

    Args:
        semgrep_plugin: The SemgrepPlugin instance to test.
    """
    semgrep_plugin.set_options(severity="info")
    assert_that(semgrep_plugin.options.get("severity")).is_equal_to("INFO")


# =============================================================================
# Tests for SemgrepPlugin.set_options method - invalid types
# =============================================================================


@pytest.mark.parametrize(
    ("option_name", "invalid_value", "error_match"),
    [
        ("severity", "CRITICAL", "Invalid Semgrep severity"),
        ("severity", "invalid", "Invalid Semgrep severity"),
        ("jobs", 0, "jobs must be a positive integer"),
        ("jobs", -1, "jobs must be a positive integer"),
        ("jobs", "four", "jobs must be a positive integer"),
        ("timeout_threshold", -1, "timeout_threshold must be a non-negative integer"),
        (
            "timeout_threshold",
            "slow",
            "timeout_threshold must be a non-negative integer",
        ),
        ("rule_timeout", -1, "rule_timeout must be a non-negative integer"),
        ("rule_timeout", 2.5, "rule_timeout must be a non-negative integer"),
        ("rule_timeout", True, "rule_timeout must be a non-negative integer"),
        (
            "rule_timeout_threshold",
            -1,
            "rule_timeout_threshold must be a non-negative integer",
        ),
        ("exclude_rule", 5, "exclude_rule must be a string or list"),
        ("exclude_rule", ["ok", " "], "exclude_rule entries must be non-empty"),
        ("max_target_bytes", 1.5, "max_target_bytes must be an integer or a size"),
        ("max_target_bytes", True, "max_target_bytes must be an integer or a size"),
        ("max_target_bytes", ["1MB"], "max_target_bytes must be an integer or a"),
        ("max_target_bytes", "  ", "max_target_bytes must not be empty"),
        ("metrics", "maybe", "metrics must be one of: auto, on, off"),
        ("metrics", 1, "metrics must be one of: auto, on, off"),
        ("exclude", "*.py", "exclude must be a list"),
        ("include", "*.py", "include must be a list"),
        ("config", 123, "config must be a string"),
    ],
    ids=[
        "invalid_severity_critical",
        "invalid_severity_unknown",
        "invalid_jobs_zero",
        "invalid_jobs_negative",
        "invalid_jobs_type",
        "invalid_timeout_threshold_negative",
        "invalid_timeout_threshold_type",
        "invalid_rule_timeout_negative",
        "invalid_rule_timeout_float",
        "invalid_rule_timeout_bool",
        "invalid_rule_timeout_threshold_negative",
        "invalid_exclude_rule_type",
        "invalid_exclude_rule_blank",
        "invalid_max_target_bytes_float",
        "invalid_max_target_bytes_bool",
        "invalid_max_target_bytes_list",
        "invalid_max_target_bytes_blank",
        "invalid_metrics_value",
        "invalid_metrics_type",
        "invalid_exclude_type",
        "invalid_include_type",
        "invalid_config_type",
    ],
)
def test_set_options_invalid_type(
    semgrep_plugin: SemgrepPlugin,
    option_name: str,
    invalid_value: object,
    error_match: str,
) -> None:
    """Raise ValueError for invalid option types.

    Args:
        semgrep_plugin: The SemgrepPlugin instance to test.
        option_name: The name of the option being tested.
        invalid_value: An invalid value for the option.
        error_match: Pattern expected in the error message.
    """
    with pytest.raises(ValueError, match=error_match):
        semgrep_plugin.set_options(**{option_name: invalid_value})  # type: ignore[arg-type]


# =============================================================================
# Tests for SemgrepPlugin._build_check_command method
# =============================================================================


def test_build_check_command_basic(semgrep_plugin: SemgrepPlugin) -> None:
    """Build basic command with default options.

    Args:
        semgrep_plugin: The SemgrepPlugin instance to test.
    """
    cmd = semgrep_plugin._build_check_command(files=["src/"])

    assert_that(cmd).contains("semgrep")
    assert_that(cmd).contains("scan")
    assert_that(cmd).contains("--json")
    assert_that(cmd).contains("--config")
    # Default config is "auto"
    config_idx = cmd.index("--config")
    assert_that(cmd[config_idx + 1]).is_equal_to("auto")
    assert_that(cmd).contains("src/")


def test_build_check_command_with_config(semgrep_plugin: SemgrepPlugin) -> None:
    """Build command with custom config option.

    Args:
        semgrep_plugin: The SemgrepPlugin instance to test.
    """
    semgrep_plugin.set_options(config="p/python")
    cmd = semgrep_plugin._build_check_command(files=["app.py"])

    assert_that(cmd).contains("--config")
    config_idx = cmd.index("--config")
    assert_that(cmd[config_idx + 1]).is_equal_to("p/python")


def test_build_check_command_with_exclude(semgrep_plugin: SemgrepPlugin) -> None:
    """Build command with exclude patterns.

    Args:
        semgrep_plugin: The SemgrepPlugin instance to test.
    """
    semgrep_plugin.set_options(exclude=["tests/*", "vendor/*"])
    cmd = semgrep_plugin._build_check_command(files=["src/"])

    # Each exclude pattern should have its own --exclude flag
    exclude_indices = [i for i, x in enumerate(cmd) if x == "--exclude"]
    assert_that(exclude_indices).is_length(2)
    assert_that(cmd[exclude_indices[0] + 1]).is_equal_to("tests/*")
    assert_that(cmd[exclude_indices[1] + 1]).is_equal_to("vendor/*")


def test_build_check_command_with_include(semgrep_plugin: SemgrepPlugin) -> None:
    """Build command with include patterns.

    Args:
        semgrep_plugin: The SemgrepPlugin instance to test.
    """
    semgrep_plugin.set_options(include=["*.py", "*.js"])
    cmd = semgrep_plugin._build_check_command(files=["src/"])

    # Each include pattern should have its own --include flag
    include_indices = [i for i, x in enumerate(cmd) if x == "--include"]
    assert_that(include_indices).is_length(2)
    assert_that(cmd[include_indices[0] + 1]).is_equal_to("*.py")
    assert_that(cmd[include_indices[1] + 1]).is_equal_to("*.js")


def test_build_check_command_with_severity(semgrep_plugin: SemgrepPlugin) -> None:
    """Build command with severity filter.

    Args:
        semgrep_plugin: The SemgrepPlugin instance to test.
    """
    semgrep_plugin.set_options(severity="ERROR")
    cmd = semgrep_plugin._build_check_command(files=["src/"])

    assert_that(cmd).contains("--severity")
    severity_idx = cmd.index("--severity")
    assert_that(cmd[severity_idx + 1]).is_equal_to("ERROR")


def test_build_check_command_with_jobs(semgrep_plugin: SemgrepPlugin) -> None:
    """Build command with jobs option.

    Args:
        semgrep_plugin: The SemgrepPlugin instance to test.
    """
    semgrep_plugin.set_options(jobs=4)
    cmd = semgrep_plugin._build_check_command(files=["src/"])

    assert_that(cmd).contains("--jobs")
    jobs_idx = cmd.index("--jobs")
    assert_that(cmd[jobs_idx + 1]).is_equal_to("4")


@pytest.mark.parametrize(
    ("options", "expected_flags"),
    [
        ({"rule_timeout": 30}, ["--timeout", "30"]),
        ({"rule_timeout": 0}, ["--timeout", "0"]),
        ({"rule_timeout_threshold": 4}, ["--timeout-threshold", "4"]),
        ({"rule_timeout_threshold": 0}, ["--timeout-threshold", "0"]),
        (
            {"exclude_rule": ["rule.one", "rule.two"]},
            ["--exclude-rule", "rule.one", "--exclude-rule", "rule.two"],
        ),
        ({"exclude_rule": "rule.only"}, ["--exclude-rule", "rule.only"]),
        ({"max_target_bytes": " 1.5MB "}, ["--max-target-bytes=1.5MB"]),
        ({"max_target_bytes": 0}, ["--max-target-bytes=0"]),
        ({"max_target_bytes": "1_000"}, ["--max-target-bytes=1_000"]),
        ({"max_target_bytes": "+100"}, ["--max-target-bytes=+100"]),
        ({"max_target_bytes": -1}, ["--max-target-bytes=-1"]),
        ({"metrics": "ON"}, ["--metrics", "on"]),
        ({"metrics": True}, ["--metrics", "on"]),
        ({"config": "p/python", "metrics": False}, ["--metrics", "off"]),
        (
            {"config": "p/python", "metrics": "off"},
            ["--metrics", "off"],
        ),
    ],
    ids=[
        "rule_timeout",
        "rule_timeout_zero",
        "rule_timeout_threshold",
        "rule_timeout_threshold_zero",
        "exclude_rule_repeated",
        "exclude_rule_single_string",
        "max_target_bytes_suffix",
        "max_target_bytes_zero",
        "max_target_bytes_underscore_passes_through",
        "max_target_bytes_plus_sign_passes_through",
        "max_target_bytes_negative_passes_through",
        "metrics_lowercased",
        "metrics_yaml_true_is_on",
        "metrics_yaml_false_is_off",
        "metrics_off_with_named_ruleset",
    ],
)
def test_build_check_command_native_flags(
    semgrep_plugin: SemgrepPlugin,
    options: dict[str, Any],
    expected_flags: list[str],
) -> None:
    """Pass each native Semgrep option through as its own flag.

    Args:
        semgrep_plugin: The SemgrepPlugin instance to test.
        options: Options to set.
        expected_flags: Flag arguments expected, in order, in the command.
    """
    semgrep_plugin.set_options(**options)
    cmd = semgrep_plugin._build_check_command(files=["src/"])

    start = cmd.index(expected_flags[0])
    assert_that(cmd[start : start + len(expected_flags)]).is_equal_to(
        expected_flags,
    )


def test_build_check_command_leaves_semgrep_defaults_unset(
    semgrep_plugin: SemgrepPlugin,
) -> None:
    """Omit the native flags when unset, so Semgrep and SEMGREP_TIMEOUT decide.

    Args:
        semgrep_plugin: The SemgrepPlugin instance to test.
    """
    cmd = semgrep_plugin._build_check_command(files=["src/"])

    for flag in (
        "--timeout",
        "--timeout-threshold",
        "--exclude-rule",
        "--max-target-bytes",
        "--metrics",
    ):
        assert_that([arg for arg in cmd if arg.split("=")[0] == flag]).is_empty()


def test_timeout_threshold_alias_warns_and_sets_rule_timeout(
    semgrep_plugin: SemgrepPlugin,
) -> None:
    """The deprecated alias keeps setting --timeout and warns about it.

    Args:
        semgrep_plugin: The SemgrepPlugin instance to test.
    """
    with pytest.warns(DeprecationWarning, match="use rule_timeout instead"):
        semgrep_plugin.set_options(timeout_threshold=30)
    cmd = semgrep_plugin._build_check_command(files=["src/"])

    assert_that(cmd[cmd.index("--timeout") + 1]).is_equal_to("30")
    assert_that(cmd).does_not_contain("--timeout-threshold")


def test_timeout_threshold_alias_agreeing_with_rule_timeout_is_accepted(
    semgrep_plugin: SemgrepPlugin,
) -> None:
    """Setting the alias and rule_timeout to one value passes it once.

    Args:
        semgrep_plugin: The SemgrepPlugin instance to test.
    """
    with pytest.warns(DeprecationWarning):
        semgrep_plugin.set_options(timeout_threshold=12, rule_timeout=12)
    cmd = semgrep_plugin._build_check_command(files=["src/"])

    assert_that(cmd.count("--timeout")).is_equal_to(1)
    assert_that(cmd[cmd.index("--timeout") + 1]).is_equal_to("12")


@pytest.mark.parametrize(
    "calls",
    [
        [{"timeout_threshold": 10, "rule_timeout": 20}],
        [{"timeout_threshold": 10}, {"rule_timeout": 20}],
        [{"rule_timeout": 20}, {"timeout_threshold": 10}],
    ],
    ids=["same_call", "alias_first", "rule_timeout_first"],
)
def test_timeout_threshold_alias_conflict_is_rejected(
    semgrep_plugin: SemgrepPlugin,
    calls: list[dict[str, Any]],
) -> None:
    """Reject a run whose alias and rule_timeout disagree, in any order.

    Args:
        semgrep_plugin: The SemgrepPlugin instance to test.
        calls: Successive ``set_options`` keyword sets; the last one conflicts.
    """
    with pytest.warns(DeprecationWarning):
        for kwargs in calls[:-1]:
            semgrep_plugin.set_options(**kwargs)
        with pytest.raises(ValueError, match="timeout_threshold .* disagree"):
            semgrep_plugin.set_options(**calls[-1])


@pytest.mark.parametrize(
    "options",
    [
        {"metrics": "off"},
        {"metrics": "off", "config": "auto"},
        {"metrics": "OFF"},
    ],
    ids=["implicit_default_auto", "explicit_auto", "uppercase_metrics_implicit_auto"],
)
def test_metrics_off_with_auto_config_is_rejected(
    semgrep_plugin: SemgrepPlugin,
    options: dict[str, Any],
) -> None:
    """Name the conflict before Semgrep aborts on metrics off with auto.

    Args:
        semgrep_plugin: The SemgrepPlugin instance to test.
        options: Options selecting ``auto`` rules with metrics off.
    """
    semgrep_plugin.set_options(**options)

    with pytest.raises(ValueError, match="metrics=off cannot be combined"):
        semgrep_plugin._build_check_command(files=["src/"])


def test_metrics_off_with_pack_replacing_implicit_auto_is_allowed(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
) -> None:
    """A rule pack replaces implicit auto, so metrics may be off.

    Args:
        semgrep_plugin: The SemgrepPlugin instance to test.
        tmp_path: Empty scan project root without native configuration.
    """
    semgrep_plugin.set_options(metrics="off", rule_packs=["python/none-coercion"])
    cmd = semgrep_plugin._build_check_command(files=["src/"], cwd=str(tmp_path))

    assert_that(cmd).does_not_contain("auto")
    assert_that(cmd[cmd.index("--metrics") + 1]).is_equal_to("off")


def test_build_check_command_with_verbose(semgrep_plugin: SemgrepPlugin) -> None:
    """Build command with verbose flag.

    Args:
        semgrep_plugin: The SemgrepPlugin instance to test.
    """
    semgrep_plugin.set_options(verbose=True)
    cmd = semgrep_plugin._build_check_command(files=["src/"])

    assert_that(cmd).contains("--verbose")


def test_build_check_command_with_quiet(semgrep_plugin: SemgrepPlugin) -> None:
    """Build command with quiet flag.

    Args:
        semgrep_plugin: The SemgrepPlugin instance to test.
    """
    semgrep_plugin.set_options(quiet=True)
    cmd = semgrep_plugin._build_check_command(files=["src/"])

    assert_that(cmd).contains("--quiet")


def test_build_check_command_with_all_options(semgrep_plugin: SemgrepPlugin) -> None:
    """Build command with all options set.

    Args:
        semgrep_plugin: The SemgrepPlugin instance to test.
    """
    semgrep_plugin.set_options(
        config="p/security-audit",
        exclude=["tests/*"],
        include=["*.py"],
        severity="WARNING",
        rule_timeout=60,
        rule_timeout_threshold=2,
        exclude_rule=["rule.one"],
        max_target_bytes="2MB",
        metrics="off",
        jobs=8,
        verbose=True,
    )
    cmd = semgrep_plugin._build_check_command(files=["src/", "lib/"])

    assert_that(cmd).contains("--config")
    assert_that(cmd).contains("--exclude")
    assert_that(cmd).contains("--include")
    assert_that(cmd).contains("--severity")
    assert_that(cmd).contains("--timeout")
    assert_that(cmd).contains("--timeout-threshold")
    assert_that(cmd).contains("--exclude-rule")
    assert_that(cmd).contains("--max-target-bytes=2MB")
    assert_that(cmd).contains("--metrics")
    assert_that(cmd).contains("--jobs")
    assert_that(cmd).contains("--verbose")
    assert_that(cmd).contains("src/")
    assert_that(cmd).contains("lib/")
