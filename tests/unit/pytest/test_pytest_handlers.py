"""Unit tests for pytest_handlers module."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest
from assertpy import assert_that

from lintro.tools.pytest.pytest_handlers import (
    handle_check_plugins,
    handle_collect_only,
    handle_fixture_info,
    handle_list_fixtures,
    handle_list_markers,
    handle_list_plugins,
    handle_parametrize_help,
)


@dataclass
class FakeToolDefinition:
    """Fake ToolDefinition for testing."""

    name: str = "pytest"


#: What ``pytest -VV`` prints with two plugins, and without any.
_VERSION = "This is pytest version 9.2.0, imported from /env/pytest/__init__.py"
_PLUGINS = (
    f"{_VERSION}\nregistered third-party plugins:\n"
    "  pytest-cov-4.0.0 at /env/pytest_cov/plugin.py\n"
    "  pytest-mock-3.10.0 at /env/pytest_mock/__init__.py\n"
)


class FakePytestPlugin:
    """Fake PytestPlugin for testing handler functions."""

    def __init__(self) -> None:
        """Initialize fake plugin."""
        self._definition = FakeToolDefinition()
        self._subprocess_success = True
        self._subprocess_output = ""
        self._executable_cmd: list[str] = ["pytest"]

    @property
    def definition(self) -> FakeToolDefinition:
        """Return the tool definition.

        Returns:
            The tool definition.
        """
        return self._definition

    def _get_executable_command(self, tool_name: str = "pytest") -> list[str]:
        """Return command to execute the tool.

        Args:
            tool_name: Name of the tool to execute.

        Returns:
            List of command arguments.
        """
        return list(self._executable_cmd)

    def _run_subprocess(
        self,
        cmd: list[str],
        timeout: float | None = None,
        env: dict[str, str] | None = None,
    ) -> tuple[bool, str]:
        """Run subprocess and return success/output.

        Args:
            cmd: Command to execute.
            timeout: Seconds the command may run.
            env: Environment variables for the command.

        Returns:
            Tuple of (success, output).
        """
        return self._subprocess_success, self._subprocess_output


@pytest.fixture
def fake_pytest_plugin() -> FakePytestPlugin:
    """Create a FakePytestPlugin instance for testing.

    Returns:
        A FakePytestPlugin instance.
    """
    return FakePytestPlugin()


# Tests for handle_list_plugins


def test_list_plugins_with_results(
    fake_pytest_plugin: FakePytestPlugin,
) -> None:
    """List installed plugins with version info.

    Args:
        fake_pytest_plugin: The fake pytest plugin instance to test.
    """
    fake_pytest_plugin._subprocess_output = _PLUGINS

    result = handle_list_plugins(fake_pytest_plugin)  # type: ignore[arg-type]

    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)
    assert_that(result.output).is_not_none()
    assert_that(result.output).is_not_none().contains("pytest version 9.2.0")
    assert_that(result.output).is_not_none().contains("Installed pytest plugins (2)")
    assert_that(result.output).is_not_none().contains("pytest-cov (4.0.0)")
    assert_that(result.output).is_not_none().contains("pytest-mock (3.10.0)")


def test_list_plugins_no_plugins(
    fake_pytest_plugin: FakePytestPlugin,
) -> None:
    """Show message when no plugins found.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
    """
    fake_pytest_plugin._subprocess_output = _VERSION

    result = handle_list_plugins(fake_pytest_plugin)  # type: ignore[arg-type]

    assert_that(result.success).is_true()
    assert_that(result.output).is_not_none()
    assert_that(result.output).is_not_none().contains("No pytest plugins found")


# Tests for handle_check_plugins


def test_check_all_plugins_installed(
    fake_pytest_plugin: FakePytestPlugin,
) -> None:
    """All required plugins are installed.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
    """
    fake_pytest_plugin._subprocess_output = _PLUGINS

    result = handle_check_plugins(fake_pytest_plugin, "pytest-cov,pytest-mock")  # type: ignore[arg-type]

    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)
    assert_that(result.output).is_not_none()
    assert_that(result.output).is_not_none().contains("Installed plugins (2)")
    assert_that(result.output).is_not_none().contains("pytest-cov")
    assert_that(result.output).is_not_none().contains("pytest-mock")


def test_check_missing_plugins(
    fake_pytest_plugin: FakePytestPlugin,
) -> None:
    """Some required plugins are missing.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
    """
    fake_pytest_plugin._subprocess_output = _PLUGINS

    result = handle_check_plugins(fake_pytest_plugin, "pytest-cov,pytest-xdist")  # type: ignore[arg-type]

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.output).is_not_none()
    assert_that(result.output).is_not_none().contains("Installed plugins (1)")
    assert_that(result.output).is_not_none().contains("Missing plugins (1)")
    assert_that(result.output).is_not_none().contains("pytest-xdist")
    assert_that(result.output).is_not_none().contains("pip install")


def test_check_all_plugins_missing(
    fake_pytest_plugin: FakePytestPlugin,
) -> None:
    """All required plugins are missing.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
    """
    fake_pytest_plugin._subprocess_output = _VERSION

    result = handle_check_plugins(fake_pytest_plugin, "pytest-cov,pytest-xdist")  # type: ignore[arg-type]

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(2)
    assert_that(result.output).is_not_none()
    assert_that(result.output).is_not_none().contains("Missing plugins (2)")


@pytest.mark.parametrize(
    ("plugins_input", "expected_message"),
    [
        (None, "required_plugins must be specified"),
        ("", "required_plugins must be specified"),
    ],
    ids=["none_plugins", "empty_plugins"],
)
def test_check_plugins_invalid_input(
    fake_pytest_plugin: FakePytestPlugin,
    plugins_input: str | None,
    expected_message: str,
) -> None:
    """Error when no plugins or empty plugins specified.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
        plugins_input: The plugins input to test.
        expected_message: Expected error message in the result.
    """
    result = handle_check_plugins(fake_pytest_plugin, plugins_input)  # type: ignore[arg-type]

    assert_that(result.success).is_false()


def test_check_plugins_with_whitespace(
    fake_pytest_plugin: FakePytestPlugin,
) -> None:
    """Handle whitespace in plugin list.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
    """
    fake_pytest_plugin._subprocess_output = _PLUGINS

    result = handle_check_plugins(fake_pytest_plugin, " pytest-cov , pytest-mock ")  # type: ignore[arg-type]

    assert_that(result.success).is_true()
    assert_that(result.output).is_not_none()
    assert_that("Installed plugins (2)" in result.output).is_true()  # type: ignore[operator]  # validated via is_not_none


# Tests for handle_collect_only


def test_collect_with_function_style_output(
    fake_pytest_plugin: FakePytestPlugin,
) -> None:
    """Parse <Function test_name> style output.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
    """
    fake_pytest_plugin._subprocess_output = """
