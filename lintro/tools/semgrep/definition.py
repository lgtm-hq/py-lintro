"""Semgrep tool definition.

Semgrep is a fast, open-source static analysis tool for finding bugs and
enforcing code standards. It supports 30+ languages using pattern-based rules
and is commonly used for security scanning and code quality enforcement.
"""

from __future__ import annotations

import json
import warnings
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import quote as url_quote

from loguru import logger

from lintro._tool_versions import get_min_version
from lintro.enums.capability import Cap
from lintro.enums.doc_url_template import DocUrlTemplate
from lintro.enums.semgrep_enums import (
    SemgrepIncompleteMode,
    SemgrepMetrics,
    SemgrepSeverity,
    normalize_semgrep_severity,
)
from lintro.enums.tool_name import ToolName
from lintro.enums.tool_type import ToolType
from lintro.models.core.check_plan import CheckPlan, PlannedCommand
from lintro.models.core.claim import Claim
from lintro.models.core.tool_outcome import Checked, Skipped, TimedOut, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.semgrep.semgrep_parser import parse_semgrep_output
from lintro.plugins.base import BaseToolPlugin, PreparedExecution
from lintro.plugins.protocol import RUN, ToolDefinition, no_native_home
from lintro.plugins.registry import register_tool
from lintro.rules import resolve_rule_pack, rule_pack_info, validate_rule_packs
from lintro.tools.core.option_validators import (
    filter_none_options,
    normalize_str_or_list,
    validate_list,
)
from lintro.tools.core.readable_paths import with_unread_paths
from lintro.tools.semgrep.batching import (
    BatchedScan,
    BatchRun,
    confirmed_scanned,
    run_batches,
    split_batches,
    summarize_batches,
)
from lintro.tools.semgrep.coverage import (
    SemgrepError,
    apply_coverage,
    parse_semgrep_error,
    read_fixpoint_timeouts,
)
from lintro.tools.semgrep.rule_source import (
    RuleSource,
    resolve_rule_source,
    semgrep_native_config,
    validate_config,
)
from lintro.tools.semgrep.scan_root import hidden_pack_targets
from lintro.tools.semgrep.size_limit import (
    SizeFilter,
    drop_oversized_files,
    only_oversized_reason,
    parse_size,
    size_note,
)
from lintro.tools.semgrep.symlinks import (
    SymlinkFilter,
    classify_links,
    drop_symlinked_files,
    only_links_reason,
    symlink_note,
)
from lintro.utils.tool_metadata import with_tool_notes
from lintro.utils.url_redaction import redact_argv, scrub_urls

# Constants for Semgrep configuration
SEMGREP_DEFAULT_TIMEOUT: int = 300  # Semgrep needs more time on larger codebases
SEMGREP_FILE_PATTERNS: list[str] = [
    "*.py",
    "*.js",
    "*.ts",
    "*.jsx",
    "*.tsx",
    "*.go",
    "*.java",
    "*.rb",
    "*.php",
    "*.c",
    "*.cpp",
    "*.rs",
]
SEMGREP_OUTPUT_FORMAT: str = "json"
# The config option's default. It is not passed to Semgrep: an unset config
# falls through SEMGREP_RULES and local configs to Semgrep's own default (#3614).
SEMGREP_DEFAULT_CONFIG: str = "auto"
_TIMEOUT_THRESHOLD_DEPRECATION = (
    "semgrep option timeout_threshold is deprecated and will be removed in a "
    "future major release; it sets Semgrep's per-rule --timeout, so use "
    "rule_timeout instead (rule_timeout_threshold sets --timeout-threshold)."
)


def _validate_non_negative_int(value: object, name: str) -> None:
    """Reject a set value that is not a non-negative integer.

    Args:
        value: Option value, or None when unset.
        name: Option name for the error message.

    Raises:
        ValueError: If the value is set and not a non-negative integer.
    """
    if value is not None and (
        not isinstance(value, int) or isinstance(value, bool) or value < 0
    ):
        raise ValueError(f"{name} must be a non-negative integer")


def _validate_native_options(
    current: dict[str, object],
    updates: dict[str, Any],
) -> None:
    """Validate and normalize Semgrep passthrough options in place.

    Args:
        current: Options already set on the plugin.
        updates: Options being set now; normalized values replace raw ones.

    Raises:
        ValueError: If a value is invalid, or the deprecated
            ``timeout_threshold`` conflicts with ``rule_timeout``.
    """
    for name in ("rule_timeout", "rule_timeout_threshold", "timeout_threshold"):
        _validate_non_negative_int(updates.get(name), name)
    if updates.get("timeout_threshold") is not None:
        warnings.warn(_TIMEOUT_THRESHOLD_DEPRECATION, DeprecationWarning, stacklevel=3)
        logger.warning(_TIMEOUT_THRESHOLD_DEPRECATION)
    alias = updates.get("timeout_threshold", current.get("timeout_threshold"))
    rule_timeout = updates.get("rule_timeout", current.get("rule_timeout"))
    if alias is not None and rule_timeout is not None and alias != rule_timeout:
        raise ValueError(
            f"semgrep options timeout_threshold ({alias}) and rule_timeout "
            f"({rule_timeout}) disagree; timeout_threshold is a deprecated "
            "alias for rule_timeout, so set only rule_timeout",
        )
    if "exclude_rule" in updates:
        rules = normalize_str_or_list(updates["exclude_rule"], "exclude_rule")
        if rules is not None and not all(rule.strip() for rule in rules):
            raise ValueError("exclude_rule entries must be non-empty rule ids")
        updates["exclude_rule"] = rules
    # Only the type is checked here. An unparseable size fails the run in
    # check(), as it did when Semgrep rejected it, instead of being dropped as
    # an invalid YAML value and scanning with no limit (#3650).
    size = updates.get("max_target_bytes")
    if size is not None:
        if isinstance(size, bool) or not isinstance(size, int | str):
            raise ValueError(
                "max_target_bytes must be an integer or a size string such as "
                "'1.5MB' or '512KiB'",
            )
        if isinstance(size, str) and not size.strip():
            raise ValueError("max_target_bytes must not be empty")
    metrics = updates.get("metrics")
    if metrics is not None:
        # YAML reads an unquoted on/off as a boolean.
        if isinstance(metrics, bool):
            metrics = SemgrepMetrics.ON.value if metrics else SemgrepMetrics.OFF.value
        if not isinstance(metrics, str) or metrics.lower() not in set(SemgrepMetrics):
            raise ValueError("metrics must be one of: auto, on, off")
        updates["metrics"] = SemgrepMetrics(metrics.lower()).value


