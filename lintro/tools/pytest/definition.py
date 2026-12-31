"""Pytest tool definition.

Pytest is a mature full-featured Python testing tool that helps you write
better programs. It supports various testing patterns, fixtures, parametrization,
and provides extensive plugin support for customization.
"""

from __future__ import annotations

import copy
import subprocess  # nosec B404 - used safely with shell disabled
from collections.abc import Sequence
from dataclasses import dataclass, field
from time import monotonic
from typing import Any

from loguru import logger

from lintro._tool_versions import get_min_version
from lintro.enums.capability import Cap
from lintro.enums.tool_name import ToolName
from lintro.enums.tool_type import ToolType
from lintro.models.core.claim import Claim
from lintro.models.core.subprocess_result import SubprocessResult
from lintro.models.core.tool_result import ToolResult
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.protocol import RUN, ToolDefinition
from lintro.plugins.registry import register_tool
from lintro.tools.core.incomplete_run import incomplete_run_result
from lintro.tools.pytest.markers import MissingPluginsError
from lintro.tools.pytest.option_kinds import (
    PYTEST_CLI_ONLY_REASONS,
    PYTEST_RUN_OPTIONS,
)
from lintro.tools.pytest.output import (
    load_file_patterns_from_config,
    load_pytest_config,
)
from lintro.tools.pytest.pytest_command_builder import (
    build_base_command,
    build_check_command,
)
from lintro.tools.pytest.pytest_config import PytestConfiguration
from lintro.tools.pytest.pytest_error_handler import PytestErrorHandler
from lintro.tools.pytest.pytest_executor import PytestExecutor
from lintro.tools.pytest.pytest_output_processor import (
    parse_pytest_output_with_fallback,
)
from lintro.tools.pytest.pytest_result_processor import (
    PytestResultProcessor,
)
from lintro.utils.option_paths import option_safe_paths
from lintro.utils.path_utils import load_lintro_ignore
from lintro.utils.process_tree import killing_process_tree

# Constants for pytest configuration
PYTEST_DEFAULT_TIMEOUT: int = 300  # 5 minutes for test runs

# pytest-timeout's --timeout-method values.
PYTEST_TIMEOUT_METHODS: frozenset[str] = frozenset({"signal", "thread"})
PYTEST_FILE_PATTERNS: list[str] = ["test_*.py", "*_test.py"]