<Module tests/test_example.py>
  <Function test_one>
  <Function test_two>
"""
    result = handle_collect_only(fake_pytest_plugin, ["tests/"])  # type: ignore[arg-type]

    assert_that(result.success).is_true()
    assert_that(result.output).is_not_none()
    assert_that(result.output).is_not_none().contains("Collected 2 test(s)")
    assert_that(result.output).is_not_none().contains("test_one")
    assert_that(result.output).is_not_none().contains("test_two")


def test_collect_with_double_colon_style(fake_pytest_plugin: FakePytestPlugin) -> None:
    """Parse test_file.py::test_name style output.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
    """
    fake_pytest_plugin._subprocess_output = """
tests/test_example.py::test_one
tests/test_example.py::test_two
"""
    result = handle_collect_only(fake_pytest_plugin, ["tests/"])  # type: ignore[arg-type]

    assert_that(result.success).is_true()
    assert_that(result.output).is_not_none()
    assert_that(result.output).is_not_none().contains("Collected 2 test(s)")
    assert_that(result.output).is_not_none().contains("test_one")
    assert_that(result.output).is_not_none().contains("test_two")


def test_collect_subprocess_failure(fake_pytest_plugin: FakePytestPlugin) -> None:
    """Return failure when subprocess fails.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
    """
    fake_pytest_plugin._subprocess_success = False
    fake_pytest_plugin._subprocess_output = "No tests found"

    result = handle_collect_only(fake_pytest_plugin, ["tests/"])  # type: ignore[arg-type]

    assert_that(result.success).is_false()
    assert_that(result.output).is_not_none()
    assert_that(result.output).is_not_none().contains("No tests found")


def test_collect_no_tests(fake_pytest_plugin: FakePytestPlugin) -> None:
    """Handle empty test collection.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
    """
    fake_pytest_plugin._subprocess_output = "no tests collected"

    result = handle_collect_only(fake_pytest_plugin, ["tests/"])  # type: ignore[arg-type]

    assert_that(result.success).is_true()
    assert_that(result.output).is_not_none()
    assert_that(result.output).is_not_none().contains("Collected 0 test(s)")


# Tests for handle_list_fixtures


def test_list_fixtures_success(fake_pytest_plugin: FakePytestPlugin) -> None:
    """List fixtures successfully.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
    """
    fake_pytest_plugin._subprocess_output = """
