"""Pytest marker and plugin utility functions."""

from __future__ import annotations

import os
import re
from collections.abc import Collection
from typing import TYPE_CHECKING

from loguru import logger

from lintro.parsers.base_parser import strip_ansi_codes

if TYPE_CHECKING:
    from lintro.tools.pytest.definition import PytestPlugin


#: Longest wait for pytest to describe itself.
_VERSION_SECONDS: int = 30

#: Options that ask a plugin for nothing. pytest rejects each one when it does
#: not have the plugin. Projects define a ``--timeout`` of their own, so that one
#: proves nothing.
_PROBES: dict[str, str] = {
    "pytest-xdist": "-n0",
    "pytest-timeout": "--timeout-method=signal",
}


class MissingPluginsError(Exception):
    """The pytest that runs the tests does not have these plugins."""

    def __init__(self, plugins: frozenset[str]) -> None:
        """Keep the names.

        Args:
            plugins: Names of the missing plugins.
        """
        super().__init__(", ".join(sorted(plugins)))
        self.plugins = plugins


def describe_pytest(tool: PytestPlugin) -> tuple[str, dict[str, str] | None]:
    """Ask the pytest that runs the tests for its version and plugins.

    It need not be the pytest of Lintro's own environment (#3998). The project's
    settings are left out, so the answer is what is installed there.

    Args:
        tool: PytestTool instance that runs pytest.

    Returns:
        tuple[str, dict[str, str] | None]: What pytest says about itself, and
            the version of each third-party plugin it has. None instead when
            pytest failed, and the text is then its message.
    """
    success, output = tool._run_subprocess(
        [*tool._get_executable_command(tool_name="pytest"), "-VV", "-c", os.devnull],
        _VERSION_SECONDS,
        env={"PYTEST_ADDOPTS": "", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": ""},
    )
    text = strip_ansi_codes(output or "").strip()
    if not success:
        return text, None
    plugins = dict(re.findall(r"^\s+(\S+)-(\S+) at ", text, re.MULTILINE))
    return next(iter(text.splitlines()), ""), plugins


def collect_tests_once(
    tool: PytestPlugin,
    target_files: list[str],
    timeout: int | float | None = None,
    *,
    plugins: Collection[str] = (),
) -> int:
    """Collect tests and return total count.

    This function runs pytest --collect-only to count all available tests.

    Args:
        tool: PytestTool instance with _get_executable_command and _run_subprocess
            methods. Must support running pytest commands.
        target_files: List of file paths or directory paths to check for tests.
            These are passed directly to pytest --collect-only.
        timeout: Seconds to allow the collection subprocess. ``None`` leaves
            the tool to fall back to its persisted options.
        plugins: Plugins that the run is to use, of those in ``_PROBES``. pytest
            itself then says whether it has them, because it need not be the
            pytest of Lintro's own environment (#3995, #3998).

    Returns:
        int: Total number of tests found. Returns 0 if collection fails.

    Raises:
        MissingPluginsError: If pytest does not have some of ``plugins``.

    Examples:
        >>> tool = PytestTool(...)
        >>> total = collect_tests_once(tool, ["tests/"])
        >>> total >= 0
        True
    """
    try:
        # Use pytest --collect-only to list all tests
        collect_cmd = tool._get_executable_command(tool_name="pytest")
        collect_cmd.append("--collect-only")
        collect_cmd.append("-q")  # Quiet mode for faster collection
        collect_cmd.extend(_PROBES[plugin] for plugin in plugins)
        collect_cmd.extend(target_files)

        logger.debug(f"Collecting tests with command: {' '.join(collect_cmd)}")

        success, output = tool._run_subprocess(collect_cmd, timeout)
        if not success:
            rejected = re.search(r"error: unrecognized arguments: (.*)", output or "")
            options = rejected[1].split() if rejected else []
            missing = frozenset(name for name in plugins if _PROBES[name] in options)
            if missing:
                raise MissingPluginsError(missing)
            # Log the failure with output to aid debugging
            output_preview = output[:500] if output else "(no output)"
            logger.warning(
                f"Test collection failed (exit non-zero). "
                f"Command: {' '.join(collect_cmd[:5])}... "
                f"Output: {output_preview}",
            )
            return 0

        # Extract the total count from collection output
        # Formats: "collected XXXX items", "XXXX tests collected in Y.YYs"
        # Strip ANSI escape codes first to avoid color codes breaking regex
        cleaned_output = strip_ansi_codes(output or "")
        total_count = 0
        match = re.search(r"collected\s+(\d+)\s+items?", cleaned_output)
        if not match:
            match = re.search(r"(\d+)\s+tests?\s+collected", cleaned_output)
        if match:
            total_count = int(match.group(1))
        else:
            # Log when we can't parse the output (use original for debugging)
            output_preview = output[:300] if output else "(no output)"
            logger.debug(
                f"Could not parse test count from collection output: {output_preview}",
            )

        return total_count
    except (OSError, ValueError, RuntimeError) as e:
        logger.debug(f"Failed to collect tests: {e}")
        return 0


def get_total_test_count(
    tool: PytestPlugin,
    target_files: list[str],
    timeout: int | float | None = None,
) -> int:
    """Get total count of all available tests.

    This function delegates to collect_tests_once().

    Args:
        tool: PytestTool instance with _get_executable_command and _run_subprocess
            methods. Must support running pytest commands.
        target_files: List of file paths or directory paths to check for tests.
            These are passed directly to pytest --collect-only.
        timeout: Seconds to allow the collection subprocess. ``None`` leaves
            the tool to fall back to its persisted options.

    Returns:
        int: Total number of tests that exist.
            Returns 0 if collection fails or no tests are found.

    Examples:
        >>> tool = PytestTool(...)
        >>> count = get_total_test_count(tool, ["tests/"])
        >>> count >= 0
        True
    """
    return collect_tests_once(tool, target_files, timeout=timeout)
