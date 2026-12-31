"""Command building functions for pytest tool.

This module contains command building logic extracted from PytestTool to improve
maintainability and reduce file size. Functions are organized by command section.
"""

import os
from typing import TYPE_CHECKING, Any

from loguru import logger

from lintro.tools.pytest.collection import (
    get_parallel_workers_from_preset,
)
from lintro.tools.pytest.coverage_source import (
    resolve_coverage_sources,
)
from lintro.tools.pytest.settings_probe import PytestFacts
from lintro.utils.option_paths import option_path_value

if TYPE_CHECKING:
    from lintro.tools.pytest.definition import PytestPlugin

# Constants for pytest configuration
PYTEST_TEST_MODE_ENV: str = "LINTRO_TEST_MODE"
PYTEST_TEST_MODE_VALUE: str = "1"

#: Internal option: what the pytest that runs the tests says about itself.
PYTEST_FACTS: str = "_pytest_facts"


class MissingXdistError(Exception):
    """The user asked for parallel tests and pytest has no pytest-xdist."""


def build_base_command(tool: "PytestPlugin") -> list[str]:
    """Build the base pytest command.

    Args:
        tool: PytestPlugin instance.

    Returns:
        list[str]: Base command list starting with pytest executable.
    """
    return tool._get_executable_command(tool_name="pytest")


def add_verbosity_options(cmd: list[str], options: dict[str, Any]) -> None:
    """Add verbosity and traceback options to command.

    Args:
        cmd: Command list to modify.
        options: Options dictionary.
    """
    # Add verbosity - ensure it's enabled if show_progress is True
    show_progress = options.get("show_progress", True)
    verbose = options.get("verbose", show_progress)  # Default to show_progress value
    if verbose or show_progress:
        cmd.append("-v")

    # Add traceback format
    if "tb" in options or not pytest_facts(options).sets_traceback:
        cmd.extend(["--tb", options.get("tb", "short")])

    # Add maxfail only if specified
    # Note: We default to None to avoid stopping early and run all tests
    maxfail = options.get("maxfail")
    if maxfail is not None:
        cmd.extend(["--maxfail", str(maxfail)])

    # Add no-header
    if options.get("no_header", True):
        cmd.append("--no-header")

    # Add disable-warnings
    if options.get("disable_warnings", True):
        cmd.append("--disable-warnings")


def add_output_options(cmd: list[str], options: dict[str, Any]) -> str | None:
    """Add output format options (JSON, JUnit XML, HTML) to command.

    Args:
        cmd: Command list to modify.
        options: Options dictionary.

    Returns:
        str | None: The junitxml path if auto-enabled, None otherwise.
    """
    # Add output format options
    if options.get("json_report", False):
        cmd.append("--json-report")
        cmd.append("--json-report-file=pytest-report.json")

    # Track if junitxml was explicitly provided
    junitxml_explicit = "junitxml" in options
    junitxml_value = options.get("junitxml")
    auto_junitxml_path: str | None = None

    if junitxml_value:
        # User provided a truthy value, use it
        cmd.extend(["--junitxml", option_path_value(junitxml_value)])
    else:
        # Auto-enable junitxml to capture all test results including skipped tests
        # Only if user didn't explicitly disable it
        # (junitxml_explicit True but falsy value)
        auto_junitxml = options.get("auto_junitxml", True)
        own_report = pytest_facts(options).report
        if own_report and not junitxml_explicit:
            auto_junitxml_path = own_report
        elif not junitxml_explicit and auto_junitxml:
            cmd.extend(["--junitxml", "report.xml"])
            auto_junitxml_path = "report.xml"
            logger.debug("Auto-enabled junitxml=report.xml to capture skipped tests")

    # Add pytest-html HTML report if specified
    html_report = options.get("html_report")
    if html_report:
        cmd.extend(["--html", option_path_value(html_report)])
        logger.debug(f"HTML report enabled: {html_report}")

    return auto_junitxml_path


def pytest_facts(options: dict[str, Any]) -> PytestFacts:
    """Return what pytest said about itself.

    Args:
        options: Options dictionary.

    Returns:
        PytestFacts: The facts; empty ones when pytest was not asked.
    """
    facts = options.get(PYTEST_FACTS)
    return facts if isinstance(facts, PytestFacts) else PytestFacts()


