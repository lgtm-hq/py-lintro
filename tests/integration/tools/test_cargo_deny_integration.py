"""Integration tests for cargo-deny tool definition.

These tests require cargo-deny and cargo to be installed and available in PATH.
They verify the CargoDenyPlugin definition, check command, and set_options method.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from assertpy import assert_that

from tests.integration._tools import require_tool

if TYPE_CHECKING:
    from lintro.plugins.base import BaseToolPlugin


# cargo-deny ships as a cargo subcommand, so probing `cargo deny --version`
# covers both the toolchain and the subcommand in one shot. The version floor
# is looked up under the lintro tool name, not the `cargo` binary name.
pytestmark = require_tool(
    "cargo",
    version_args=("deny", "--version"),
    label="cargo-deny",
    pin="cargo_deny",
)


# --- Tests for CargoDenyPlugin definition ---


@pytest.mark.parametrize(
    ("attr", "expected"),
    [
        ("name", "cargo_deny"),
        ("can_fix", False),
    ],
    ids=["name", "can_fix"],
)
def test_definition_attributes(
    get_plugin: Callable[[str], BaseToolPlugin],
    attr: str,
    expected: object,
) -> None:
    """Verify CargoDenyPlugin definition has correct attribute values.

    Tests that the plugin definition exposes the expected values for
    name and can_fix attributes.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        attr: The attribute name to check on the definition.
        expected: The expected value of the attribute.
    """
    plugin = get_plugin("cargo_deny")
    assert_that(getattr(plugin.definition, attr)).is_equal_to(expected)


def test_definition_file_patterns(
    get_plugin: Callable[[str], BaseToolPlugin],
) -> None:
    """Verify CargoDenyPlugin definition includes Cargo file patterns.

    Tests that the plugin is configured to handle Cargo.toml and deny.toml.

    Args:
        get_plugin: Fixture factory to get plugin instances.
    """
    plugin = get_plugin("cargo_deny")
    assert_that(plugin.definition.file_patterns).contains("Cargo.toml")
    assert_that(plugin.definition.file_patterns).contains("deny.toml")


# --- Integration tests for cargo-deny check command ---


def test_check_empty_directory(
    get_plugin: Callable[[str], BaseToolPlugin],
    tmp_path: Path,
) -> None:
    """Verify cargo-deny check handles empty directories gracefully.

    Runs cargo-deny on an empty directory and verifies a result is returned
    with zero issues.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        tmp_path: Pytest fixture providing a temporary directory.
    """
    plugin = get_plugin("cargo_deny")
    result = plugin.check([str(tmp_path)], {})

    assert_that(result).is_not_none()
    assert_that(result.issues_count).is_equal_to(0)


def test_check_no_cargo_toml(
    get_plugin: Callable[[str], BaseToolPlugin],
    tmp_path: Path,
) -> None:
    """Verify cargo-deny check handles directories without Cargo.toml.

    Creates a directory with a deny.toml but no Cargo.toml and verifies
    cargo-deny skips gracefully.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        tmp_path: Pytest fixture providing a temporary directory.
    """
    deny_toml = tmp_path / "deny.toml"
    deny_toml.write_text("[advisories]\n")

    plugin = get_plugin("cargo_deny")
    result = plugin.check([str(deny_toml)], {})

    assert_that(result).is_not_none()
    assert_that(result.output).is_not_none().contains("No Cargo.toml found")


# --- Tests for CargoDenyPlugin.set_options method ---


@pytest.mark.parametrize(
    ("option_name", "option_value", "expected"),
    [
        ("timeout", 30, 30),
        ("timeout", 60, 60),
        ("timeout", 120, 120),
    ],
    ids=[
        "timeout_30",
        "timeout_60",
        "timeout_120",
    ],
)
def test_set_options_timeout(
    get_plugin: Callable[[str], BaseToolPlugin],
    option_name: str,
    option_value: object,
    expected: object,
) -> None:
    """Verify CargoDenyPlugin.set_options correctly sets timeout.

    Tests that plugin timeout option can be set and retrieved correctly.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        option_name: Name of the option to set.
        option_value: Value to set for the option.
        expected: Expected value when retrieving the option.
    """
    plugin = get_plugin("cargo_deny")
    plugin.set_options(**{option_name: option_value})
    assert_that(plugin.options.get(option_name)).is_equal_to(expected)


def test_invalid_timeout(
    get_plugin: Callable[[str], BaseToolPlugin],
) -> None:
    """Verify CargoDenyPlugin.set_options rejects invalid timeout values.

    Tests that invalid timeout values raise ValueError.

    Args:
        get_plugin: Fixture factory to get plugin instances.
    """
    plugin = get_plugin("cargo_deny")
    with pytest.raises(ValueError, match="must be positive"):
        plugin.set_options(timeout=-1)
