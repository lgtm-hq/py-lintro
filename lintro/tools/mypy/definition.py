"""Mypy tool definition.

Mypy is a static type checker for Python that helps catch type-related
bugs before runtime. It uses type annotations (PEP 484) to verify that
your code is type-safe.
"""

from __future__ import annotations

import fnmatch
import os
import subprocess  # nosec B404 - used safely with shell disabled
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from lintro.enums.cache_state import CacheState
from lintro.enums.capability import Cap
from lintro.enums.doc_url_template import DocUrlTemplate
from lintro.enums.tool_type import ToolType
from lintro.models.core.claim import Claim
from lintro.models.core.run_facts import cache_state_for_dir
from lintro.models.core.tool_outcome import Checked, NoFiles, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.mypy.mypy_parser import parse_mypy_output
from lintro.plugins.base import BaseToolPlugin, PreparedExecution
from lintro.plugins.protocol import RULE, RUN, ToolDefinition
from lintro.plugins.registry import register_tool
from lintro.tools.core.batch_runner import batch_timeout_result
from lintro.tools.core.option_validators import (
    OptionSchema,
    validate_option_types,
)
from lintro.tools.mypy.config_discovery import find_mypy_config
from lintro.utils.config import load_mypy_config
from lintro.utils.native_cache import NativeCache
from lintro.utils.option_paths import option_path_value, option_safe_paths

# Constants for Mypy configuration
MYPY_DEFAULT_TIMEOUT: int = 60
# Environment variable mypy reads its cache directory from. It overrides the
# ``cache_dir`` of a config file.
MYPY_CACHE_ENV: str = "MYPY_CACHE_DIR"
MYPY_FILE_PATTERNS: list[str] = ["*.py", "*.pyi"]

# mypy prints this diagnostic (to stderr, not as JSON) and exits non-zero when
# the resolved scope contains no Python sources, e.g. running the full tool set
# against a non-Python repository. It surfaces in every execution path, both the
# local CLI and the Docker image used by lgtm-ci reusable workflows, so we detect
# it and skip cleanly like other language tools do on an empty scope.
MYPY_NO_FILES_MARKER: str = "no .py[i] files"

MYPY_DEFAULT_EXCLUDE_PATTERNS: list[str] = [
    "test_samples/*",
    "test_samples/**",
    "*/test_samples/*",
    "*/test_samples/**",
    "node_modules/**",
    "dist/**",
    "build/**",
]

# Expected types for mypy-specific options, validated in set_options().
MYPY_OPTION_TYPES: OptionSchema = {
    "strict": bool,
    "ignore_missing_imports": bool,
    "python_version": str,
    "config_file": (str, "string path"),
    "cache_dir": (str, "string path"),
}


def _split_config_values(raw_value: str) -> list[str]:
    """Split config strings that may be comma or newline separated.

    Args:
        raw_value: Raw string from configuration that may contain commas or
            newlines.

    Returns:
        list[str]: Individual, stripped config entries.
    """
    entries: list[str] = []
    for part in raw_value.replace("\n", ",").split(","):
        value = part.strip()
        if value:
            entries.append(value)
    return entries


def _has_no_python_files_error(output: str) -> bool:
    """Detect mypy's "no Python files in scope" diagnostic.

    Args:
        output: Combined stdout/stderr captured from the mypy subprocess.

    Returns:
        bool: True when mypy reported that no ``.py``/``.pyi`` files were found
        in the resolved scope, meaning there is nothing to type-check.
    """
    return MYPY_NO_FILES_MARKER in output.lower()


def _regex_to_glob(pattern: str) -> str:
    """Coerce a simple regex pattern to a fnmatch glob.

    Args:
        pattern: Regex-style pattern to coerce.

    Returns:
        str: A best-effort fnmatch-style glob pattern.
    """
    cleaned = pattern.strip()
    if cleaned.startswith("^"):
        cleaned = cleaned[1:]
    if cleaned.endswith("$"):
        cleaned = cleaned[:-1]
    cleaned = cleaned.replace(".*", "*")
    if cleaned.endswith("/"):
        cleaned = f"{cleaned}**"
    return cleaned


