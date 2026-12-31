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
from lintro.tools.pytest.markers import collect_tests_once
from lintro.tools.pytest.pytest_command_builder import (
    PYTEST_FACTS,
    MissingXdistError,
    asks_for_workers,
    pytest_facts,
    resolve_workers,
)
from lintro.tools.pytest.pytest_config import PytestConfiguration
from lintro.tools.pytest.settings_probe import settings_probe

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

        ``options`` also gets what pytest says about itself meanwhile: which
        plugins it has and what the project sets.

        Args:
            target_files: Files or directories to test.
            options: Effective options for this invocation.
            timeout: Seconds to allow the collection subprocess. Collection is
                part of the invocation, so it runs under the same timeout the
                test run itself is held to.

        Returns:
            int: Total number of available tests.

        Raises:
            MissingXdistError: If the user asked for parallel tests and
                pytest-xdist is missing.
        """
        with settings_probe() as probe:
            total_available_tests = collect_tests_once(
                self.tool,
                target_files,
                timeout=timeout,
                probe=probe,
            )
            facts = probe.facts()
        options[PYTEST_FACTS] = facts
        if facts.has_xdist is False and asks_for_workers(options):
            raise MissingXdistError
        return total_available_tests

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
        workers = resolve_workers(options)
        parallel_preset = options.get("parallel_preset")
        if parallel_preset:
            worker_display = f"{parallel_preset} preset"
        elif workers is None and pytest_facts(options).workers is not None:
            worker_display = f"{pytest_facts(options).workers} (set by the project)"
        elif workers == "auto":
            worker_display = f"auto ({get_cpu_count()} CPUs)"
        else:
            worker_display = "disabled" if workers in (None, "0") else workers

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