tmp_path -- A tmp_path fixture
capsys -- Capture stdout/stderr
"""
    result = handle_list_fixtures(fake_pytest_plugin, ["tests/"])  # type: ignore[arg-type]

    assert_that(result.success).is_true()
    assert_that(result.output).is_not_none()
    assert_that(result.output).is_not_none().contains("tmp_path")
    assert_that(result.output).is_not_none().contains("capsys")


def test_list_fixtures_subprocess_failure(fake_pytest_plugin: FakePytestPlugin) -> None:
    """Return failure when subprocess fails.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
    """
    fake_pytest_plugin._subprocess_success = False
    fake_pytest_plugin._subprocess_output = "Error occurred"

    result = handle_list_fixtures(fake_pytest_plugin, ["tests/"])  # type: ignore[arg-type]

    assert_that(result.success).is_false()


# Tests for handle_fixture_info


def test_fixture_info_found(fake_pytest_plugin: FakePytestPlugin) -> None:
    """Get info for specific fixture.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
    """
    fake_pytest_plugin._subprocess_output = """
tmp_path -- Temp path fixture
    Return a temporary directory path object.

capsys -- Capture fixture
    Capture stdout/stderr.
"""
    result = handle_fixture_info(fake_pytest_plugin, "tmp_path", ["tests/"])  # type: ignore[arg-type]

    assert_that(result.success).is_true()
    assert_that(result.output).is_not_none()
    assert_that(result.output).is_not_none().contains("tmp_path")
    assert_that(result.output).is_not_none().contains("Temp path fixture")


def test_fixture_info_not_found(fake_pytest_plugin: FakePytestPlugin) -> None:
    """Show message when fixture not found.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
    """
    fake_pytest_plugin._subprocess_output = """
capsys -- Capture fixture
"""
    result = handle_fixture_info(fake_pytest_plugin, "nonexistent", ["tests/"])  # type: ignore[arg-type]

    assert_that(result.success).is_false()
    assert_that(result.output).is_not_none()
    assert_that(result.output).is_not_none().contains("'nonexistent' not found")


def test_fixture_info_subprocess_failure(fake_pytest_plugin: FakePytestPlugin) -> None:
    """Return failure when subprocess fails.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
    """
    fake_pytest_plugin._subprocess_success = False
    fake_pytest_plugin._subprocess_output = "Error"

    result = handle_fixture_info(fake_pytest_plugin, "tmp_path", ["tests/"])  # type: ignore[arg-type]

    assert_that(result.success).is_false()


def test_fixture_info_with_suffix_char(fake_pytest_plugin: FakePytestPlugin) -> None:
    """Handle fixture name with suffix character.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
    """
    fake_pytest_plugin._subprocess_output = """
