"""Handler functions for pytest tool special modes.

This module contains handler functions extracted from PytestTool to improve
maintainability and reduce file size. These handlers implement special modes
like listing plugins, collecting tests, listing fixtures, etc.
"""

import re
import shlex
import subprocess  # nosec B404 - only the timeout exception is used
from typing import TYPE_CHECKING

from loguru import logger

from lintro.models.core.tool_outcome import Checked, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.tools.core.incomplete_run import incomplete_run_result
from lintro.tools.pytest.markers import describe_pytest

if TYPE_CHECKING:
    from lintro.tools.pytest.definition import PytestPlugin


def _canonical_name(name: str) -> str:
    """Spell a package name the one way that all its spellings share.

    Args:
        name: Name of a Python package.

    Returns:
        str: The name in lower case, with single hyphens.
    """
    return re.sub(r"[-_.]+", "-", name).lower()


def _failed_description(tool: "PytestPlugin", message: str) -> ToolResult:
    """Report that pytest could not describe itself.

    Args:
        tool: PytestTool instance.
        message: What pytest said.

    Returns:
        ToolResult: The failed result.
    """
    return incomplete_run_result(
        name=tool.definition.name,
        reason=f"pytest could not list its plugins: {message or 'no output'}",
    )


def handle_list_plugins(tool: "PytestPlugin") -> ToolResult:
    """Handle list plugins mode.

    Args:
        tool: PytestTool instance.

    Returns:
        ToolResult: Results with plugin list.
    """
    version_info, plugins = describe_pytest(tool)
    if plugins is None:
        return _failed_description(tool, version_info)

    output_lines = [version_info, ""]
    if plugins:
        output_lines.append(f"Installed pytest plugins ({len(plugins)}):")
        for name, version in sorted(plugins.items()):
            output_lines.append(f"  - {name} ({version})")
    else:
        output_lines.append("No pytest plugins found.")

    return ToolResult.from_outcome(
        ToolOutcome(execution=Checked(success=True)),
        name=tool.definition.name,
        issues=[],
        output="\n".join(output_lines),
    )


def handle_check_plugins(
    tool: "PytestPlugin",
    required_plugins: str | None,
) -> ToolResult:
    """Handle check plugins mode.

    Args:
        tool: PytestTool instance.
        required_plugins: Comma-separated list of required plugin names.

    Returns:
        ToolResult: Results with plugin check status.
    """
    if not required_plugins:
        return ToolResult.from_outcome(
            ToolOutcome(execution=Checked(success=False)),
            name=tool.definition.name,
            issues=[],
            output=(
                "Error: required_plugins must be specified when check_plugins=True"
            ),
        )

    plugin_list = [p.strip() for p in required_plugins.split(",") if p.strip()]
    missing_plugins: list[str] = []
    installed_plugins: list[str] = []
    message, plugins = describe_pytest(tool)
    if plugins is None:
        return _failed_description(tool, message)
    loaded = {_canonical_name(name) for name in plugins}

    for plugin in plugin_list:
        if _canonical_name(plugin) in loaded:
            installed_plugins.append(plugin)
        else:
            missing_plugins.append(plugin)

    output_lines = []
    if installed_plugins:
        output_lines.append(f"✓ Installed plugins ({len(installed_plugins)}):")
        for plugin in installed_plugins:
            output_lines.append(f"  - {plugin}")

    if missing_plugins:
        output_lines.append(f"\n✗ Missing plugins ({len(missing_plugins)}):")
        for plugin in missing_plugins:
            output_lines.append(f"  - {plugin}")
        output_lines.append("\nInstall missing plugins with:")
        quoted_plugins = " ".join(shlex.quote(plugin) for plugin in missing_plugins)
        output_lines.append(f"  pip install {quoted_plugins}")

    success = len(missing_plugins) == 0

    return ToolResult.from_outcome(
        ToolOutcome(
            execution=Checked(success=success),
            issues_count=len(missing_plugins),
        ),
        name=tool.definition.name,
        issues=[],
        output="\n".join(output_lines) if output_lines else "No plugins specified.",
    )


