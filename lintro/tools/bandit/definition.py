"""Bandit tool definition.

Bandit is a security linter designed to find common security issues in Python code.
It processes Python files, builds an AST, and runs security plugins against the
AST nodes to identify potential vulnerabilities.
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - used safely with shell disabled
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from loguru import logger

from lintro.enums.bandit_levels import (
    BanditConfidenceLevel,
    BanditSeverityLevel,
    normalize_bandit_confidence_level,
    normalize_bandit_severity_level,
)
from lintro.enums.capability import Cap
from lintro.enums.doc_url_template import DocUrlTemplate
from lintro.enums.tool_type import ToolType
from lintro.models.core.claim import Claim
from lintro.models.core.tool_outcome import Checked, NoFiles, TimedOut, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.bandit.bandit_issue import BanditIssue
from lintro.parsers.bandit.bandit_parser import parse_bandit_output
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.protocol import RULE, RUN, ToolDefinition
from lintro.plugins.registry import register_tool
from lintro.tools.core.incomplete_run import incomplete_run_result
from lintro.utils.config import _find_pyproject, load_bandit_config
from lintro.utils.option_paths import option_path_value

# Constants for Bandit configuration
# Full-repo scans with B404/B603/B607 enabled routinely exceed 30s in CI.
BANDIT_DEFAULT_TIMEOUT: int = 90
BANDIT_FILE_PATTERNS: list[str] = ["*.py", "*.pyi"]
BANDIT_OUTPUT_FORMAT: str = "json"
BANDIT_ALL_EXCLUDED_MESSAGE: str = (
    "No files to scan: Bandit's own configuration (exclude_dirs or --exclude) "
    "excludes every file given; none was inspected."
)


def _extract_bandit_json(raw_text: str) -> dict[str, Any]:
    """Extract Bandit's JSON object from mixed stdout/stderr text.

    Bandit may print informational lines and a progress bar alongside the
    JSON report. This helper locates the first opening brace and the last
    closing brace and attempts to parse the enclosed JSON object.

    Args:
        raw_text: Combined stdout+stderr text from Bandit.

    Returns:
        Parsed JSON object.

    Raises:
        json.JSONDecodeError: If JSON cannot be parsed.
        ValueError: If no JSON object boundaries or valid results list are found.
    """
    if not raw_text or not raw_text.strip():
        raise json.JSONDecodeError("Empty output", raw_text or "", 0)

    text: str = raw_text.strip()

    start: int = text.find("{")
    end: int = text.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise ValueError("Could not locate JSON object in Bandit output")

    json_str: str = text[start : end + 1]
    parsed: dict[str, Any] = json.loads(json_str)
    if not isinstance(parsed.get("results"), list):
        raise ValueError("Bandit output missing a valid 'results' list")
    return parsed


def _scanned_files(report: dict[str, Any], files: list[str]) -> list[str] | None:
    """Name the requested files Bandit's report shows it scanned.

    Bandit records per-file metrics, keyed by the path as given, for every
    file it scans, even an empty one. A file its own configuration excludes
    (``exclude_dirs`` in a config file, or ``--exclude``) has no entry, and
    the run still exits 0 with an empty ``errors`` list (#3388).

    Args:
        report: Bandit's parsed JSON report.
        files: Paths lintro passed to Bandit.

    Returns:
        The requested files with a metrics entry, or None when the report has
        no ``metrics`` object to read coverage from.
    """
    metrics = report.get("metrics")
    if not isinstance(metrics, dict):
        return None
    scanned = {os.path.normpath(str(key)) for key in metrics if key != "_totals"}
    return [file for file in files if os.path.normpath(file) in scanned]


#: Scan errors named individually before the rest are summarised as a count.
MAX_NAMED_SCAN_ERRORS: int = 10


def _scan_errors_reason(errors: list[Any]) -> str:
    """Name the files Bandit could not scan and why.

    Args:
        errors: Bandit's ``errors`` list, normally ``{filename, reason}`` dicts.

    Returns:
        A one-line reason for a single file, otherwise a header followed by
        one line per file, capped at ``MAX_NAMED_SCAN_ERRORS`` entries.
    """
    entries: list[str] = []
    for error in errors[:MAX_NAMED_SCAN_ERRORS]:
        if isinstance(error, dict):
            filename = str(error.get("filename") or "<unknown file>")
            reason = str(error.get("reason") or "no reason given")
            entries.append(f"{filename}: {reason}")
        else:
            entries.append(str(error))
    header = f"Bandit could not scan {len(errors)} file(s):"
    if len(errors) == 1:
        return f"{header} {entries[0]}"
    hidden = len(errors) - len(entries)
    lines = [header, *(f"  {entry}" for entry in entries)]
    if hidden:
        lines.append(f"  ... and {hidden} more")
    return "\n".join(lines)


def _dropped_records_reason(dropped: int) -> str:
    """Name the report records the parser could not read.

    Args:
        dropped: How many records of Bandit's ``results`` were skipped.

    Returns:
        A one-line reason saying the findings are incomplete.
    """
    return (
        f"Bandit reported {dropped} finding record(s) lintro could not parse; "
        "its findings are incomplete."
    )


def _failed_run_result(
    *,
    output: str,
    issues: list[BanditIssue] | None = None,
    parse_failures: int | None = None,
) -> ToolResult:
    """Build the result for a Bandit run that produced no complete verdict.

    Bandit could not run, printed no usable report, or reported files it
    could not scan. Neither the exit code nor a partial report proves which
    files were read, so inspection is unknown and the run can never update a
    severity baseline. The result is flagged as an execution failure, the way
    the import-linter, black, ruff and clippy plugins report theirs (#2371,
    #3352). Only findings Bandit really reported are kept; nothing synthetic
    is added for the failure itself.

    Args:
        output: Diagnostic text naming why the run is incomplete.
        issues: Findings parsed from a partial report, if any.
        parse_failures: Malformed report containers, or None when the report
            itself was well formed.

    Returns:
        A failed ToolResult flagged as an execution failure.
    """
    return incomplete_run_result(
        name="bandit",
        reason=output,
        issues=issues or (),
        parse_failures=parse_failures,
    )


@register_tool
@dataclass
class BanditPlugin(BaseToolPlugin):
    """Bandit security linter plugin.

    This plugin integrates Bandit with Lintro for finding common security
    issues in Python code.
    """

    # What _apply_native_config took from the discovered pyproject.toml, so
    # a configfile that selects another file can drop it (#3676).
    _native_options: dict[str, object] = field(
        default_factory=dict,
        init=False,
        repr=False,
    )
    _native_excludes: list[str] = field(
        default_factory=list,
        init=False,
        repr=False,
    )

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition.

        Returns:
            ToolDefinition containing tool metadata.
        """
        return ToolDefinition(
            name="bandit",
            description=(
                "Security linter that finds common security issues in Python code"
            ),
            can_fix=False,
            tool_type=ToolType.SECURITY,
            file_patterns=BANDIT_FILE_PATTERNS,
            claims=[
                Claim(
                    patterns=BANDIT_FILE_PATTERNS,
                    capabilities={Cap.CHECK},
                ),
            ],
            reads_tree=True,
            partitionable=True,
            native_configs=["pyproject.toml", ".bandit", "bandit.yaml"],
            version_command=["bandit", "--version"],
            min_version="1.7.0",
            default_options={
                "timeout": BANDIT_DEFAULT_TIMEOUT,
                "severity": None,
                "confidence": None,
                "tests": None,
                "skips": None,
                "profile": None,
                "configfile": None,
                "baseline": None,
                "ignore_nosec": False,
                "aggregate": "vuln",
                "verbose": False,
                "quiet": False,
            },
            default_timeout=BANDIT_DEFAULT_TIMEOUT,
            option_kinds={
                "timeout": RUN,
                "severity": RUN.because(
                    "a severity threshold that gates the run is lintro's policy",
                ),
                "confidence": RUN.because(
                    "a confidence threshold that gates the run is lintro's policy",
                ),
                "tests": RULE,
                "skips": RULE,
                "profile": RUN.because("selects a named test profile, a rule source"),
                "configfile": RUN.because(
                    "selects the native config file the tool loads",
                ),
                "baseline": RUN.because(
                    "a baseline of known findings is a gating input, not a rule",
                ),
                "ignore_nosec": RULE,
                "aggregate": RUN,
                "verbose": RUN,
                "quiet": RUN.because(
                    "lintro passes -q unless verbose is set, so this setting "
                    "changes nothing",
                    cli_only=True,
                ),
            },
        )

    def __post_init__(self) -> None:
        """Initialize the tool with configuration from pyproject.toml."""
        super().__post_init__()
        self._apply_native_config()

    def reset_options(self) -> None:
        """Reset options and re-apply native [tool.bandit] config.

        Overrides the base ``reset_options()`` so that native bandit
        configuration from pyproject.toml (skips, tests, severity, etc.)
        is preserved after the reset.  Without this, the base reset
        restores ``definition.default_options`` which has ``skips: None``,
        silently dropping the user's configured skip list.
        """
        super().reset_options()
        self._apply_native_config()

    def _apply_native_config(self) -> None:
        """Load and apply native [tool.bandit] config from pyproject.toml."""
        self._native_options = {}
        self._native_excludes = []
        try:
            bandit_config = load_bandit_config()
        except Exception as e:
            logger.warning(f"[bandit] Failed to load native config: {e}")
            return

        # Apply exclude_dirs
        if "exclude_dirs" in bandit_config:
            exclude_dirs = bandit_config["exclude_dirs"]
            if isinstance(exclude_dirs, list):
                for exclude_dir in exclude_dirs:
                    for pattern in (f"{exclude_dir}/*", f"{exclude_dir}/**/*"):
                        if pattern not in self.exclude_patterns:
                            self.exclude_patterns.append(pattern)
                            self._native_excludes.append(pattern)

        # Apply other options from configuration
        config_mapping = {
            "tests": "tests",
            "skips": "skips",
            "profile": "profile",
            "configfile": "configfile",
            "baseline": "baseline",
            "ignore_nosec": "ignore_nosec",
            "aggregate": "aggregate",
            "severity": "severity",
            "confidence": "confidence",
        }

        valid_aggregates = {"vuln", "file"}

        for config_key, option_key in config_mapping.items():
            if config_key in bandit_config:
                value = bandit_config[config_key]
                try:
                    if config_key == "severity" and value is not None:
                        value = normalize_bandit_severity_level(value).value
                    elif config_key == "confidence" and value is not None:
                        value = normalize_bandit_confidence_level(value).value
                    elif config_key in ("skips", "tests") and isinstance(
                        value,
                        list,
                    ):
                        value = ",".join(value)
                    elif config_key == "aggregate" and value not in valid_aggregates:
                        logger.warning(
                            f"[bandit] Invalid native aggregate value: {value!r}",
                        )
                        continue
                except (ValueError, TypeError) as e:
                    logger.warning(
                        f"[bandit] Invalid native config for {config_key}: {e}",
                    )
                    continue
                self.options[option_key] = value
                self._native_options[option_key] = value

    def _drop_discovered_config(self, configfile: str) -> None:
        """Forget discovered [tool.bandit] settings when another file is chosen.

        Bandit reads its rules from the ``-c`` file. Settings lintro took from
        the discovered ``pyproject.toml`` would otherwise ride along as
        ``-t``/``-s`` flags and file exclusions the selected file never asked
        for. Values set explicitly since are kept.

        Args:
            configfile: The config file the run selects.
        """
        discovered = _find_pyproject()
        if discovered is not None and (
            Path(configfile).resolve() == Path(discovered).resolve()
        ):
            return
        defaults = self.definition.default_options
        # Only keys still inherited from the discovered file are dropped;
        # set_options removes a key from _native_options once it is set
        # explicitly, even to the same value.
        for key in self._native_options:
            self.options[key] = defaults.get(key)
        self.exclude_patterns = [
            pattern
            for pattern in self.exclude_patterns
            if pattern not in self._native_excludes
        ]
        self._native_options = {}
        self._native_excludes = []

    def set_options(
        self,
        severity: str | None = None,
        confidence: str | None = None,
        tests: str | None = None,
        skips: str | None = None,
        profile: str | None = None,
        configfile: str | None = None,
        baseline: str | None = None,
        ignore_nosec: bool | None = None,
        aggregate: str | None = None,
        verbose: bool | None = None,
        quiet: bool | None = None,
        **kwargs: Any,
    ) -> None:
        """Set Bandit-specific options.

        Args:
            severity: Minimum severity level (LOW, MEDIUM, HIGH).
            confidence: Minimum confidence level (LOW, MEDIUM, HIGH).
            tests: Comma-separated list of test IDs to run.
            skips: Comma-separated list of test IDs to skip.
            profile: Profile to use.
            configfile: Path to config file.
            baseline: Path to baseline report for comparison.
            ignore_nosec: Ignore # nosec comments.
            aggregate: Aggregate by vulnerability or file.
            verbose: Verbose output.
            quiet: Quiet mode.
            **kwargs: Other tool options.

        Raises:
            ValueError: If an option value is invalid.
        """
        if severity is not None:
            severity = normalize_bandit_severity_level(severity).value

        if confidence is not None:
            confidence = normalize_bandit_confidence_level(confidence).value

        if aggregate is not None:
            valid_aggregates = ["vuln", "file"]
            if aggregate not in valid_aggregates:
                raise ValueError(f"aggregate must be one of {valid_aggregates}")

        # Dropping discovered settings happens before the base class
        # validates timeout and the other shared options; snapshot the state
        # so a rejected update leaves the plugin as it was (#3676).
        snapshot = (
            dict(self.options),
            list(self.exclude_patterns),
            self.include_venv,
            dict(self._native_options),
            list(self._native_excludes),
        )
        applied = False
        try:
            self._apply_explicit_options(
                configfile=configfile,
                options={
                    "severity": severity,
                    "confidence": confidence,
                    "tests": tests,
                    "skips": skips,
                    "profile": profile,
                    "configfile": configfile,
                    "baseline": baseline,
                    "ignore_nosec": ignore_nosec,
                    "aggregate": aggregate,
                    "verbose": verbose,
                    "quiet": quiet,
                },
                extra=kwargs,
            )
            applied = True
        finally:
            if not applied:
                (
                    self.options,
                    self.exclude_patterns,
                    self.include_venv,
                    self._native_options,
                    self._native_excludes,
                ) = snapshot

    def _apply_explicit_options(
        self,
        *,
        configfile: str | None,
        options: dict[str, Any],
        extra: dict[str, Any],
    ) -> None:
        """Apply validated bandit options and record their provenance.

        Args:
            configfile: Selected native config file, if given.
            options: Bandit-specific options; None means not given.
            extra: Shared options such as ``timeout``.
        """
        if configfile is not None:
            self._drop_discovered_config(str(configfile))

        options = {k: v for k, v in options.items() if v is not None}
        super().set_options(**options, **extra)
        # An explicitly set option is no longer inherited from the discovered
        # pyproject.toml, so a later configfile must not drop it (#3676).
        explicit = {*options, *extra}
        self._native_options = {
            key: value
            for key, value in self._native_options.items()
            if key not in explicit
        }
        patterns = extra.get("exclude_patterns")
        if isinstance(patterns, list):
            self._native_excludes = [
                pattern for pattern in self._native_excludes if pattern not in patterns
            ]

    def _build_check_command(self, files: list[str]) -> list[str]:
        """Build the bandit check command.

        Args:
            files: List of files to check.

        Returns:
            List of command arguments.
        """
        cmd: list[str] = self._get_executable_command("bandit") + ["-r"]

        severity_opt = self.options.get("severity")
        if severity_opt is not None:
            severity = normalize_bandit_severity_level(str(severity_opt))
            if severity == BanditSeverityLevel.LOW:
                cmd.append("-l")
            elif severity == BanditSeverityLevel.MEDIUM:
                cmd.extend(["-ll"])
            elif severity == BanditSeverityLevel.HIGH:
                cmd.extend(["-lll"])

        confidence_opt = self.options.get("confidence")
        if confidence_opt is not None:
            confidence = normalize_bandit_confidence_level(str(confidence_opt))
            if confidence == BanditConfidenceLevel.LOW:
                cmd.append("-i")
            elif confidence == BanditConfidenceLevel.MEDIUM:
                cmd.extend(["-ii"])
            elif confidence == BanditConfidenceLevel.HIGH:
                cmd.extend(["-iii"])

        tests_opt = self.options.get("tests")
        if tests_opt is not None:
            cmd.extend(["-t", str(tests_opt)])

        skips_opt = self.options.get("skips")
        if skips_opt is not None:
            cmd.extend(["-s", str(skips_opt)])

        profile_opt = self.options.get("profile")
        if profile_opt is not None:
            cmd.extend(["-p", str(profile_opt)])

        configfile_opt = self.options.get("configfile")
        if configfile_opt is not None:
            cmd.extend(["-c", option_path_value(str(configfile_opt))])

        baseline_opt = self.options.get("baseline")
        if baseline_opt is not None:
            cmd.extend(["-b", option_path_value(str(baseline_opt))])

        if self.options.get("ignore_nosec"):
            cmd.append("--ignore-nosec")

        aggregate_opt = self.options.get("aggregate")
        if aggregate_opt is not None:
            cmd.extend(["-a", str(aggregate_opt)])

        # Output format
        cmd.extend(["-f", BANDIT_OUTPUT_FORMAT])

        # Exactly one verbosity flag: bandit rejects -v together with -q.
        # Without verbose, -q keeps log lines out of the output lintro parses,
        # so the quiet option cannot turn it off (#3676).
        cmd.append("-v" if self.options.get("verbose") else "-q")

        # Add files
        cmd.extend(files)

        return cmd

    def doc_url(self, code: str) -> str | None:
        """Return Bandit documentation URL for the given code.

        Returns the plugins index page. Individual plugin page slugs do not
        follow a deterministic pattern so we link to the index instead.

        Args:
            code: Bandit code (e.g., "B101").

        Returns:
            URL to the Bandit plugins index page, or None if code is empty.
        """
        if code:
            return DocUrlTemplate.BANDIT
        return None

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Check files with Bandit for security issues.

        Args:
            paths: List of file or directory paths to check.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with check results.
        """
        # Use shared preparation for version check, path validation, file discovery
        ctx = self.prepare(paths, options)
        if isinstance(ctx, ToolResult):
            return ctx

        # Use absolute paths to avoid running from inside Python package directories.
        # When bandit runs from inside lintro/, it may trigger imports that corrupt
        # the JSON output with loguru messages.
        cmd: list[str] = self._build_check_command(files=ctx.files)
        logger.debug(f"[bandit] Running: {' '.join(cmd[:10])}...")

        output: str
        stderr_output: str = ""
        execution_failure: bool = False
        returncode: int | None = None
        try:
            # The argv carries repository file names, so it goes through the
            # same validation as every other launch (a batch-file Bandit must
            # never receive cmd.exe metacharacters, #3486). A refusal is kept
            # on ``command_refusal`` and reported as an execution failure.
            self._validate_subprocess_command(cmd)
            # Run subprocess directly to capture stdout and stderr separately.
            # Bandit outputs JSON to stdout, but stderr may contain info/warning
            # messages that would corrupt JSON parsing if combined.
            result = subprocess.run(  # nosec B603 - cmd is validated
                cmd,
                capture_output=True,
                text=True,
                timeout=ctx.timeout,
                # Don't set cwd - use absolute paths instead to avoid
                # running from inside Python package directories
            )
            # Use only stdout for JSON parsing
            returncode = result.returncode
            output = (result.stdout or "").strip()
            stderr_output = (result.stderr or "").strip()
            # Log stderr for debugging if present
            if stderr_output:
                logger.debug(f"[bandit] stderr: {stderr_output[:500]}")
        except subprocess.TimeoutExpired:
            timeout_msg = (
                f"Bandit execution timed out ({ctx.timeout}s limit exceeded).\n\n"
                "This may indicate:\n"
                "  - Large codebase taking too long to process\n"
                "  - Need to increase timeout via --tool-options bandit:timeout=N"
            )
            return ToolResult.from_outcome(
                ToolOutcome(execution=TimedOut(timeout_msg)),
                name=self.definition.name,
            )
        except (OSError, ValueError, RuntimeError) as e:
            logger.error(f"Failed to run Bandit: {e}")
            output = f"Bandit failed: {e}"
            execution_failure = True

        # Parse the JSON output
        try:
            # Handle "no files found" case - bandit outputs this to stderr, not stdout
            if (
                "No .py/.pyi files found" in output
                or "No .py/.pyi files found" in stderr_output
            ):
                # Informational, non-JSON output. Keep ``output`` empty so the
                # display layer never routes this through the JSON parser and
                # emits parse-error noise for a clean, zero-issue pass (#1534).
                logger.debug("[bandit] No .py/.pyi files found to check")
                return ToolResult.from_outcome(
                    ToolOutcome(execution=NoFiles()),
                    name=self.definition.name,
                    output=None,
                )

            if ("{" not in output or "}" not in output) and execution_failure:
                return _failed_run_result(output=output)

            # Bandit in JSON mode always prints a report, even for an empty
            # directory, and lintro never runs it without files. Empty stdout
            # is therefore no report at all, whatever the exit code, and
            # cannot prove a clean pass or any inspection (#3352).
            if not output:
                return _failed_run_result(
                    output=(
                        stderr_output
                        or f"Bandit printed no report (exit {returncode})."
                    ),
                )

            bandit_data = _extract_bandit_json(raw_text=output)
            issues = parse_bandit_output(bandit_data)
            errors = bandit_data.get("errors", [])

            # ``errors`` lists the files Bandit could not scan. Any other
            # container (``null``, a string, an object) is a malformed
            # report, not a clean one: count it as a parse failure (#3352).
            if not isinstance(errors, list):
                logger.error(
                    f"Bandit 'errors' must be a list, got {type(errors).__name__}",
                )
                return _failed_run_result(
                    output=output,
                    issues=issues,
                    parse_failures=1,
                )

            # The parser skips malformed records; each one is a parse failure.
            # Count them before any "no files" decision, which would otherwise
            # hide a report whose only records were dropped (#2400).
            # ``_extract_bandit_json`` guarantees ``results`` is a list.
            dropped = len(bandit_data["results"]) - len(issues)

            # Files Bandit could not scan, records the parser had to drop, or
            # a run that failed to execute leave the findings incomplete and
            # the inspected set unknown. Scan errors and drops are named
            # rather than dumping the whole report.
            if errors or dropped or execution_failure:
                reasons = [_scan_errors_reason(errors)] if errors else []
                if dropped:
                    reasons.append(_dropped_records_reason(dropped))
                return _failed_run_result(
                    output=output if execution_failure else "\n".join(reasons),
                    issues=issues,
                    parse_failures=dropped,
                )

            # A clean report whose metrics name none of the requested files
            # scanned nothing: Bandit's own configuration excluded them all,
            # so the run is "no files", never an inspection (#3388).
            scanned = _scanned_files(bandit_data, ctx.files)
            if not issues and scanned == []:
                logger.debug("[bandit] Bandit's configuration excluded every file")
                return ToolResult.from_outcome(
                    ToolOutcome(execution=NoFiles()),
                    name=self.definition.name,
                    output=BANDIT_ALL_EXCLUDED_MESSAGE,
                )
            # Bandit's own metrics name the files it scanned (#3578).
            self._record_checked(scanned or ())

            # Every record parsed and every file was scanned: the findings
            # are complete and can be baselined.
            return ToolResult.from_outcome(
                ToolOutcome(
                    # Findings fail the check, as in most tools; the exit code
                    # already failed on them.
                    execution=Checked(success=not issues, inspected_files=True),
                    issues_count=len(issues),
                ),
                name=self.definition.name,
                output=None,
                issues=issues,
                parse_failures_count=0,
                findings_complete=True,
            )

        except (json.JSONDecodeError, ValueError) as e:
            # Bandit is a security scanner: unparseable output must never be
            # reported as a clean pass (see #1044).
            logger.error(f"Failed to parse bandit output: {e}")
            return _failed_run_result(
                output=(output or f"Failed to parse bandit output: {e!s}"),
                parse_failures=1,
            )

    def fix(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Bandit cannot fix issues, only report them.

        Args:
            paths: List of file or directory paths to fix.
            options: Tool-specific options.

        Returns:
            ToolResult: Never returns, always raises NotImplementedError.

        Raises:
            NotImplementedError: Bandit does not support fixing issues.
        """
        raise NotImplementedError(
            "Bandit cannot automatically fix security issues. Run 'lintro check' to "
            "see issues.",
        )