tmp_path:
    Return a temporary directory path object.

other_fixture -- Other
"""
    result = handle_fixture_info(fake_pytest_plugin, "tmp_path", ["tests/"])  # type: ignore[arg-type]

    assert_that(result.success).is_true()
    assert_that(result.output).is_not_none()
    assert_that(result.output).is_not_none().contains("tmp_path")


# Tests for handle_list_markers


def test_list_markers_success(fake_pytest_plugin: FakePytestPlugin) -> None:
    """List markers successfully.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
    """
    fake_pytest_plugin._subprocess_output = """
@pytest.mark.slow: marks tests as slow
@pytest.mark.skip: skip test
"""
    result = handle_list_markers(fake_pytest_plugin)  # type: ignore[arg-type]

    assert_that(result.success).is_true()
    assert_that(result.output).is_not_none()
    assert_that(result.output).is_not_none().contains("slow")
    assert_that(result.output).is_not_none().contains("skip")


def test_list_markers_subprocess_failure(fake_pytest_plugin: FakePytestPlugin) -> None:
    """Return failure when subprocess fails.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
    """
    fake_pytest_plugin._subprocess_success = False
    fake_pytest_plugin._subprocess_output = "Error"

    result = handle_list_markers(fake_pytest_plugin)  # type: ignore[arg-type]

    assert_that(result.success).is_false()


# Tests for handle_parametrize_help


def test_parametrize_help_output(fake_pytest_plugin: FakePytestPlugin) -> None:
    """Return parametrization help text.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
    """
    result = handle_parametrize_help(fake_pytest_plugin)  # type: ignore[arg-type]

    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)
    assert_that(result.output).is_not_none()
    assert_that(result.output).is_not_none().contains("Pytest Parametrization Help")
    assert_that(result.output).is_not_none().contains("@pytest.mark.parametrize")
    assert_that(result.output).is_not_none().contains("Basic Usage")
    assert_that(result.output).is_not_none().contains("Example:")


def test_parametrize_help_contains_doc_link(
    fake_pytest_plugin: FakePytestPlugin,
) -> None:
    """Help text contains documentation link.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
    """
    result = handle_parametrize_help(fake_pytest_plugin)  # type: ignore[arg-type]

    assert_that(result.output).is_not_none()
    assert_that(result.output).is_not_none().contains("docs.pytest.org")


# Exception handling tests using parametrize


@pytest.mark.parametrize(
    ("handler_func", "handler_args", "expected_error_message"),
    [
        (handle_collect_only, (["tests/"],), "Error collecting tests"),
        (handle_list_fixtures, (["tests/"],), "Error listing fixtures"),
        (handle_fixture_info, ("tmp_path", ["tests/"]), "Error getting fixture info"),
        (handle_list_markers, (), "Error listing markers"),
    ],
    ids=[
        "collect_only_exception",
        "list_fixtures_exception",
        "fixture_info_exception",
        "list_markers_exception",
    ],
)
def test_handler_exception_handling(
    fake_pytest_plugin: FakePytestPlugin,
    handler_func: Any,
    handler_args: tuple[Any, ...],
    expected_error_message: str,
) -> None:
    """Handle exceptions gracefully across all handler functions.

    Args:
        fake_pytest_plugin: Fixture providing a FakePytestPlugin instance.
        handler_func: The handler function being tested.
        handler_args: Arguments to pass to the handler function.
        expected_error_message: Expected error message in the result.
    """

    def raise_error(
        cmd: list[str],
        timeout: float | None = None,
        env: dict[str, str] | None = None,
    ) -> tuple[bool, str]:
        raise RuntimeError("Subprocess error")

    fake_pytest_plugin._run_subprocess = raise_error  # type: ignore[method-assign]

    result = handler_func(fake_pytest_plugin, *handler_args)

    assert_that(result.success).is_false()
    assert_that(result.output).is_not_none()
    assert_that(expected_error_message in result.output).is_true()