def asks_for_workers(options: dict[str, Any]) -> bool:
    """Tell whether the user asked Lintro for parallel tests.

    Args:
        options: Options dictionary.

    Returns:
        bool: True for ``workers`` other than 0 and for ``parallel_preset``.
    """
    workers = options.get("workers")
    is_number_given = workers is not None and str(workers or "0") != "0"
    return is_number_given or bool(options.get("parallel_preset"))


def resolve_workers(options: dict[str, Any]) -> str | None:
    """Resolve how many pytest-xdist workers Lintro asks for.

    Args:
        options: Options dictionary.

    Returns:
        str | None: Worker count for ``-n``. None to add nothing, because the
            project decides or pytest does not have the plugin.
    """
    # Priority: parallel_preset > workers > the project > default (auto)
    workers = options.get("workers")
    parallel_preset = options.get("parallel_preset")
    if parallel_preset:
        # Convert preset to worker count
        workers = get_parallel_workers_from_preset(parallel_preset)
        logger.debug(
            f"Using parallel preset '{parallel_preset}' -> workers={workers}",
        )
    facts = pytest_facts(options)
    if workers is not None:
        return str(workers or "0")
    is_left_out = (
        facts.is_silent or facts.has_xdist is False or facts.workers is not None
    )
    return None if is_left_out else "auto"


def add_parallel_options(cmd: list[str], options: dict[str, Any]) -> None:
    """Add parallel execution options to command.

    Args:
        cmd: Command list to modify.
        options: Options dictionary.
    """
    workers = resolve_workers(options)
    # Turning workers off takes an option only where the project turns them on.
    if workers == "0" and pytest_facts(options).workers is None:
        return
    if workers is not None:
        cmd.extend(["-n", workers])


def add_coverage_options(cmd: list[str], options: dict[str, Any]) -> None:
    """Add coverage options to command.

    Args:
        cmd: Command list to modify.
        options: Options dictionary.
    """
    # Add coverage threshold if specified
    coverage_threshold = options.get("coverage_threshold")
    if coverage_threshold is not None:
        cmd.extend(["--cov-fail-under", str(coverage_threshold)])

    # Add coverage report options (requires pytest-cov)
    coverage_html = options.get("coverage_html")
    coverage_xml = options.get("coverage_xml")
    coverage_report = options.get("coverage_report", False)
    coverage_term_missing = options.get("coverage_term_missing", False)

    # If coverage_report is True, generate both HTML and XML
    if coverage_report:
        if not coverage_html:
            coverage_html = "htmlcov"
        if not coverage_xml:
            coverage_xml = "coverage.xml"

    # Add coverage collection if any coverage options are specified
    needs_coverage = (
        coverage_html
        or coverage_xml
        or coverage_term_missing
        or coverage_threshold is not None
    )
    if needs_coverage:
        # Pass the project's configured coverage sources explicitly, so the
        # percentage covers the project's own code rather than tests/ and
        # scripts/. A bare --cov would express the same intent, but pytest-cov
        # declares it with nargs="?" and would swallow the following test path
        # as its source, so every source is spelled out as --cov=<source>.
        # Projects that declare no source keep the historical --cov=.
        sources = resolve_coverage_sources() or ["."]
        cmd.extend(f"--cov={source}" for source in sources)

    # Add coverage HTML report
    if coverage_html:
        # pytest-cov uses --cov-report=html or --cov-report=html:dir
        # Only use default --cov-report=html for exact "htmlcov" match
        # Custom paths ending in "htmlcov" should use the custom directory format
        if coverage_html == "htmlcov":
            cmd.append("--cov-report=html")
        else:
            # Custom directory (remove trailing /index.html if present)
            html_dir = coverage_html.replace(
                "/index.html",
                "",
            ).replace("index.html", "")
            if html_dir:
                cmd.extend(["--cov-report", f"html:{html_dir}"])
            else:
                cmd.append("--cov-report=html")
        logger.debug(f"Coverage HTML report enabled: {coverage_html}")

    # Add coverage XML report
    if coverage_xml:
        # pytest-cov uses --cov-report=xml or --cov-report=xml:file, and writes
        # to that file name literally, so a custom path is passed unchanged
        if coverage_xml == "coverage.xml":
            cmd.append("--cov-report=xml")
        else:
            cmd.extend(["--cov-report", f"xml:{coverage_xml}"])
        logger.debug(f"Coverage XML report enabled: {coverage_xml}")

    # Add terminal coverage report with missing lines
    if coverage_term_missing:
        cmd.append("--cov-report=term-missing")
        logger.debug("Coverage terminal report with missing lines enabled")