@register_tool
@dataclass
class PytestPlugin(BaseToolPlugin):
    """Pytest test runner plugin.

    This plugin integrates Pytest with Lintro for running Python tests
    and collecting test results.

    Attributes:
        pytest_config: Pytest-specific configuration.
        executor: Test execution handler.
        result_processor: Result processing handler.
        error_handler: Error handling handler.
    """

    # Pytest-specific components
    pytest_config: PytestConfiguration = field(default_factory=PytestConfiguration)
    executor: PytestExecutor = field(init=False)
    result_processor: PytestResultProcessor = field(init=False)
    error_handler: PytestErrorHandler = field(init=False)

    # Internal storage for file patterns from config
    _file_patterns_from_config: list[str] = field(default_factory=list, init=False)

    def __post_init__(self) -> None:
        """Initialize plugin with pytest-specific components."""
        super().__post_init__()

        # Load lintro ignore patterns
        ignore_patterns = load_lintro_ignore()
        for pattern in ignore_patterns:
            if pattern not in self.exclude_patterns:
                self.exclude_patterns.append(pattern)

        # Load pytest configuration and file patterns
        pytest_config = load_pytest_config()
        config_file_patterns = load_file_patterns_from_config(pytest_config)
        if config_file_patterns:
            self._file_patterns_from_config = config_file_patterns

        # Apply any additional config options from pytest_config
        if pytest_config and "options" in pytest_config:
            self.options.update(pytest_config.get("options", {}))

        # Initialize the components with tool reference
        self.executor = PytestExecutor(
            config=self.pytest_config,
            tool=self,
        )
        self.result_processor = PytestResultProcessor(
            self.pytest_config,
            self.definition.name,
        )
        self.error_handler = PytestErrorHandler(self.definition.name)

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition.

        Returns:
            ToolDefinition containing tool metadata.
        """
        return ToolDefinition(
            name="pytest",
            description="Mature full-featured Python testing tool",
            can_fix=False,
            tool_type=ToolType.TEST_RUNNER,
            file_patterns=PYTEST_FILE_PATTERNS,
            claims=[
                Claim(
                    patterns=PYTEST_FILE_PATTERNS,
                    capabilities={Cap.CHECK},
                ),
            ],
            reads_tree=True,
            partitionable=False,
            native_configs=[
                "pytest.ini",
                "pyproject.toml",
                "setup.cfg",
                "tox.ini",
                "conftest.py",
            ],
            version_command=["pytest", "--version"],
            min_version=get_min_version(ToolName.PYTEST),
            default_options={
                "timeout": PYTEST_DEFAULT_TIMEOUT,
                "verbose": False,
                "capture": None,
                "markers": None,
                "keywords": None,
                "maxfail": None,
                "exitfirst": False,
                "last_failed": False,
                "collect_only": False,
            },
            default_timeout=PYTEST_DEFAULT_TIMEOUT,
            option_kinds={
                **dict.fromkeys(PYTEST_RUN_OPTIONS, RUN),
                **{
                    key: RUN.because(reason, cli_only=True)
                    for key, reason in PYTEST_CLI_ONLY_REASONS.items()
                },
            },
        )

    def set_options(self, **kwargs: Any) -> None:
        """Set pytest-specific options.

        Args:
            **kwargs: Option key-value pairs to set.

        Delegates to PytestConfiguration for option management and validation.
        Forwards unrecognized options (like timeout) to the base class.

        Raises:
            ValueError: If ``timeout_method`` is not a pytest-timeout method.
        """
        method = kwargs.get("timeout_method")
        if method is not None and method not in PYTEST_TIMEOUT_METHODS:
            raise ValueError(
                f"timeout_method must be one of {sorted(PYTEST_TIMEOUT_METHODS)}, "
                f"not {method!r}",
            )

        # Extract pytest-specific options
        config_fields = {
            f.name for f in self.pytest_config.__dataclass_fields__.values()
        }
        pytest_options = {k: v for k, v in kwargs.items() if k in config_fields}
        base_options = {k: v for k, v in kwargs.items() if k not in config_fields}

        # Set pytest-specific options
        self.pytest_config.set_options(**pytest_options)

        # Forward unrecognized options (like timeout) to base class
        if base_options:
            super().set_options(**base_options)

        # Set pytest options on the parent class (for backward compatibility)
        options_dict = self.pytest_config.get_options_dict()
        super().set_options(**options_dict)

    def _isolate_execution_state(self) -> None:
        """Isolate pytest-specific mutable option state on this copy.

        ``pytest_config`` is a mutable dataclass that :meth:`set_options`
        mutates. The shallow copy produced by
        :meth:`~lintro.plugins.base.BaseToolPlugin.copy_for_execution` leaves
        it (and the collaborators that reference it) shared with the registry
        singleton, so concurrent invocations would race on it. Replace it with
        an independent deep copy and re-wire the executor and result processor
        that hold references to it (and to this plugin).
        """
        super()._isolate_execution_state()

        self.pytest_config = copy.deepcopy(self.pytest_config)

        self.executor = copy.copy(self.executor)
        self.executor.config = self.pytest_config
        self.executor.tool = self
        self.result_processor = copy.copy(self.result_processor)
        self.result_processor.config = self.pytest_config
        # error_handler holds only the immutable tool name; safe to share.

    def _reset_execution_state(self) -> None:
        """Reset pytest-specific mutable option state back to defaults.

        ``reset_options`` restores the base option attributes, but the mutable
        ``pytest_config`` dataclass is owned by this subclass. Without this
        override a value mutated on the template (e.g. ``maxfail`` or
        ``collect_only``) would survive into a freshly configured execution
        copy, so pytest could stop early or only collect tests even though the
        caller never requested it. Replace the config with a default instance
        and re-point the collaborators that reference it.
        """
        super()._reset_execution_state()

        self.pytest_config = PytestConfiguration()

        self.executor.config = self.pytest_config
        self.result_processor.config = self.pytest_config
        # error_handler holds only the immutable tool name; safe to share.

    def _run_subprocess_result(
        self,
        cmd: list[str],
        timeout: int | float | None = None,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        stdin: int | None = None,
        *,
        input_bytes: bytes | None = None,
        redact_urls: Sequence[str] = (),
    ) -> SubprocessResult:
        """Run a pytest subprocess that owns its process tree (#3886).

        Tests spawn processes of their own, so a timeout or interruption has
        to end all of them, not only pytest. The deadline is fixed here, so
        preparing the environment counts against it.

        Args:
            cmd: Command and arguments to run.
            timeout: Timeout in seconds (defaults to tool's timeout).
            cwd: Working directory for command execution.
            env: Environment variables for the subprocess.
            stdin: Optional stdin handle.
            input_bytes: Bytes piped to the tool's stdin unchanged.
            redact_urls: URLs kept out of the failure log.

        Returns:
            SubprocessResult with the return code and separated stdout/stderr.
        """
        seconds = self._get_effective_timeout(timeout)
        with killing_process_tree(deadline=monotonic() + seconds):
            return super()._run_subprocess_result(
                cmd,
                seconds,
                cwd,
                env,
                stdin,
                input_bytes=input_bytes,
                redact_urls=redact_urls,
            )

    def _resolve_timeout_seconds(self, options: dict[str, Any]) -> int | float:
        """Resolve the pytest subprocess timeout from an options mapping.

        Delegates the acceptance rule to
        :func:`~lintro.plugins.execution_preparation.get_effective_timeout`,
        which every tool shares, and layers only display normalisation on top:
        ``set_options`` stores a configured timeout as a float, so an integral
        result is handed back as an ``int`` and timeout messages read ``600s``
        rather than ``600.0s``.

        Args:
            options: Effective options for one invocation.

        Returns:
            int | float: Timeout in seconds. A finite, positive number in
                ``options`` is used directly; otherwise the value falls back to
                the persisted plugin options, then to the pytest default.
        """
        seconds = self._get_effective_timeout(options.get("timeout"))
        return int(seconds) if seconds.is_integer() else seconds

    def _resolve_test_timeout_seconds(
        self,
        options: dict[str, object],
    ) -> int | None:
        """Resolve the per-test deadline for one invocation.

        Runtime overrides and pytest config files bypass :meth:`set_options`,
        so the value is checked again before it can reach pytest's argv.

        Args:
            options: Runtime options that override the persisted ones.

        Returns:
            int | None: A positive integer number of seconds, or ``None`` when
                the value is unset or invalid, in which case the run timeout is
                also the per-test deadline. A ``None`` override falls through
                to the persisted options.
        """
        value = options.get("test_timeout")
        if value is None:
            value = self.options.get("test_timeout")
        if value is None:
            return None
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
        logger.warning(
            f"Invalid test_timeout value {value!r} (type {type(value).__name__}), "
            "using the run timeout for each test",
        )
        return None

    def _parse_output(
        self,
        output: str,
        return_code: int,
        junitxml_path: str | None = None,
        subprocess_start_time: float | None = None,
    ) -> list[Any]:
        """Parse pytest output into issues.

        Args:
            output: Raw output from pytest.
            return_code: Return code from pytest.
            junitxml_path: Optional path to JUnit XML file (from auto_junitxml).
            subprocess_start_time: Optional Unix timestamp when subprocess started.

        Returns:
            list: Parsed test failures and errors.
        """
        # Build options dict for parser
        options = self.options.copy() if junitxml_path else self.options
        if junitxml_path:
            options["junitxml"] = junitxml_path

        return parse_pytest_output_with_fallback(
            output=output,
            return_code=return_code,
            options=options,
            subprocess_start_time=subprocess_start_time,
        )

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Run pytest on specified files.

        Args:
            paths: List of file or directory paths to test.
            options: Runtime options that override defaults.

        Returns:
            ToolResult: Results from pytest execution.
        """
        # Merge runtime options
        merged_options = dict(self.options)
        merged_options.update(options)

        # Resolve the timeout once, before anything reads it, and write it
        # back unconditionally. The argv, the collection subprocess, the
        # banner, the kill deadline and the timeout message then all read this
        # one value, so they cannot disagree. A ``None`` override means "not
        # specified for this invocation" and falls through to the persisted
        # options and then the default, so it must be written back too:
        # leaving it alone would omit ``--timeout`` from the argv while the
        # deadline still enforced the persisted value.
        timeout_val = self._resolve_timeout_seconds(merged_options)
        merged_options["timeout"] = timeout_val
        test_timeout_val = self._resolve_test_timeout_seconds(options)
        merged_options["test_timeout"] = test_timeout_val

        # Check version requirements
        version_result = self._verify_tool_version()
        if version_result is not None:
            return version_result

        # For pytest, when no specific files are provided, use directories to let
        # pytest discover all tests. This allows running all tests by default.
        target_files = paths
        if target_files is None or not target_files:
            # Default to "tests" directory to match pytest conventions
            target_files = ["tests"]
        elif (
            isinstance(target_files, list)
            and len(target_files) == 1
            and target_files[0] == "."
        ):
            # If just "." is provided, also default to "tests" directory
            target_files = ["tests"]
        # Guard against option and argument-file parsing (#3584).
        target_files = option_safe_paths(list(target_files))

        # Handle special modes first (these don't run tests)
        from lintro.enums.pytest_enums import PytestSpecialMode
        from lintro.tools.pytest.pytest_handlers import (
            handle_check_plugins,
            handle_collect_only,
            handle_fixture_info,
            handle_list_fixtures,
            handle_list_markers,
            handle_list_plugins,
            handle_parametrize_help,
        )

        special_mode = self.pytest_config.get_special_mode()
        if special_mode:
            mode_value = self.pytest_config.get_special_mode_value(special_mode)

            if special_mode == PytestSpecialMode.LIST_PLUGINS:
                return handle_list_plugins(self)
            elif special_mode == PytestSpecialMode.CHECK_PLUGINS:
                return handle_check_plugins(self, mode_value)
            elif special_mode == PytestSpecialMode.COLLECT_ONLY:
                with killing_process_tree(end_leftovers=True):
                    return handle_collect_only(
                        self,
                        target_files,
                        timeout=timeout_val,
                    )
            elif special_mode == PytestSpecialMode.LIST_FIXTURES:
                return handle_list_fixtures(self, target_files)
            elif special_mode == PytestSpecialMode.FIXTURE_INFO:
                return handle_fixture_info(self, mode_value, target_files)
            elif special_mode == PytestSpecialMode.LIST_MARKERS:
                return handle_list_markers(self)
            elif special_mode == PytestSpecialMode.PARAMETRIZE_HELP:
                return handle_parametrize_help(self)

        # Normal test execution
        if test_timeout_val is not None and test_timeout_val > timeout_val:
            logger.warning(
                f"test_timeout ({test_timeout_val}s) exceeds timeout "
                f"({timeout_val}s); the run deadline will expire first",
            )

        # Named by an error that comes before the full command is known.
        cmd = [*build_base_command(self), *target_files]

        # Prepare test execution using executor
        try:
            # Collection runs inside the timeout handler: it is a pytest
            # subprocess held to the same deadline, so a collection that times
            # out must surface as a timed-out ToolResult rather than escaping
            # as subprocess.TimeoutExpired (collect_tests_once catches only
            # OSError, ValueError and RuntimeError). Collection and execution
            # share one run timeout (#3886). Whatever collection started is
            # ended with it: once pytest is reaped nothing can name its
            # process group safely, so a later timeout could not.
            run_deadline = monotonic() + timeout_val
            with killing_process_tree(deadline=run_deadline, end_leftovers=True):
                total_available_tests = self.executor.prepare_test_execution(
                    target_files,
                    merged_options,
                    timeout=timeout_val,
                )
            # After collection, which tells whether tests can run in parallel.
            cmd, auto_junitxml_path = build_check_command(
                self,
                target_files,
                fix=False,
                options=merged_options,
            )
            logger.debug(f"Running pytest with command: {' '.join(cmd)}")

            # Display run configuration summary
            self.executor.display_run_config(
                total_available_tests,
                target_files,
                options=merged_options,
            )

            # Record start time to filter out stale junitxml files
            import time

            subprocess_start_time = time.time()

            # Execute tests with what collection left of the run timeout. A
            # spent budget is not passed on: a non-positive timeout would
            # resolve back to the configured one.
            remaining = run_deadline - monotonic()
            if remaining <= 0:
                return self.error_handler.handle_timeout_error(
                    timeout_val,
                    cmd,
                    initial_count=0,
                )
            with killing_process_tree(deadline=run_deadline):
                _, output, return_code = self.executor.execute_tests(
                    cmd,
                    timeout=remaining,
                )

            # Parse output
            issues = self._parse_output(
                output,
                return_code,
                auto_junitxml_path,
                subprocess_start_time,
            )

            # Process results using result processor
            summary_data, all_issues = self.result_processor.process_test_results(
                output=output,
                return_code=return_code,
                issues=issues,
                total_available_tests=total_available_tests,
                junitxml_path=auto_junitxml_path,
                report_started_at=subprocess_start_time,
            )

            # Build result using result processor
            return self.result_processor.build_result(
                return_code,
                summary_data,
                all_issues,
                raw_output=output,
            )

        except subprocess.TimeoutExpired:
            return self.error_handler.handle_timeout_error(
                timeout_val,
                cmd,
                initial_count=0,
            )
        except MissingPluginsError:
            return incomplete_run_result(
                name=self.definition.name,
                reason=(
                    "parallel tests need the pytest-xdist plugin. Install it, "
                    "or remove the workers and parallel_preset options."
                ),
            )
        except (OSError, ValueError, RuntimeError) as e:
            return self.error_handler.handle_execution_error(e, cmd)

    def fix(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Pytest does not support fixing issues.

        Args:
            paths: List of file paths (unused).
            options: Runtime options (unused).

        Returns:
            ToolResult: Never returns, always raises NotImplementedError.

        Raises:
            NotImplementedError: pytest does not support fixing issues.
        """
        raise NotImplementedError(
            "Pytest cannot automatically fix issues. It only runs tests - "
            "fix test failures by modifying your code or tests directly.",
        )