def _native_flag_args(options: dict[str, object], uses_auto: bool) -> list[str]:
    """Build the Semgrep passthrough flags lintro does not interpret itself.

    Args:
        options: Validated plugin options.
        uses_auto: Whether the run loads the registry ``auto`` ruleset,
            whichever source selected it.

    Returns:
        Flag arguments; Semgrep's own defaults (and ``SEMGREP_TIMEOUT``)
        apply to every option left unset.

    Raises:
        ValueError: If metrics are off while ``auto`` config is selected.
    """
    args: list[str] = []
    rule_timeout = options.get("rule_timeout")
    if rule_timeout is None:
        rule_timeout = options.get("timeout_threshold")
    if rule_timeout is not None:
        args.extend(["--timeout", str(rule_timeout)])
    threshold = options.get("rule_timeout_threshold")
    if threshold is not None:
        args.extend(["--timeout-threshold", str(threshold)])
    exclude_rules = options.get("exclude_rule")
    if isinstance(exclude_rules, list):
        for rule in exclude_rules:
            args.extend(["--exclude-rule", str(rule)])
    # max_target_bytes is not passed: Semgrep ignores it for the files lintro
    # names, so lintro applies it to the target list instead (#3650).
    metrics = options.get("metrics")
    if metrics is not None:
        if metrics == SemgrepMetrics.OFF and uses_auto:
            raise ValueError(
                "semgrep options conflict: metrics=off cannot be combined with "
                "config=auto, because Semgrep fetches auto rules from its "
                "registry only with metrics enabled; auto applies when it is "
                "configured, listed in SEMGREP_RULES, or nothing else selects "
                "rules. Set config or SEMGREP_RULES to a ruleset or rule file, "
                "add a .semgrep.yml, or set metrics to auto or on",
            )
        args.extend(["--metrics", str(metrics)])
    return args


def _scrub(text: str | None, remote_urls: tuple[str, ...]) -> str | None:
    """Scrub rule URLs from text a result shows, leaving None as is.

    Args:
        text: Displayed result text, such as failure output.
        remote_urls: The rule URLs Semgrep was given.

    Returns:
        The text with each URL and its access-granting parts removed.
    """
    return scrub_urls(text, remote_urls) if text and remote_urls else text


def _restore_pack_rule_ids(data: dict[str, Any], packs: list[str]) -> None:
    """Remove installation-path prefixes only from marked, shipped rule IDs.

    Args:
        data: Semgrep report to normalize before parsing issue objects.
        packs: Enabled packs whose YAML defines the eligible rule IDs.
    """
    results = data.get("results")
    if not isinstance(results, list):
        return
    # User rules can copy the metadata marker; the shipped YAML owns the IDs.
    # A native rule copying both the marker and an exact shipped ID is still
    # reported, only under the shipped ID. That is cosmetic, so Lintro does not
    # also verify the path prefix Semgrep derives from each config (#3353).
    shipped_ids = {pack: rule_pack_info(pack).rule_ids for pack in packs}
    for result in results:
        if not isinstance(result, dict):
            continue
        extra = result.get("extra")
        metadata = extra.get("metadata") if isinstance(extra, dict) else None
        pack = metadata.get("lintro_rule_pack") if isinstance(metadata, dict) else None
        check_id = result.get("check_id")
        if (
            not isinstance(pack, str)
            or pack not in packs
            or not isinstance(check_id, str)
        ):
            continue
        namespace = "lintro." + pack.replace("/", ".") + "."
        prefix, marker, suffix = check_id.rpartition(namespace)
        if marker + suffix in shipped_ids[pack] and (
            not prefix or prefix.endswith(".")
        ):
            result["check_id"] = marker + suffix


def _failure_output(
    output: str,
    *,
    complete: bool,
    parse_failures: int,
) -> str | None:
    """Return the output kept on a Semgrep result.

    Args:
        output: Semgrep's own output.
        complete: Whether the scan produced a complete verdict.
        parse_failures: Report entries the parser could not read.

    Returns:
        None for a complete scan. Otherwise the output, led by a reason line
        when entries were dropped, so the one-line digest names the drops
        instead of quoting the start of the JSON report (#2400).
    """
    if complete:
        return None
    if not parse_failures:
        return output
    return (
        f"Semgrep reported {parse_failures} record(s) lintro could not parse; "
        f"its findings are incomplete.\n{output}"
    )