def handle_collect_only(
    tool: "PytestPlugin",
    target_files: list[str],
    timeout: int | float | None = None,
) -> ToolResult:
    """Handle collect-only mode.

    Args:
        tool: PytestTool instance.
        target_files: Files or directories to collect tests from.
        timeout: Seconds to allow the collection. ``None`` leaves the tool to
            fall back to its persisted options.

    Returns:
        ToolResult: Results with collected test list.
    """
    collect_cmd: list[str] = []
    try:
        collect_cmd = tool._get_executable_command(tool_name="pytest")
        collect_cmd.append("--collect-only")
        collect_cmd.extend(target_files)

        success, output = tool._run_subprocess(collect_cmd, timeout)
        if not success:
            return ToolResult.from_outcome(
                ToolOutcome(execution=Checked(success=False)),
                name=tool.definition.name,
                issues=[],
                output=output,
            )

        # Parse collected tests from output
        test_list: list[str] = []
        for line in output.splitlines():
            line = line.strip()
            # Match test collection lines
            # (e.g., "<Function test_example>" or "test_file.py::test_function")
            if "<Function" in line or "::" in line:
                # Extract test identifier
                if "::" in line:
                    test_list.append(line.split("::")[-1].strip())
                elif "<Function" in line:
                    # Extract function name from <Function test_name>
                    match = re.search(r"<Function\s+(\w+)>", line)
                    if match:
                        test_list.append(match.group(1))

        output_lines = [f"Collected {len(test_list)} test(s):", ""]
        for test in test_list:
            output_lines.append(f"  - {test}")

        return ToolResult.from_outcome(
            ToolOutcome(execution=Checked(success=True)),
            name=tool.definition.name,
            issues=[],
            output="\n".join(output_lines),
        )
    except subprocess.TimeoutExpired as e:
        return tool.error_handler.handle_timeout_error(
            e.timeout if timeout is None else timeout,
            collect_cmd,
        )
    except (OSError, ValueError, RuntimeError) as e:
        logger.exception(f"Error collecting tests: {e}")
        return ToolResult.from_outcome(
            ToolOutcome(execution=Checked(success=False)),
            name=tool.definition.name,
            issues=[],
            output=f"Error collecting tests: {type(e).__name__}: {e}",
        )


def handle_list_fixtures(
    tool: "PytestPlugin",
    target_files: list[str],
) -> ToolResult:
    """Handle list fixtures mode.

    Args:
        tool: PytestTool instance.
        target_files: Files or directories to collect fixtures from.

    Returns:
        ToolResult: Results with fixture list.
    """
    try:
        fixtures_cmd = tool._get_executable_command(tool_name="pytest")
        fixtures_cmd.extend(["--fixtures", "-q"])
        fixtures_cmd.extend(target_files)

        success, output = tool._run_subprocess(fixtures_cmd)
        if not success:
            return ToolResult.from_outcome(
                ToolOutcome(execution=Checked(success=False)),
                name=tool.definition.name,
                issues=[],
                output=output,
            )

        return ToolResult.from_outcome(
            ToolOutcome(execution=Checked(success=True)),
            name=tool.definition.name,
            issues=[],
            output=output,
        )
    except (OSError, ValueError, RuntimeError) as e:
        logger.exception(f"Error listing fixtures: {e}")
        return ToolResult.from_outcome(
            ToolOutcome(execution=Checked(success=False)),
            name=tool.definition.name,
            issues=[],
            output=f"Error listing fixtures: {type(e).__name__}: {e}",
        )


