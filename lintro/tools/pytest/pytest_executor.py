"""Pytest execution logic.

This module contains the PytestExecutor class that handles test execution
and subprocess operations.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from lintro.parsers.pytest.summary_extractor import has_closing_line
from lintro.tools.pytest.addopts_coverage import (
    config_addopts_enable_coverage,
)
from lintro.tools.pytest.collection import get_cpu_count
from lintro.tools.pytest.markers import MissingPluginsError, collect_tests_once
from lintro.tools.pytest.pytest_command_builder import (
    MISSING_PLUGINS,
    resolve_test_timeout,
    resolve_workers,
)
from lintro.tools.pytest.pytest_config import PytestConfiguration

if TYPE_CHECKING:
    from lintro.tools.pytest.definition import PytestPlugin


@dataclass
class PytestExecutor:
    """Handles pytest test execution.

    This class encapsulates the logic for executing pytest tests
    and handling subprocess operations.

    Attributes:
        config: PytestConfiguration instance with test execution options.
        tool: Reference to the parent tool for subprocess execution.
    """

    config: PytestConfiguration
    tool: PytestPlugin

    def prepare_test_execution(
        self,
        target_files: list[str],
        options: dict[str, Any],
        timeout: int | float | None = None,
    ) -> int:
        """Prepare test execution by collecting tests.

        Without pytest-xdist the tests run one after another: ``workers`` is
        then set to ``"0"`` in ``options``, which also gets the names of the
        missing plugins.

        Args:
            target_files: Files or directories to test.
            options: Effective options for this invocation.
            timeout: Seconds to allow the collection subprocess. Collection is
                part of the invocation, so it runs under the same timeout the
                test run itself is held to.

        Returns:
            int: Total number of available tests.

        Raises:
            MissingPluginsError: If the user asked for parallel tests and
                pytest-xdist is missing.
        """
        plugins = {
            "pytest-xdist": resolve_workers(options) != "0",
            "pytest-timeout": resolve_test_timeout(options) is not None,
        }
        wanted = [name for name, is_wanted in plugins.items() if is_wanted]
        try:
            return collect_tests_once(
                self.tool,
                target_files,
                timeout=timeout,
                plugins=wanted,
            )
        except MissingPluginsError as error:
            missing = error.plugins
            if "pytest-xdist" in missing:
                if options.get("workers") is not None or options.get("parallel_preset"):
                    raise
                options["workers"] = "0"
        options[MISSING_PLUGINS] = missing
        return collect_tests_once(self.tool, target_files, timeout=timeout)

    def execute_tests(
        self,
        cmd: list[str],
        timeout: int | float | None = None,
    ) -> tuple[bool, str, int]:
        """Execute pytest tests and parse output.

        What pytest says last is its verdict, so when it ran to its end stderr
        comes before that. When it broke off, stderr explains more.

        Args:
            cmd: Command to execute.
            timeout: Seconds to allow the subprocess before killing it. When
                omitted the tool falls back to its own persisted options, so a
                caller that resolved a per-invocation override must pass it.

        Returns:
            Tuple[bool, str, int]: Tuple of (success, output, return_code).
        """
        result = self.tool._run_subprocess_result(cmd, timeout)
        output = result.output
        if result.stderr and has_closing_line(result.stdout):
            output = f"{result.stderr.rstrip()}\n{result.stdout}"
        return (result.success, output, result.returncode)

    def display_run_config(
        self,
        total_tests: int,
        target_files: list[str],
        options: dict[str, Any] | None = None,
    ) -> None:
        """Display test run configuration summary.

        Args:
            total_tests: Total number of tests discovered.
            target_files: List of target files/directories.
            options: Effective options for this invocation. Defaults to the
                persisted configuration, so the banner must be handed the
                merged options to describe the run that is about to happen.
        """
        import click

        if options is None:
            options = self.config.get_options_dict()

        # Get worker configuration
        workers = options.get("workers")
        parallel_preset = options.get("parallel_preset")
        if parallel_preset:
            worker_display = f"{parallel_preset} preset"
        elif workers == "auto" or workers is None:
            cpu_count = get_cpu_count()
            worker_display = f"auto ({cpu_count} CPUs)"
        elif workers and str(workers) != "0":
            worker_display = str(workers)
        else:
            worker_display = "disabled"

        # Get coverage configuration. Coverage may be enabled either by lintro's
        # own options or by ``--cov`` flags declared in the project's pytest
        # configuration ``addopts`` (which pytest injects independently). Detect
        # both so the banner never contradicts the coverage that actually runs.
        coverage_enabled = any(
            [
                options.get("coverage_term_missing"),
                options.get("coverage_html"),
                options.get("coverage_xml"),
                options.get("coverage_report"),
                options.get("coverage_threshold") is not None,
                config_addopts_enable_coverage(),
            ],
        )
        coverage_display = "enabled" if coverage_enabled else "disabled"

        # Format paths display
        if len(target_files) == 1:
            paths_display = target_files[0]
        elif len(target_files) <= 3:
            paths_display = ", ".join(target_files)
        else:
            paths_display = f"{target_files[0]} (+{len(target_files) - 1} more)"

        # Build and display config summary
        config_line = (
            f"Tests: {total_tests} | "
            f"Parallel: {worker_display} | "
            f"Coverage: {coverage_display} | "
            f"Path: {paths_display}"
        )
        # Not on stdout, which may hold a JSON or CSV document.
        click.echo(click.style(f"[LINTRO] {config_line}", fg="cyan"), err=True)