def _withhold_hidden(result: ToolResult, warning: str | None) -> ToolResult:
    """Fail a result whose directory-scoped packs could not see some targets.

    Args:
        result: The parsed Semgrep result.
        warning: Why some targets were hidden from a pack, or None.

    Returns:
        ``result`` unchanged without a warning, else an incomplete result
        that keeps its findings and names the hidden files first.
    """
    if warning is None:
        return result
    logger.warning(warning)
    return with_unread_paths(result=result, reason=warning)


def _has_unclosed_array(prefix: str) -> bool:
    """Check for an array still open before the report's first brace.

    Args:
        prefix: Text preceding the report object.

    Returns:
        Whether an opening bracket remains outside quoted array strings.
    """
    depth = 0
    in_string = False
    escaped = False
    for char in prefix:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"' and depth:
            in_string = True
        elif char == "[":
            depth += 1
        elif char == "]" and depth:
            depth -= 1
    return depth > 0


def _extract_semgrep_json(raw_text: str) -> dict[str, Any]:
    """Extract Semgrep's JSON object from mixed stdout/stderr text.

    Semgrep may print informational lines alongside the JSON report.
    This helper locates the first opening brace and the last closing brace
    and attempts to parse the enclosed JSON object.

    Args:
        raw_text: Combined stdout+stderr text from Semgrep.

    Returns:
        Parsed JSON object.

    Raises:
        json.JSONDecodeError: If JSON cannot be parsed.
        ValueError: If no JSON object boundaries are found or an array wraps it.
    """
    if not raw_text or not raw_text.strip():
        raise json.JSONDecodeError("Empty output", raw_text or "", 0)

    text: str = raw_text.strip()

    # Quick path: if the entire text is JSON
    if text.startswith("{") and text.endswith("}"):
        result: dict[str, Any] = json.loads(text)
        return result

    start: int = text.find("{")
    end: int = text.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise ValueError("Could not locate JSON object in Semgrep output")

    # Balanced status prefixes are allowed; complete or truncated array wrappers
    # leave an opening bracket before the object and must not be sliced away.
    if _has_unclosed_array(text[:start]):
        raise ValueError("Semgrep output must be a JSON object, got an array")

    json_str: str = text[start : end + 1]
    parsed: dict[str, Any] = json.loads(json_str)
    return parsed


def _extract_semgrep_errors(
    data: dict[str, Any],
    remote_urls: tuple[str, ...] = (),
) -> tuple[list[SemgrepError], int]:
    """Extract error entries and count malformed containers or entries.

    Args:
        data: Parsed Semgrep report.
        remote_urls: Rule URLs to scrub from each entry.

    Returns:
        The parsed error entries and the number of error parse failures.
    """
    raw_errors = data.get("errors", [])
    if not isinstance(raw_errors, list):
        return [], 1
    errors = [
        parse_semgrep_error(error, remote_urls=remote_urls)
        for error in raw_errors
        if isinstance(error, dict)
    ]
    return errors, len(raw_errors) - len(errors)


def _validate_incomplete_mode(updates: dict[str, Any]) -> None:
    """Validate and normalize the ``incomplete`` option in place.

    Args:
        updates: Options being set now; a valid value is lowercased.

    Raises:
        ValueError: If the value is not ``fail`` or ``warn``.
    """
    mode = updates.get("incomplete")
    if mode is None:
        return
    value = mode.strip().lower() if isinstance(mode, str) else None
    if value not in set(SemgrepIncompleteMode):
        raise ValueError("semgrep option incomplete must be one of: fail, warn")
    updates["incomplete"] = SemgrepIncompleteMode(value).value


@dataclass(frozen=True)
class _ScanPlan:
    """What one Semgrep check is about to run.

    Attributes:
        prepared: Shared preparation result.
        source: The rules the scan loads.
        prefix: Every flag, without file operands.
        targets: Discovered files after dropping symlinks.
        sized: Those files after dropping oversized ones; Semgrep's operands.
    """

    prepared: PreparedExecution
    source: RuleSource
    prefix: list[str]
    targets: SymlinkFilter
    sized: SizeFilter