def handle_fixture_info(
    tool: "PytestPlugin",
    fixture_name: str,
    target_files: list[str],
) -> ToolResult:
    """Handle fixture info mode.

    Args:
        tool: PytestTool instance.
        fixture_name: Name of fixture to get info for.
        target_files: Files or directories to search.

    Returns:
        ToolResult: Results with fixture information.
    """
    try:
        fixtures_cmd = tool._get_executable_command(tool_name="pytest")
        fixtures_cmd.extend(["--fixtures", "-v"])
        fixtures_cmd.extend(target_files)

        success, output = tool._run_subprocess(fixtures_cmd)
        if not success:
            return ToolResult.from_outcome(
                ToolOutcome(execution=Checked(success=False)),
                name=tool.definition.name,
                issues=[],
                output=output,
            )

        # Extract fixture info for the specific fixture
        lines = output.splitlines()
        fixture_info_lines: list[str] = []
        in_fixture = False

        for line in lines:
            # Check if line starts with fixture name (pytest format)
            stripped_line = line.strip()
            if stripped_line.startswith(fixture_name) and (
                len(stripped_line) == len(fixture_name)
                or stripped_line[len(fixture_name)] in (" ", ":", "\n")
            ):
                in_fixture = True
                fixture_info_lines.append(line)
            elif in_fixture:
                if line.strip() and not line.startswith(" "):
                    # New fixture or section, stop
                    break
                fixture_info_lines.append(line)

        if fixture_info_lines:
            output_text = "\n".join(fixture_info_lines)
        else:
            output_text = f"Fixture '{fixture_name}' not found."

        return ToolResult.from_outcome(
            ToolOutcome(execution=Checked(success=len(fixture_info_lines) > 0)),
            name=tool.definition.name,
            issues=[],
            output=output_text,
        )
    except (OSError, ValueError, RuntimeError) as e:
        logger.exception(f"Error getting fixture info: {e}")
        return ToolResult.from_outcome(
            ToolOutcome(execution=Checked(success=False)),
            name=tool.definition.name,
            issues=[],
            output=f"Error getting fixture info: {type(e).__name__}: {e}",
        )


def handle_list_markers(tool: "PytestPlugin") -> ToolResult:
    """Handle list markers mode.

    Args:
        tool: PytestTool instance.

    Returns:
        ToolResult: Results with marker list.
    """
    try:
        markers_cmd = tool._get_executable_command(tool_name="pytest")
        markers_cmd.extend(["--markers"])

        success, output = tool._run_subprocess(markers_cmd)
        if not success:
            return ToolResult.from_outcome(
                ToolOutcome(execution=Checked(success=False)),
                name=tool.definition.name,
                issues=[],
                output=output,
            )

        return ToolResult.from_outcome(
            ToolOutcome(execution=Checked(success=True)),
            name=tool.definition.name,
            issues=[],
            output=output,
        )
    except (OSError, ValueError, RuntimeError) as e:
        logger.exception(f"Error listing markers: {e}")
        return ToolResult.from_outcome(
            ToolOutcome(execution=Checked(success=False)),
            name=tool.definition.name,
            issues=[],
            output=f"Error listing markers: {type(e).__name__}: {e}",
        )


def handle_parametrize_help(tool: "PytestPlugin") -> ToolResult:
    """Handle parametrize help mode.

    Args:
        tool: PytestTool instance.

    Returns:
        ToolResult: Results with parametrization help.
    """
    help_text = """Pytest Parametrization Help

Parametrization allows you to run the same test with different inputs.

Basic Usage:
-----------
Use @pytest.mark.parametrize to provide multiple input values for a test function.
The test will run once for each set of parameters.

Example:
@pytest.mark.parametrize("input,expected", [(1, 2), (2, 4), (3, 6)])
def test_multiply(input, expected):
    assert input * 2 == expected

Multiple Parameters:
--------------------
You can parametrize multiple parameters at once by providing tuples of values.

Using Fixtures with Parametrization:
-------------------------------------
Parametrized tests can use fixtures. The parametrization runs for each fixture
instance, creating a cartesian product of parameters and fixtures.

Multiple Parametrizations:
--------------------------
You can stack multiple @pytest.mark.parametrize decorators to create a cartesian
product of all parameter combinations.

For detailed examples and advanced usage, see:
https://docs.pytest.org/en/stable/how-to/parametrize.html
"""
    return ToolResult.from_outcome(
        ToolOutcome(execution=Checked(success=True)),
        name=tool.definition.name,
        issues=[],
        output=help_text,
    )