def add_test_mode_options(cmd: list[str]) -> None:
    """Add test mode isolation options to command.

    Args:
        cmd: Command list to modify.
    """
    # Add test mode isolation if in test mode
    if os.environ.get(PYTEST_TEST_MODE_ENV) == PYTEST_TEST_MODE_VALUE:
        cmd.append("--strict-markers")
        cmd.append("--strict-config")


def add_plugin_options(cmd: list[str], options: dict[str, Any]) -> None:
    """Add plugin-specific options to command.

    Args:
        cmd: Command list to modify.
        options: Options dictionary.
    """
    # Add pytest-timeout options if timeout is specified
    # Only add timeout arguments if pytest has the pytest-timeout plugin
    # ``test_timeout`` is the per-test deadline; ``timeout`` bounds the whole run
    # and doubles as the per-test deadline only when ``test_timeout`` is unset.
    # The project's own deadline comes before the run's.
    facts = pytest_facts(options)
    timeout = options.get("test_timeout")
    timeout_method = options.get("timeout_method")
    if timeout is None and not facts.sets_timeout and not facts.is_silent:
        timeout = options.get("timeout")
    if timeout is not None and facts.has_timeout is False:
        logger.warning(
            "pytest does not load the pytest-timeout plugin, so single tests "
            "have no time limit. The limit for the whole run still applies.",
        )
    elif timeout is not None:
        cmd.extend(["--timeout", str(timeout)])
        # Default timeout method to 'signal' if not specified
        if timeout_method is None and not facts.sets_timeout_method:
            timeout_method = "signal"
        logger.debug(f"Timeout enabled: {timeout}s (method: {timeout_method})")
    has_deadline = timeout is not None or facts.sets_timeout or facts.is_silent
    if has_deadline and timeout_method is not None and facts.has_timeout is not False:
        cmd.extend(["--timeout-method", timeout_method])

    # Add pytest-rerunfailures options
    reruns = options.get("reruns")
    if reruns is not None and reruns > 0:
        cmd.extend(["--reruns", str(reruns)])

        reruns_delay = options.get("reruns_delay")
        if reruns_delay is not None and reruns_delay > 0:
            cmd.extend(["--reruns-delay", str(reruns_delay)])
            logger.debug(f"Reruns enabled: {reruns} times with {reruns_delay}s delay")
        else:
            logger.debug(f"Reruns enabled: {reruns} times")


def add_ignore_options(cmd: list[str], tool: "PytestPlugin") -> None:
    """Add ignore options to command for exclude patterns.

    Args:
        cmd: Command list to modify.
        tool: PytestPlugin instance.
    """
    # Glob characters that pytest --ignore doesn't support
    # These patterns should be skipped as they can't be used with --ignore
    glob_chars = frozenset({"*", "?", "[", "]"})

    # Add --ignore flags for each exclude pattern
    for pattern in tool.exclude_patterns:
        # Skip patterns containing glob characters - pytest --ignore only works
        # with exact directory/file paths, not glob patterns
        if any(char in pattern for char in glob_chars):
            continue

        cmd.extend(["--ignore", option_path_value(pattern.removesuffix("/"))])


def build_check_command(
    tool: "PytestPlugin",
    files: list[str],
    fix: bool = False,
    options: dict[str, Any] | None = None,
) -> tuple[list[str], str | None]:
    """Build the pytest command.

    Args:
        tool: PytestPlugin instance.
        files: list[str]: List of files to test.
        fix: bool: Ignored for pytest (not applicable).
        options: Effective options for this invocation. Defaults to the
            plugin's persisted ``tool.options`` when omitted, so callers that
            do not merge per-invocation overrides keep their behaviour.

    Returns:
        tuple[list[str], str | None]: Tuple of (command arguments, auto junitxml path).
    """
    effective_options = tool.options if options is None else options

    cmd = build_base_command(tool)

    # Add verbosity options
    add_verbosity_options(cmd, effective_options)

    # Add output options and capture auto-enabled junitxml path
    auto_junitxml_path = add_output_options(cmd, effective_options)

    # Add parallel options
    add_parallel_options(cmd, effective_options)

    # Add coverage options
    add_coverage_options(cmd, effective_options)

    # Add plugin options (timeout, reruns, etc.)
    add_plugin_options(cmd, effective_options)

    # Add test mode options
    add_test_mode_options(cmd)

    # Add ignore options for exclude patterns
    add_ignore_options(cmd, tool)

    # Add files
    cmd.extend(files)

    return cmd, auto_junitxml_path