@register_tool
@dataclass
class SemgrepPlugin(BaseToolPlugin):
    """Semgrep static analysis and security scanning plugin.

    This plugin integrates Semgrep with Lintro for finding security
    vulnerabilities and enforcing code standards across multiple languages.
    """

    _config_explicit: bool = field(default=False, init=False, repr=False)
    # The definition for the last pack selection seen, keyed by that raw list.
    _definition_cache: tuple[tuple[str, ...], ToolDefinition] | None = field(
        default=None,
        init=False,
        repr=False,
        compare=False,
    )

    def _reset_execution_state(self) -> None:
        """Restore implicit configuration selection when options are reset."""
        self._config_explicit = False

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition, rebuilt only when ``rule_packs`` changes.

        Returns:
            ToolDefinition containing tool metadata.
        """
        selected = self.options.get("rule_packs", [])
        key = tuple(selected) if isinstance(selected, list) else None
        cached = self._definition_cache
        if key is not None and cached is not None and cached[0] == key:
            return cached[1]
        definition = self._build_definition(validate_rule_packs(selected))
        if key is not None:
            self._definition_cache = (key, definition)
        return definition

    def _build_definition(self, packs: list[str]) -> ToolDefinition:
        """Build the tool definition for a validated pack selection.

        Args:
            packs: Validated, enabled pack names.

        Returns:
            ToolDefinition containing tool metadata.
        """
        # Generic script rules include Makefiles and extensionless scripts.
        # Discovery matches basenames only; let the pack's paths.include apply
        # its precise directory globs after opt-in instead of losing those files.
        # Every file then also reaches any other config in the same Semgrep run.
        widen = any(rule_pack_info(name).discover_all_files for name in packs)
        file_patterns = ["*"] if widen else SEMGREP_FILE_PATTERNS
        return ToolDefinition(
            name="semgrep",
            description=(
                "Fast, open-source static analysis tool for finding bugs "
                "and enforcing code standards"
            ),
            can_fix=False,
            tool_type=ToolType.LINTER | ToolType.SECURITY,
            file_patterns=file_patterns,
            claims=[
                Claim(
                    patterns=file_patterns,
                    capabilities={Cap.CHECK},
                ),
            ],
            reads_tree=True,
            partitionable=True,
            # Registry rules (Semgrep's default auto) change upstream.
            incremental_cacheable=False,
            native_configs=[".semgrep.yaml", ".semgrep.yml", ".semgrep/"],
            version_command=["semgrep", "--version"],
            min_version=get_min_version(ToolName.SEMGREP),
            default_options={
                "timeout": SEMGREP_DEFAULT_TIMEOUT,
                "config": SEMGREP_DEFAULT_CONFIG,
                "rule_packs": [],
                "exclude": None,
                "include": None,
                "severity": None,
                "rule_timeout": None,
                "rule_timeout_threshold": None,
                "timeout_threshold": None,
                "exclude_rule": None,
                "max_target_bytes": None,
                "metrics": None,
                "incomplete": SemgrepIncompleteMode.FAIL.value,
                "jobs": None,
                "verbose": False,
                "quiet": False,
            },
            default_timeout=SEMGREP_DEFAULT_TIMEOUT,
            option_kinds={
                "timeout": RUN,
                "config": RUN.because(
                    "selects the rule source: auto, a registry pack or a file",
                ),
                "rule_packs": RUN.because(
                    "selects packaged rules; set by tools.semgrep.rule_packs",
                ),
                "exclude": RUN.because("scopes the files lintro hands the tool"),
                "include": RUN.because("scopes the files lintro hands the tool"),
                "severity": RUN.because(
                    "a severity threshold that gates the run is lintro's policy",
                ),
                "rule_timeout": RUN,
                "rule_timeout_threshold": RUN,
                "timeout_threshold": RUN.because("deprecated alias of rule_timeout"),
                "exclude_rule": no_native_home(
                    "no semgrep config file can drop a rule from a registry pack",
                ),
                "max_target_bytes": RUN,
                "metrics": RUN,
                "incomplete": RUN.because(
                    "failure policy for a scan Semgrep could not complete",
                ),
                "jobs": RUN,
                "verbose": RUN,
                "quiet": RUN,
            },
        )

    def set_options(
        self,
        config: str | list[str] | None = None,
        exclude: list[str] | None = None,
        include: list[str] | None = None,
        severity: str | SemgrepSeverity | None = None,
        timeout_threshold: object = None,
        jobs: object = None,
        verbose: bool | None = None,
        quiet: bool | None = None,
        **kwargs: Any,
    ) -> None:
        """Set Semgrep-specific options.

        Args:
            config: Rule source, or a list of them, each passed as its own
                ``--config`` (auto, p/python, a rule file or directory). Set,
                it takes precedence over ``SEMGREP_RULES`` and the
                repository's ``.semgrep*`` configs.
            exclude: Patterns to exclude from scanning.
            include: Patterns to include in scanning.
            severity: Minimum severity level (INFO, WARNING, ERROR).
            timeout_threshold: Deprecated alias for ``rule_timeout``; it has
                always set Semgrep's per-rule ``--timeout``.
            jobs: Number of parallel jobs.
            verbose: Verbose output.
            quiet: Quiet mode.
            **kwargs: Other tool options: ``rule_packs`` (a list of packaged
                language/pack names, listed by ``list-tools --rules``),
                ``rule_timeout`` (``--timeout``, seconds per rule per file),
                ``rule_timeout_threshold`` (``--timeout-threshold``, rule
                timeouts before a file is skipped), ``exclude_rule`` (rule ids
                for ``--exclude-rule``), ``max_target_bytes`` (files larger
                than this are not handed to Semgrep; lintro applies it with
                Semgrep's size grammar), ``metrics`` (``--metrics``) and
                ``incomplete`` (``fail``, the default, fails a scan Semgrep
                could not fully complete; ``warn`` reports it as a note).

        Raises:
            ValueError: If an option value is invalid.
        """
        config = validate_config(config)
        validate_list(exclude, "exclude")
        validate_list(include, "include")
        if "rule_packs" in kwargs:
            kwargs["rule_packs"] = validate_rule_packs(kwargs["rule_packs"])

        severity_str: str | None = None
        if severity is not None:
            severity_str = normalize_semgrep_severity(severity).name

        if timeout_threshold is not None:
            kwargs["timeout_threshold"] = timeout_threshold
        _validate_native_options(self.options, kwargs)
        _validate_incomplete_mode(kwargs)

        if jobs is not None and (not isinstance(jobs, int) or jobs < 1):
            raise ValueError("jobs must be a positive integer")

        options = filter_none_options(
            config=config,
            exclude=exclude,
            include=include,
            severity=severity_str,
            jobs=jobs,
            verbose=verbose,
            quiet=quiet,
        )
        super().set_options(**options, **kwargs)
        if config is not None:
            self._config_explicit = True

    def _rule_source(self, cwd: str | None) -> RuleSource:
        """Resolve the rules this scan loads (see ``rule_source``).

        Args:
            cwd: Directory Semgrep runs from.

        Returns:
            The rule source and its ``--config`` arguments.
        """
        packs = validate_rule_packs(self.options.get("rule_packs", []))
        return resolve_rule_source(
            config=self.options.get("config"),
            config_explicit=self._config_explicit,
            packs=packs,
            pack_paths=[str(resolve_rule_pack(name)) for name in packs],
            cwd=cwd,
        )

    def _build_check_command(
        self,
        files: list[str],
        cwd: str | None = None,
        source: RuleSource | None = None,
    ) -> list[str]:
        """Build the semgrep check command.

        Args:
            files: List of files to check.
            cwd: Directory Semgrep runs from, where local configs are found.
            source: Rules already resolved for this scan; resolved from
                ``cwd`` when omitted.

        Returns:
            List of command arguments. A ``ValueError`` from the native flag
            builder propagates when metrics are off with ``auto`` rules.
        """
        cmd: list[str] = self._get_executable_command("semgrep") + ["scan"]

        # Output format - always use JSON for reliable parsing
        cmd.extend([f"--{SEMGREP_OUTPUT_FORMAT}"])

        # Rule sources; none when Semgrep reads SEMGREP_RULES or its default.
        if source is None:
            source = self._rule_source(cwd)
        for config in source.configs:
            cmd.extend(["--config", config])

        # Exclude patterns
        exclude_opt = self.options.get("exclude")
        if exclude_opt is not None and isinstance(exclude_opt, list):
            for pattern in exclude_opt:
                cmd.extend(["--exclude", str(pattern)])

        # Include patterns
        include_opt = self.options.get("include")
        if include_opt is not None and isinstance(include_opt, list):
            for pattern in include_opt:
                cmd.extend(["--include", str(pattern)])

        # Severity filter
        severity_opt = self.options.get("severity")
        if severity_opt is not None:
            cmd.extend(["--severity", str(severity_opt)])

        # Rule timeouts, rule exclusions and metrics
        cmd.extend(_native_flag_args(self.options, source.uses_auto))

        # Parallel jobs
        jobs_opt = self.options.get("jobs")
        if jobs_opt is not None:
            cmd.extend(["--jobs", str(jobs_opt)])

        # Verbose/quiet flags
        if self.options.get("verbose"):
            cmd.append("--verbose")

        if self.options.get("quiet"):
            cmd.append("--quiet")

        # Add files/directories to scan
        cmd.extend(files)

        return cmd

    def doc_url(self, code: str) -> str | None:
        """Return Semgrep registry URL for the given rule ID.

        Registry rule IDs use dotted notation (e.g.,
        ``python.lang.security.insecure-random``). Custom rules loaded
        from local files typically contain ``/`` and are not in the
        public registry.

        Args:
            code: Semgrep rule ID.

        Returns:
            URL to the Semgrep registry page, or None if the rule is
            empty or appears to be a local/custom rule.
        """
        if not code or code.startswith("lintro."):
            return None
        if "." in code and "/" not in code:
            return DocUrlTemplate.SEMGREP.format(code=url_quote(code, safe=""))
        return None

    def _size_limit(self) -> int | None:
        """Read the ``max_target_bytes`` option with Semgrep's size grammar.

        A value Semgrep rejects raises ``ValueError`` from ``parse_size``,
        which fails the run, as Semgrep's own rejection did when lintro
        passed the flag.

        Returns:
            The limit in bytes, or None when unset.
        """
        size = self.options.get("max_target_bytes")
        return None if size is None else parse_size(size)  # type: ignore[arg-type]

    def _oversized_skip(
        self,
        sized: SizeFilter,
        targets: SymlinkFilter,
        cwd: str,
    ) -> ToolResult:
        """Skip a run whose every file left is over ``max_target_bytes``.

        Args:
            sized: The size-filtered targets; none is left.
            targets: The symlink-filtered targets, holding the dropped links.
            cwd: Directory Semgrep would run from.

        Returns:
            A skipped result. The summary table shows only a skip's reason, so
            the reason also carries the dropped links' coverage; the notes keep
            both in full for the JSON output.
        """
        handed = replace(targets, files=[], rel_files=[])
        links = symlink_note(classify_links(handed, cwd=cwd, scanned=None))
        reason = only_oversized_reason(sized)
        if links is not None:
            reason = f"{reason}; {links.summary}"
        notes = [note for note in (size_note(sized), links) if note is not None]
        return ToolResult.from_outcome(
            ToolOutcome(execution=Skipped(reason)),
            name=self.definition.name,
            metadata=with_tool_notes({}, notes),
        )

    def _hidden_pack_reason(
        self,
        ctx: PreparedExecution,
        paths: list[str],
    ) -> str | None:
        """Name targets an enabled directory-scoped pack cannot match.

        Args:
            ctx: Prepared execution context; Semgrep runs from ``ctx.cwd``.
            paths: Paths the user asked to scan, bounding the scan scope.

        Returns:
            Why the run is incomplete, or None when every pack can match.
        """
        return hidden_pack_targets(
            packs=validate_rule_packs(self.options.get("rule_packs", [])),
            cwd=ctx.cwd,
            files=ctx.rel_files,
            scopes=paths,
        )

    def _plan_scan(self, paths: list[str]) -> _ScanPlan | ToolResult:
        """Prepare a scan and build the flags and files Semgrep is handed.

        :meth:`check` runs exactly this plan and :meth:`plan_check` reports
        it for ``lintro config explain`` (#3677).

        Args:
            paths: Paths to scan.

        Returns:
            The plan, or the early result the check returns instead.
        """
        # An unparseable size fails here, before anything runs (#3650).
        size_limit = self._size_limit()
        # Use shared preparation for version check, path validation, file discovery
        prepared = self.prepare(paths=paths, options={})
        if isinstance(prepared, ToolResult):
            return prepared

        # Flags only; each batch appends its files (#3655), so every batch
        # loads the same rules. Built before any skip below, so a ValueError
        # from conflicting options fails the run, as it always has, instead
        # of being hidden behind a skip.
        source = self._rule_source(prepared.cwd)
        prefix = self._build_check_command(
            files=[],
            cwd=prepared.cwd,
            source=source,
        )

        # Semgrep refuses a named symlink and then scans nothing (#3654).
        targets = drop_symlinked_files(prepared.files, prepared.rel_files)
        if not targets.files:
            # No file left: an empty target list would make Semgrep scan its
            # whole working directory instead, so nothing runs.
            return ToolResult.from_outcome(
                ToolOutcome(execution=Skipped(only_links_reason(targets))),
                name=self.definition.name,
                metadata=self._link_metadata({}, targets, prepared.cwd, None),
            )
        # Semgrep ignores --max-target-bytes for named files (#3650).
        sized = drop_oversized_files(targets.files, targets.rel_files, size_limit)
        if not sized.files:
            return self._oversized_skip(sized, targets, prepared.cwd)
        return _ScanPlan(prepared, source, prefix, targets, sized)

    def plan_check(self, paths: list[str]) -> CheckPlan | ToolResult | None:
        """Return the command :meth:`check` runs, from the same plan.

        Args:
            paths: Paths the check would be given.

        Returns:
            The plan, or the early result the check would return instead.
        """
        plan = self._plan_scan(paths)
        if isinstance(plan, ToolResult):
            return plan
        # The same split run_batches makes: one command per batch.
        batches = split_batches(plan.sized.rel_files, plan.prefix)
        return CheckPlan(
            commands=tuple(
                PlannedCommand(
                    argv=(*plan.prefix, *batch),
                    files=tuple(batch),
                    cwd=plan.prepared.cwd,
                )
                for batch in batches
            ),
            native_config=semgrep_native_config(plan.source, plan.prepared.cwd),
        )

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Check files with Semgrep for security issues and code quality.

        Args:
            paths: List of file or directory paths to check.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with check results.
        """
        if options:
            # Validate before discovery without retaining overrides on this instance.
            execution = self.copy_for_execution()
            runtime_options: dict[str, Any] = dict(options)
            execution.set_options(**runtime_options)
            return execution.check(paths=paths, options={})
        plan = self._plan_scan(paths)
        if isinstance(plan, ToolResult):
            return plan
        prepared, source, prefix = plan.prepared, plan.source, plan.prefix
        targets, sized = plan.targets, plan.sized
        size_notes = [note for note in [size_note(sized)] if note is not None]
        # Links are classified against the files Semgrep is actually handed.
        targets = replace(targets, files=sized.files, rel_files=sized.rel_files)
        ctx = replace(prepared, files=sized.files, rel_files=sized.rel_files)

        # A rule URL can carry credentials or a signed token: only Semgrep's
        # argv gets it whole; logs and Semgrep's echoed output get the host.
        shown = " ".join(redact_argv(prefix[:10]))
        logger.debug(f"[semgrep] Running: {shown}... (cwd={ctx.cwd})")
        runs = run_batches(
            ctx.rel_files,
            prefix=prefix,
            timeout=ctx.timeout,
            run=lambda cmd, timeout: self._run_semgrep(
                cmd,
                timeout,
                ctx.cwd,
                source.remote_urls,
            ),
        )
        # A single invocation is classified as it always was; the merged
        # account is needed for batches, and for links' coverage.
        scan = self._summarize(runs) if len(runs) > 1 or targets.links else None
        if scan is None or len(runs) == 1:
            result = self._single_result(
                runs[0],
                ctx=ctx,
                paths=paths,
                remote_urls=source.remote_urls,
            )
        else:
            result = self._batched_result(
                scan,
                ctx=ctx,
                paths=paths,
                remote_urls=source.remote_urls,
            )
        # Name the rule source on every outcome, so a clean result shows
        # which rules it is clean against (#3614).
        metadata = with_tool_notes(
            result.metadata,
            [source.note(ctx.cwd), *size_notes],
        )
        if scan is not None:
            metadata = self._link_metadata(
                metadata,
                targets,
                ctx.cwd,
                confirmed_scanned(scan),
            )
        # The report was parsed as Semgrep wrote it; only the text shown to
        # people is scrubbed of rule URLs, so a URL part that matches a JSON
        # key cannot corrupt the findings.
        return replace(
            result,
            metadata=metadata,
            output=_scrub(result.output, source.remote_urls),
            failure_besides_timeout=_scrub(
                result.failure_besides_timeout,
                source.remote_urls,
            ),
        )

    def _summarize(self, runs: list[BatchRun]) -> BatchedScan:
        """Fold the invocations into one report and failure account.

        Args:
            runs: Every invocation, in order.

        Returns:
            The merged scan.
        """
        return summarize_batches(
            runs,
            parse=_extract_semgrep_json,
            # The merged report goes through the same parser, so a batch is
            # failed for exactly the entries the result will count as dropped.
            count_dropped=lambda report: self._parse_report(report)[1],
        )

    @staticmethod
    def _link_metadata(
        metadata: dict[str, Any],
        targets: SymlinkFilter,
        cwd: str,
        scanned: list[str] | None,
    ) -> dict[str, Any]:
        """Add the note on dropped symlinks, classified after the scan.

        Args:
            metadata: The result's metadata.
            targets: The filtered target list.
            cwd: Directory Semgrep ran from.
            scanned: Paths clean invocations reported scanning, or None.

        Returns:
            The metadata, with the note when a link was dropped.
        """
        note = symlink_note(classify_links(targets, cwd=cwd, scanned=scanned))
        return with_tool_notes(metadata, [note] if note is not None else [])

    def _run_semgrep(
        self,
        cmd: list[str],
        timeout: float,
        cwd: str | None,
        remote_urls: tuple[str, ...],
    ) -> tuple[int, str]:
        """Run one Semgrep invocation.

        Args:
            cmd: Full command line.
            timeout: Seconds the invocation may take.
            cwd: Working directory (the scan project root).
            remote_urls: Rule URLs the runner keeps out of its failure log.

        Returns:
            The exit status and stripped combined output, unscrubbed so the
            report parses as Semgrep wrote it.
        """
        # SEMGREP_RULES URLs are not on the command line, so name them for
        # the runner's failure log as well; other runs are called as before.
        extra: dict[str, Any] = {"redact_urls": remote_urls} if remote_urls else {}
        proc = self._run_subprocess_result(
            cmd=cmd,
            timeout=timeout,
            cwd=cwd,
            **extra,
        )
        return proc.returncode, proc.output.strip()

    def _timeout_message(self, timeout: float) -> str:
        """Describe a scan stopped on its deadline.

        Args:
            timeout: The scan's deadline in seconds.

        Returns:
            The message lintro reports for the timeout.
        """
        return (
            f"Semgrep execution timed out ({timeout}s limit exceeded).\n\n"
            "This may indicate:\n"
            "  - Large codebase taking too long to process\n"
            "  - Need to increase timeout via --tool-options semgrep:timeout=N"
        )

    def _single_result(
        self,
        run: BatchRun,
        *,
        ctx: PreparedExecution,
        paths: list[str],
        remote_urls: tuple[str, ...],
    ) -> ToolResult:
        """Classify a scan that fit one command line.

        Args:
            run: The only invocation.
            ctx: Prepared execution context.
            paths: Paths the user asked to scan.
            remote_urls: Rule URLs kept out of what the report entries show.

        Returns:
            The scan's ToolResult.
        """
        if run.timed_out or not run.started:
            return ToolResult.from_outcome(
                ToolOutcome(execution=TimedOut(self._timeout_message(ctx.timeout))),
                name=self.definition.name,
            )
        if run.error is not None:
            output = f"Semgrep failed: {run.error}"
            execution_failure = True
        else:
            output = run.output
            # Findings normally exit 0; accept exit 1 with findings for
            # compatibility.
            execution_failure = run.returncode not in (0, 1)
        try:
            if ("{" not in output or "}" not in output) and execution_failure:
                return ToolResult.from_outcome(
                    ToolOutcome(execution=Checked(success=False)),
                    name=self.definition.name,
                    output=output,
                )
            report = _extract_semgrep_json(raw_text=output)
        except (json.JSONDecodeError, ValueError) as e:
            logger.error(f"Failed to parse semgrep output: {e}")
            return ToolResult.from_outcome(
                ToolOutcome(execution=Checked(success=False)),
                name=self.definition.name,
                output=(output or f"Failed to parse semgrep output: {str(e)}"),
                parse_failures_count=1,
            )
        return self._result_from_report(
            report,
            output=output,
            execution_failure=execution_failure,
            empty_findings_fail=run.returncode == 1,
            ctx=ctx,
            paths=paths,
            remote_urls=remote_urls,
        )

    def _batched_result(
        self,
        scan: BatchedScan,
        *,
        ctx: PreparedExecution,
        paths: list[str],
        remote_urls: tuple[str, ...],
    ) -> ToolResult:
        """Turn a scan that ran in several batches into one result.

        Any batch that failed, timed out or never started makes the whole scan
        fail; the findings of every batch that produced a report are kept.

        Args:
            scan: Every batch, merged by :meth:`_summarize`.
            ctx: Prepared execution context.
            paths: Paths the user asked to scan.
            remote_urls: Rule URLs kept out of what the report entries show.

        Returns:
            The merged ToolResult: timed out when the deadline left files
            unscanned, otherwise checked.
        """
        if not scan.timed_out:
            return self._result_from_report(
                scan.report,
                # Like a single invocation, an incomplete scan with no failed
                # batch (an error-level entry) keeps the report itself.
                output=scan.failure_output or json.dumps(scan.report),
                execution_failure=bool(scan.failures),
                empty_findings_fail=False,
                ctx=ctx,
                paths=paths,
                unreadable_reports=scan.parse_failures,
                remote_urls=remote_urls,
            )
        issues, parse_failures = self._parse_report(scan.report)
        besides_timeout = (
            f"{scan.other_failures} Semgrep batch(es) failed besides the timeout"
            if scan.other_failures
            else None
        )
        message = (
            f"{self._timeout_message(ctx.timeout)}\n\n"
            f"{scan.unscanned_files} of {len(ctx.rel_files)} file(s) were not "
            "scanned to completion (their batch timed out, never started or "
            "failed); findings from every batch that reported are kept.\n"
            f"{scan.failure_output}"
        )
        # Batches that did report may name coverage losses of their own.
        return self._with_coverage(
            ToolResult.from_outcome(
                ToolOutcome(execution=TimedOut(message), issues_count=len(issues)),
                name=self.definition.name,
                execution_failed=besides_timeout is not None,
                failure_besides_timeout=besides_timeout,
                issues=issues,
                parse_failures_count=(parse_failures + scan.parse_failures) or None,
            ),
            scan.report,
            remote_urls,
        )

    def _parse_report(self, report: dict[str, Any]) -> tuple[list[Any], int]:
        """Parse a report's findings and count the entries lintro dropped.

        Args:
            report: Decoded Semgrep report; pack rule ids are restored in place.

        Returns:
            The parsed issues and the number of unparsable results and errors.

        Raises:
            ValueError: If the report has no ``results`` list.
        """
        _restore_pack_rule_ids(
            report,
            validate_rule_packs(self.options.get("rule_packs", [])),
        )
        issues = parse_semgrep_output(output=json.dumps(report))
        _, error_parse_failures = _extract_semgrep_errors(report)
        results = report.get("results")
        if not isinstance(results, list):
            raise ValueError("Semgrep report has no results list")
        # The parser emits one issue per usable result; account for every drop.
        return issues, len(results) - len(issues) + error_parse_failures

    def _result_from_report(
        self,
        report: dict[str, Any],
        *,
        output: str,
        execution_failure: bool,
        empty_findings_fail: bool,
        ctx: PreparedExecution,
        paths: list[str],
        unreadable_reports: int = 0,
        remote_urls: tuple[str, ...] = (),
    ) -> ToolResult:
        """Turn a decoded (possibly merged) Semgrep report into a result.

        Args:
            report: Decoded Semgrep report.
            output: Text kept on the result when the scan is incomplete.
            execution_failure: Whether an invocation failed.
            empty_findings_fail: Treat a report without findings as a failure
                (a single invocation that exited 1 with nothing to show).
            ctx: Prepared execution context.
            paths: Paths the user asked to scan.
            unreadable_reports: Batch reports that could not be decoded.
            remote_urls: Rule URLs kept out of what the report entries show.

        Returns:
            The scan's ToolResult.
        """
        try:
            issues, parse_failures_count = self._parse_report(report)
        except (KeyError, TypeError, ValueError) as e:
            logger.error(f"Failed to parse semgrep output: {e}")
            return ToolResult.from_outcome(
                ToolOutcome(execution=Checked(success=False)),
                name=self.definition.name,
                output=(output or f"Failed to parse semgrep output: {str(e)}"),
                parse_failures_count=1 + unreadable_reports,
            )
        parse_failures_count += unreadable_reports
        issues_count = len(issues)
        errors, _ = _extract_semgrep_errors(report)
        execution_failure = execution_failure or (
            empty_findings_fail and issues_count == 0
        )

        # Error-level entries fail the run; warn-level entries are coverage
        # loss, handled by ``apply_coverage`` below (#3613).
        execution_success = not (
            any(error.fatal for error in errors)
            or execution_failure
            or parse_failures_count
        )
        reported_paths = report.get("paths")
        scanned = (
            reported_paths.get("scanned") if isinstance(reported_paths, dict) else None
        )
        # Parsed findings prove inspection even when reported paths are empty.
        inspected_files = (
            bool(issues or scanned)
            if isinstance(scanned, list)
            and all(isinstance(p, str) and p for p in scanned)
            else True if issues else None
        )

        result = ToolResult.from_outcome(
            ToolOutcome(
                execution=Checked(
                    # Findings fail the check, as in most tools.
                    success=execution_success and issues_count == 0,
                    inspected_files=inspected_files,
                ),
                issues_count=issues_count,
            ),
            name=self.definition.name,
            # Keep an incomplete run distinguishable from findings.
            execution_failed=not execution_success,
            # A completed scan accounts for every result (drops are
            # parse failures above), so its findings can be baselined.
            findings_complete=execution_success,
            output=_failure_output(
                output,
                complete=execution_success,
                parse_failures=parse_failures_count,
            ),
            issues=issues,
            parse_failures_count=parse_failures_count or None,
        )
        # A pack that could not see some targets is not a clean pass.
        return _withhold_hidden(
            self._with_coverage(result, report, remote_urls),
            self._hidden_pack_reason(ctx, paths),
        )

    def _with_coverage(
        self,
        result: ToolResult,
        report: dict[str, Any],
        remote_urls: tuple[str, ...],
    ) -> ToolResult:
        """Say on a result what its report shows Semgrep did not analyse.

        Args:
            result: The result built from the report.
            report: Decoded (possibly merged) Semgrep report.
            remote_urls: Rule URLs kept out of diagnostics and notes.

        Returns:
            The result as the ``incomplete`` option says (see ``coverage``).
        """
        errors, _ = _extract_semgrep_errors(report, remote_urls)
        return apply_coverage(
            result,
            errors=errors,
            fixpoints=read_fixpoint_timeouts(report, remote_urls=remote_urls),
            mode=SemgrepIncompleteMode(
                str(self.options.get("incomplete") or SemgrepIncompleteMode.FAIL),
            ),
        )

    def fix(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Semgrep cannot fix issues, only report them.

        Args:
            paths: List of file or directory paths to fix.
            options: Tool-specific options.

        Returns:
            ToolResult: Never returns, always raises NotImplementedError.

        Raises:
            NotImplementedError: Semgrep does not support fixing issues.
        """
        raise NotImplementedError(
            "Semgrep cannot automatically fix security issues. Run 'lintro check' to "
            "see issues.",
        )