@register_tool
@dataclass
class MypyPlugin(BaseToolPlugin):
    """Mypy static type checker plugin.

    This plugin integrates Mypy with Lintro for static type checking
    of Python files.
    """

    # Internal state for config
    _config_data: dict[str, Any] | None = None
    _config_path: Path | None = None
    # Options given to the ``check`` in progress, ``None`` outside one
    _run_options: Mapping[str, object] | None = None

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition.

        Returns:
            ToolDefinition containing tool metadata.
        """
        return ToolDefinition(
            name="mypy",
            description="Static type checker for Python",
            can_fix=False,
            tool_type=ToolType.LINTER | ToolType.TYPE_CHECKER,
            file_patterns=MYPY_FILE_PATTERNS,
            claims=[
                Claim(
                    patterns=MYPY_FILE_PATTERNS,
                    capabilities={Cap.CHECK},
                ),
            ],
            reads_tree=True,
            partitionable=False,
            native_configs=["mypy.ini", ".mypy.ini", "pyproject.toml", "setup.cfg"],
            version_command=["mypy", "--version"],
            min_version="1.0.0",
            default_options={
                "timeout": MYPY_DEFAULT_TIMEOUT,
                "strict": True,
                "ignore_missing_imports": True,
                "python_version": None,
                "config_file": None,
                "cache_dir": None,
            },
            default_timeout=MYPY_DEFAULT_TIMEOUT,
            option_kinds={
                "timeout": RUN,
                "strict": RULE,
                "ignore_missing_imports": RULE,
                "python_version": RULE,
                "config_file": RUN.because(
                    "selects the native config file the tool loads",
                ),
                "cache_dir": RUN,
            },
        )

    def set_options(
        self,
        strict: bool | None = None,
        ignore_missing_imports: bool | None = None,
        python_version: str | None = None,
        config_file: str | None = None,
        cache_dir: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Set Mypy-specific options.

        Args:
            strict: Enable strict mode for more rigorous type checking.
            ignore_missing_imports: Ignore missing imports.
            python_version: Python version target (e.g., "3.10").
            config_file: Path to mypy config file.
            cache_dir: Path to mypy cache directory.
            **kwargs: Other tool options.
        """
        options: dict[str, object] = {
            "strict": strict,
            "ignore_missing_imports": ignore_missing_imports,
            "python_version": python_version,
            "config_file": config_file,
            "cache_dir": cache_dir,
        }
        validate_option_types(options, MYPY_OPTION_TYPES)
        options = {k: v for k, v in options.items() if v is not None}
        super().set_options(**options, **kwargs)

    def _glob_to_regex(self, pattern: str) -> str:
        """Convert a glob pattern to a mypy --exclude regex pattern.

        Args:
            pattern: Glob-style pattern (e.g., "test_samples/**", "*.pyc").

        Returns:
            Regex pattern suitable for mypy --exclude.
        """
        # Convert glob to regex and escape special chars except glob wildcards
        regex = fnmatch.translate(pattern)
        # Remove anchors added by fnmatch.translate (\\Z or \\z at end, ^ at start)
        # Python 3.14+ changed fnmatch.translate to use \\z instead of \\Z
        if regex.endswith("\\Z") or regex.endswith("\\z"):
            regex = regex[:-2]
        if regex.endswith("$"):
            regex = regex[:-1]
        if regex.startswith("^"):
            regex = regex[1:]
        if regex.startswith("(?s:"):
            regex = regex[4:]
        if regex.endswith(")"):
            regex = regex[:-1]

        # Anchor directory segments to path boundaries to avoid matching substrings
        # For patterns starting with a literal directory (e.g., "dist/**"), prefix
        # with (?:^|/) so it matches only whole directory components
        if pattern and not pattern.startswith("*"):
            # Pattern starts with a literal - anchor to path boundary
            regex = f"(?:^|/){regex}"

        return regex

    def _build_command(
        self,
        files: list[str],
        *,
        excludes: list[str] | None = None,
        exclude_regexes: list[str] | None = None,
    ) -> list[str]:
        """Build the mypy invocation command.

        Args:
            files: Relative file paths that should be checked by mypy.
            excludes: Optional list of glob patterns to convert to --exclude args.
            exclude_regexes: Optional list of raw regex patterns to pass directly
                to --exclude (preserves original config patterns without conversion).

        Returns:
            A list of command arguments ready to be executed.
        """
        cmd: list[str] = self._get_executable_command(tool_name="mypy")
        config_args = self._build_config_args()
        enforced = self._get_enforced_settings()
        cmd.extend(
            [
                "--output",
                "json",
                "--show-error-codes",
                "--show-column-numbers",
                "--hide-error-context",
                "--no-error-summary",
                "--explicit-package-bases",
            ],
        )

        if config_args:
            cmd.extend(config_args)

        ignore_missing_imports = bool(self.options.get("ignore_missing_imports", True))
        if self.options.get("strict") is True:
            cmd.append("--strict")
            # When missing imports are ignored, unresolved third-party
            # dependencies resolve to ``Any``. Under ``--strict`` this makes
            # ``disallow_subclassing_any`` and ``disallow_untyped_decorators``
            # fire as false positives on that ``Any`` (e.g. subclassing
            # SQLAlchemy's ``DeclarativeBase`` or FastAPI ``@app.get`` route
            # decorators) whenever the scanned project's runtime deps aren't
            # installed in the environment lintro runs mypy from. Counter those
            # two specific strict sub-flags so an incomplete type environment
            # doesn't manufacture spurious errors. These flags follow
            # ``--strict`` on the command line so they win (mypy applies flags
            # left-to-right). When callers guarantee a complete environment via
            # ``ignore_missing_imports=False``, full strict behavior is kept.
            if ignore_missing_imports:
                cmd.extend(
                    ["--allow-subclassing-any", "--allow-untyped-decorators"],
                )
        if ignore_missing_imports:
            cmd.append("--ignore-missing-imports")

        if self.options.get("python_version") and "target_python" not in enforced:
            cmd.extend(["--python-version", str(self.options["python_version"])])
        if self.options.get("config_file") and "--config-file" not in config_args:
            cmd.extend(
                ["--config-file", option_path_value(str(self.options["config_file"]))],
            )
        cache_dir = self._cache_dir_option()
        if cache_dir:
            cmd.extend(["--cache-dir", option_path_value(cache_dir)])

        # Add raw regex excludes first (from config, preserves fidelity)
        if exclude_regexes:
            for regex in exclude_regexes:
                stripped = regex.strip()
                if stripped:
                    cmd.extend(["--exclude", stripped])

        # Add glob-based excludes (converted to regex for lintro defaults)
        if excludes:
            for pattern in excludes:
                regex = self._glob_to_regex(pattern)
                if regex:
                    cmd.extend(["--exclude", regex])

        cmd.extend(files)
        return cmd

    def _build_effective_excludes(self, configured_excludes: Any) -> list[str]:
        """Build effective exclude patterns from config and defaults.

        Always includes default patterns, then adds any configured excludes.
        This ensures common directories (tests/, build/, dist/) are always
        excluded unless explicitly overridden.

        Args:
            configured_excludes: Exclude patterns from mypy config.

        Returns:
            list[str]: Combined exclude patterns.
        """
        effective_excludes: list[str] = list(self.exclude_patterns)

        # Always add default patterns first
        for default_pattern in MYPY_DEFAULT_EXCLUDE_PATTERNS:
            if default_pattern not in effective_excludes:
                effective_excludes.append(default_pattern)

        # Then add configured excludes (if any)
        if configured_excludes:
            raw_excludes = (
                [configured_excludes]
                if isinstance(configured_excludes, str)
                else list(configured_excludes)
            )
            for pattern in raw_excludes:
                glob_pattern = _regex_to_glob(str(pattern))
                if glob_pattern and glob_pattern not in effective_excludes:
                    effective_excludes.append(glob_pattern)

        return effective_excludes

    def _cache_dir_option(self) -> str | None:
        """Read the ``cache_dir`` option the run in progress uses.

        A value given to ``check`` for one run wins over the configured
        option, as it does for every other option of the run. Routing, the
        reported cache state and ``--cache-dir`` all read it here, so the
        three never disagree about where mypy's cache is.

        Returns:
            The directory, or ``None`` when the option names none.
        """
        value = {**self.options, **(self._run_options or {})}.get("cache_dir")
        return str(value) if value else None

    def _cache_state(self, cwd: str) -> CacheState:
        """Report whether mypy's incremental cache was populated before the run.

        A ``cache_dir`` option is read first: lintro passes it as
        ``--cache-dir``, so that is the directory mypy uses. The value goes
        through ``option_path_value`` exactly as the command's does, so a
        ``~`` path is read in the home directory mypy writes to. Without the
        option, the directory the unified cache root routes this run to is
        read. Otherwise mypy picks the directory from its own
        configuration, which lintro does not resolve, and the state stays
        unknown.

        Args:
            cwd: Directory execution preparation resolved. Mypy runs from the
                invocation directory instead, which a relative ``cache_dir``
                is resolved against.

        Returns:
            The state of the configured or routed cache directory, or
            ``UNKNOWN``.
        """
        cache_dir = self._cache_dir_option()
        if not cache_dir:
            return super()._cache_state(cwd)
        return cache_state_for_dir(Path.cwd() / option_path_value(cache_dir))

    def _native_cache(self, prepared: PreparedExecution) -> NativeCache | None:
        """Describe mypy's incremental cache for the unified cache root.

        ``MYPY_CACHE_DIR`` and the ``cache_dir`` option are the user's own
        setting and are settled first, before any config file is opened. The
        option counts whether it was configured or given to this ``check``.

        ``MYPY_CACHE_DIR`` overrides mypy's config file, so a ``cache_dir``
        in the one config mypy reads counts as the user's own setting too.
        With a config lintro loaded, mypy is given that file. Without one
        mypy looks itself and takes the first file it can use: upwards from
        the working directory, then in the user's config directories.

        Args:
            prepared: The prepared execution.

        Returns:
            The cache description, keyed on the config file mypy reads.
            ``None`` when that file cannot be read: the cache then stays
            where mypy puts it.
        """
        if MYPY_CACHE_ENV in os.environ or self._cache_dir_option():
            return NativeCache(
                env_var=MYPY_CACHE_ENV,
                overridden=True,
                python_hosted=True,
            )
        config_path = self._config_path
        settings: Mapping[str, object] = self._config_data or {}
        if config_path is None:
            try:
                found = find_mypy_config(Path.cwd())
            except (OSError, UnicodeDecodeError) as exc:
                logger.warning(
                    f"[mypy] Cannot read the mypy config: {exc}; default cache kept",
                )
                return None
            config_path, settings = found if found is not None else (None, {})
        return NativeCache(
            env_var=MYPY_CACHE_ENV,
            overridden="cache_dir" in settings,
            config_files=(config_path,) if config_path is not None else (),
            python_hosted=True,
        )

    def doc_url(self, code: str) -> str | None:
        """Return mypy documentation URL for the given error code.

        Returns the error code list page. Individual anchor mapping is not
        reliable because mypy docs don't use the raw code as fragment IDs.

        Args:
            code: mypy error code (e.g., "import-untyped").

        Returns:
            URL to the mypy error codes page, or None if code is empty.
        """
        if code:
            return DocUrlTemplate.MYPY
        return None

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Check files with Mypy.

        Args:
            paths: List of file or directory paths to check.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with check results.
        """
        # Kept for the length of the run: the cache hooks and the command
        # builder are reached without the options this call was given.
        self._run_options = dict(options)
        try:
            return self._check(paths, options)
        finally:
            self._run_options = None

    def _check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Run the check :meth:`check` was asked for.

        Args:
            paths: List of file or directory paths to check.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with check results.
        """
        # Merge runtime options
        merged_options = dict(self.options)
        merged_options.update(options)

        # Load mypy config first (needed to determine paths and excludes)
        base_dir = Path.cwd()
        selected = merged_options.get("config_file")
        config_data, config_path = load_mypy_config(
            base_dir=base_dir,
            config_file=str(selected) if selected else None,
        )
        self._config_data, self._config_path = config_data, config_path
        if config_path:
            logger.debug("Discovered mypy config at {}", config_path)

        # Determine target paths (use config files if paths empty)
        target_paths: list[str] = list(paths) if paths else []
        configured_files = config_data.get("files")
        if (not target_paths or target_paths == ["."]) and configured_files:
            if isinstance(configured_files, str):
                target_paths = [configured_files]
            elif isinstance(configured_files, list):
                target_paths = [
                    str(path) for path in configured_files if str(path).strip()
                ]

        # Build effective excludes from config
        configured_excludes = config_data.get("exclude")
        effective_excludes = self._build_effective_excludes(configured_excludes)
        logger.debug("Effective mypy exclude patterns: {}", effective_excludes)

        # Preserve raw config regexes for direct passing to mypy CLI
        configured_exclude_regexes: list[str] = []
        if configured_excludes:
            raw_excludes = (
                [configured_excludes]
                if isinstance(configured_excludes, str)
                else list(configured_excludes)
            )
            configured_exclude_regexes = [
                str(x).strip() for x in raw_excludes if str(x).strip()
            ]

        # Temporarily update exclude patterns for file discovery
        original_excludes = self.exclude_patterns
        self.exclude_patterns = effective_excludes
        try:
            # Use shared preparation with custom excludes
            ctx = self.prepare(
                target_paths,
                merged_options,
                no_files_message="No files to check.",
            )
        finally:
            # Restore original exclude patterns even when preparation raises
            self.exclude_patterns = original_excludes

        if isinstance(ctx, ToolResult):
            return ctx

        logger.debug("[mypy] Discovered {} python file(s)", len(ctx.files))

        # Set config file if discovered
        if not self.options.get("config_file") and config_path:
            self.options["config_file"] = str(config_path.resolve())
            logger.debug(
                "Setting mypy --config-file to {}",
                self.options["config_file"],
            )

        # Mypy needs to run from the project root to properly resolve module
        # structure. When checking a package directory, passing individual files
        # causes "Duplicate module named __main__" and type resolution errors.
        # Instead, we run from the original directory and pass the target paths.
        use_project_root = any(Path(p).is_dir() for p in target_paths)

        effective_cwd: str | None
        mypy_excludes: list[str] | None = None
        mypy_exclude_regexes: list[str] | None = None
        if use_project_root:
            # Keep directory arguments for module resolution. Mypy treats
            # every named file as Python and ignores excludes for it, so
            # forward only explicit files that survived discovery (#3718).
            effective_cwd = str(Path.cwd())
            discovered = set(ctx.files)
            # A directory without Python sources makes mypy abort before
            # checking the other targets, even an explicitly named file.
            mypy_targets = []
            for path in target_paths:
                absolute = os.path.abspath(path)
                if absolute in discovered or (
                    Path(path).is_dir()
                    and any(Path(file).is_relative_to(absolute) for file in discovered)
                ):
                    mypy_targets.append(path)
            # Pass raw config regexes directly (preserves fidelity)
            # Only pass lintro defaults as globs (not config-derived ones)
            mypy_exclude_regexes = configured_exclude_regexes or None
            # Deduplicate excludes while preserving order
            mypy_excludes = list(
                dict.fromkeys(
                    list(self.exclude_patterns) + list(MYPY_DEFAULT_EXCLUDE_PATTERNS),
                ),
            )
        else:
            # For individual files, run mypy from the project root (where the
            # config file lives) rather than from each file's parent directory.
            # Running from the file's directory (the previous behavior) broke
            # Python package resolution: imports like ``from lintro.plugins.base
            # import BaseToolPlugin`` resolved to ``Any`` and every ``type:
            # ignore`` comment was reported as unused (#492). Paths are made
            # relative to the project root so mypy resolves the full module
            # path (e.g. ``lintro.tools.clippy.definition``).
            project_root = str(Path.cwd())
            effective_cwd = project_root
            mypy_targets = [
                os.path.relpath(os.path.abspath(f), project_root) for f in ctx.files
            ]
            if not mypy_targets:
                mypy_targets = target_paths

        cmd = self._build_command(
            # Guard against option and argument-file parsing (#3584).
            files=option_safe_paths(mypy_targets),
            excludes=mypy_excludes,
            exclude_regexes=mypy_exclude_regexes,
        )
        logger.debug("[mypy] Running with cwd={} and cmd={}", effective_cwd, cmd)

        try:
            success, output = self._run_subprocess(
                cmd=cmd,
                timeout=ctx.timeout,
                cwd=effective_cwd,
            )
        except subprocess.TimeoutExpired:
            return batch_timeout_result(
                plugin=self,
                timeout=ctx.timeout,
                cmd=cmd,
                issues=[],
            )
        except FileNotFoundError as e:
            return ToolResult.from_outcome(
                ToolOutcome(execution=Checked(success=False)),
                name=self.definition.name,
                output=f"mypy not found: {e}\n\n"
                "Please ensure mypy is installed:\n"
                "  - Run 'pip install mypy' or 'uv pip install mypy'",
            )
        except (OSError, ValueError, RuntimeError) as e:
            logger.error("Failed to run mypy: {}", e)
            return ToolResult.from_outcome(
                ToolOutcome(execution=Checked(success=False)),
                name=self.definition.name,
                output=f"mypy execution failed: {e}",
            )

        issues = parse_mypy_output(output=output)
        issues_count = len(issues)

        # Defensive secondary guard: when mypy resolves a scope with no Python
        # sources it errors out (exit 2) with a non-JSON "no .py[i] files"
        # diagnostic. This path is reached when mypy performs its own directory
        # discovery (e.g. the Docker/reusable-workflow path), where lintro's
        # pre-flight file discovery cannot pre-empt it. Treat it as a clean skip
        # so non-Python repositories pass like they do for other language tools.
        # Only skip when no structured issues were parsed, so a run that both
        # reports type errors and mentions the marker still surfaces the errors.
        if issues_count == 0 and _has_no_python_files_error(output):
            logger.debug("[mypy] No .py/.pyi files in scope; skipping cleanly")
            return ToolResult.from_outcome(
                ToolOutcome(execution=NoFiles()),
                name=self.definition.name,
                output="No .py/.pyi files found to check.",
            )

        if not success and issues_count == 0:
            # Execution failed but no structured issues were parsed; surface diagnostics
            return ToolResult.from_outcome(
                ToolOutcome(execution=Checked(success=False)),
                name=self.definition.name,
                output=output
                or (
                    "mypy execution failed with no output.\n"
                    "Re-run with LINTRO_LOG_LEVEL=DEBUG for subprocess details."
                ),
            )

        return ToolResult.from_outcome(
            ToolOutcome(
                execution=Checked(success=issues_count == 0, inspected_files=True),
                issues_count=issues_count,
            ),
            name=self.definition.name,
            output=None,
            issues=issues,
        )

    def fix(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Mypy does not support auto-fixing.

        Args:
            paths: Paths or files passed for completeness.
            options: Runtime options (unused).

        Returns:
            ToolResult: Never returns, always raises NotImplementedError.

        Raises:
            NotImplementedError: Always, because mypy cannot fix issues.
        """
        raise NotImplementedError(
            "Mypy cannot automatically fix issues. Run 'lintro check' to see "
            "type errors that need manual correction.",
        )
