"""Execution preparation utilities for tool plugins.

This module provides execution preparation, version checking, and config injection.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field, replace
from pathlib import Path

from loguru import logger

from lintro.config.lintro_config import LintroConfig
from lintro.enums.tool_type import ToolType
from lintro.models.core.run_facts import RunFacts
from lintro.models.core.tool_outcome import NoFiles, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.plugins.file_discovery import (
    discover_files,
    get_execution_cwd,
    validate_paths,
)
from lintro.plugins.protocol import ToolDefinition
from lintro.utils.file_cache import snapshot_fingerprints
from lintro.utils.incremental_record import PendingCheck
from lintro.utils.option_paths import option_safe_paths
from lintro.utils.planning import planning_session
from lintro.utils.tool_snapshots import (
    ALLOW_VERSION_LAG_ENV,
    cached_tool_version,
    snapshot_is_runnable,
)

# Constants for default values
DEFAULT_TIMEOUT: int = 30

# Compatibility name retained for existing execution-gate consumers.
_ALLOW_VERSION_LAG_ENV: str = ALLOW_VERSION_LAG_ENV

#: Run-scoped memo of resolved command prefixes, keyed ``(tool, cwd)`` (#2043).
#: The version gate records the command it probed; execution reads the same
#: entry instead of walking ``node_modules`` and ``PATH`` again.
ResolvedCommands = dict[tuple[str, str], tuple[str, ...]]


@dataclass(frozen=True)
class PreparedExecution:
    """Resolved inputs for a runnable tool invocation.

    Attributes:
        files: Absolute paths to the discovered files.
        rel_files: File paths relative to the execution directory. Names with
            potentially special prefixes get ``./`` to prevent option and
            argument-file parsing (#3584).
        cwd: Working directory for command execution.
        timeout: Resolved subprocess timeout in seconds.
        resolved_commands: Command prefixes the version gate resolved for
            this execution directory, keyed ``(tool, cwd)`` (#2043).
        incremental: Under ``--incremental``, the handed files and their
            fingerprints, recorded only after the tool has run (#3578).
        tool_version: Version the version gate read for this execution
            directory, or ``None`` when it read none.
    """

    files: list[str]
    rel_files: list[str]
    cwd: str
    timeout: float
    resolved_commands: ResolvedCommands = field(
        default_factory=dict,
        compare=False,
        hash=False,
    )
    incremental: PendingCheck | None = field(
        default=None,
        compare=False,
        hash=False,
    )
    tool_version: str | None = field(default=None, compare=False, hash=False)

    def __post_init__(self) -> None:
        """Guard every relative path, however the execution was built."""
        object.__setattr__(self, "rel_files", option_safe_paths(self.rel_files))


def get_effective_timeout(
    timeout: int | float | None,
    options: dict[str, object],
    default_timeout: int,
) -> float:
    """Get the effective timeout value.

    This is the single acceptance rule for the ``timeout`` option: every tool
    resolves the value here rather than re-implementing its own coercion, so
    the same option cannot mean different things to different callers. Only a
    finite, strictly positive ``int`` or ``float`` is accepted. ``bool`` is
    rejected despite being an ``int`` subclass, because no caller means "one
    second" by ``True``; zero and negatives are rejected because they make
    ``subprocess.run`` expire immediately and disable pytest's ``--timeout``
    rather than expressing "wait forever".

    Args:
        timeout: Override timeout value, or None to use default.
        options: Options dict that may contain timeout.
        default_timeout: Default timeout from definition.

    Returns:
        Timeout value in seconds.
    """
    raw_timeout = timeout if timeout is not None else options.get("timeout")
    if raw_timeout is None:
        return float(default_timeout)

    if isinstance(raw_timeout, (int, float)) and not isinstance(raw_timeout, bool):
        value = float(raw_timeout)
        if math.isfinite(value) and value > 0:
            return value

    type_name = type(raw_timeout).__name__
    logger.warning(
        f"Invalid timeout value {raw_timeout!r} (type {type_name}), "
        f"using default {default_timeout}s",
    )
    return float(default_timeout)


def get_executable_command(
    tool_name: str,
    cwd: str | Path | None = None,
) -> list[str]:
    """Get the command prefix to execute a tool.

    Delegates to CommandBuilderRegistry for language-specific logic.

    Args:
        tool_name: Name of the tool executable.
        cwd: Directory the tool will execute in, when known. Used by builders
            whose resolution is project-local (#1727).

    Returns:
        Command prefix list.
    """
    from lintro.enums.tool_name import normalize_tool_name
    from lintro.tools.core.command_builders import CommandBuilderRegistry

    try:
        tool_name_enum = normalize_tool_name(tool_name)
    except ValueError:
        tool_name_enum = None

    result: list[str] = CommandBuilderRegistry.get_command(
        tool_name,
        tool_name_enum,
        Path(cwd) if cwd is not None else None,
    )
    return result


def verify_tool_version(
    definition: ToolDefinition,
    cwd: str | Path | None = None,
    *,
    resolved_commands: ResolvedCommands | None = None,
) -> ToolResult | None:
    """Verify that the tool meets minimum version requirements.

    Uses the cached capability snapshot so version data comes from a single
    probe per binary (path + mtime + TTL). Unavailable tools return an
    ``unavailable`` result instead of raising mid-run.

    When ``LINTRO_ALLOW_VERSION_LAG`` lists the tool (or is ``*``) and the
    binary is present but older than the manifest minimum, proceed with a
    warning instead of skipping. Missing binaries and other hard failures
    still skip. This matches the CI image gate's ``--allow-version-lag``
    policy for Renovate tool bumps against a digest-pinned base image.

    A security scanner whose version output lintro cannot read is refused
    like a known-bad one, and the override does not apply: an unknown version
    cannot be shown to be merely lagging (#3568). Any other tool still runs.

    The check must resolve the same binary the run will use. Verifying a
    different installation can skip the run even though the target project has
    a valid pinned binary, or pass on a binary that never executes (#1727).
    When ``cwd`` and ``resolved_commands`` are both given, the probed command
    is recorded under ``(definition.name, str(cwd))`` so execution reuses it
    instead of resolving again (#2043).

    Args:
        definition: Tool definition with name.
        cwd: Directory the tool will execute in, when known.
        resolved_commands: Run-scoped memo that receives the probed command.

    Returns:
        None if version check passes, or a skip/unavailable result if it fails.
    """
    from lintro.utils.tool_snapshots import (
        below_minimum_result,
        claim_upgrade_suggestion,
        get_tool_snapshot,
        is_strict_missing_tools,
        known_bad_install_hint,
        record_version_lag,
        snapshot_to_unavailable_result,
        upgrade_command,
    )

    snapshot = get_tool_snapshot(
        definition.name,
        cache_root=Path(cwd) if cwd is not None else None,
    )
    if resolved_commands is not None and cwd is not None and snapshot.command:
        resolved_commands[(definition.name, str(cwd))] = snapshot.command

    # Checked before availability: a scanner launched as ``python -m X`` has
    # no resolved path, so its snapshot is unavailable, yet its probe ran and
    # printed no readable version. It is refused like the PATH case (#3568).
    unknown_scanner = snapshot.version_unreadable and bool(
        definition.tool_type & ToolType.SECURITY,
    )
    if not snapshot.available and not unknown_scanner:
        return snapshot_to_unavailable_result(
            snapshot,
            strict=is_strict_missing_tools(),
        )

    if not unknown_scanner and snapshot_is_runnable(snapshot):
        if not snapshot.version_check_passed:
            logger.warning(
                "{} {} is below minimum {} but allowed via {}; proceeding",
                definition.name,
                snapshot.version,
                snapshot.min_version,
                _ALLOW_VERSION_LAG_ENV,
            )
            record_version_lag(
                definition.name,
                version=str(snapshot.version),
                minimum=snapshot.min_version,
            )
        elif snapshot.below_recommended and claim_upgrade_suggestion(
            definition.name,
        ):
            logger.warning(
                "{} {} works but is older than {}, the version lintro tests. "
                "To upgrade, run: {}",
                definition.name,
                snapshot.version,
                snapshot.recommended_version,
                upgrade_command(definition.name),
            )
        return None

    error = snapshot.probe_error or "version check failed"
    if snapshot.known_bad:
        # The install hint's range ("v2.6.0+") can include a known-bad
        # release, so the hint names only the version lintro tests, which
        # `lintro install` puts in its place (#3567).
        hint = known_bad_install_hint(snapshot.recommended_version)
    elif unknown_scanner:
        hint = (
            "Lintro cannot check an unknown version against its minimum or "
            f"known-bad list, and {_ALLOW_VERSION_LAG_ENV} does not apply. "
            f"{known_bad_install_hint(snapshot.recommended_version)}"
        )
    else:
        upgrade = f"To upgrade, run: {upgrade_command(definition.name)}."
        hint = f"{upgrade} {snapshot.remediation_hint or ''}".strip()
    detail = f"{error}. {hint}"

    # A refused security scanner fails the run: skipping it quietly would
    # let a run without the scan read as a clean one (#3556).
    is_security = bool(definition.tool_type & ToolType.SECURITY)
    if is_security:
        error = f"security scanner did not run: {error}"
        detail = f"security scanner did not run, so nothing was scanned. {detail}"

    return below_minimum_result(
        name=definition.name,
        reason=error,
        detail=detail,
        hint=hint,
        strict=True if is_security else None,
    )


def prepare_execution(
    paths: list[str],
    options: dict[str, object],
    definition: ToolDefinition,
    exclude_patterns: list[str],
    include_venv: bool,
    current_options: dict[str, object],
    no_files_message: str = "No files to check.",
    unsupported_files: set[str] | None = None,
) -> PreparedExecution | ToolResult:
    """Prepare execution context with common boilerplate steps.

    This function consolidates repeated patterns:
    - Merge options with defaults
    - Validate input paths
    - Discover files matching patterns (returns early if none found)
    - Verify tool version requirements (skipped when no files match)
    - Compute working directory and relative paths
    - Compute timeout for execution

    Args:
        paths: Input paths to process.
        options: Runtime options to merge with defaults.
        definition: Tool definition.
        exclude_patterns: Patterns to exclude.
        include_venv: Whether to include venv files.
        current_options: Current plugin options.
        no_files_message: Message when no files are found.
        unsupported_files: Optional collector for named files rejected by type.

    Returns:
        Resolved execution inputs, or an early result when no files match or
        the version requirement is not met.
    """
    # Merge runtime options with defaults
    merged_options = dict(current_options)
    merged_options.update(options)

    # Validate paths
    validate_paths(paths)
    if not paths:
        return ToolResult.from_outcome(
            ToolOutcome(execution=NoFiles()),
            name=definition.name,
            output=no_files_message,
        )

    # Discover files matching tool patterns, restricting to the git-diff
    # changed set when a base ref was resolved for this run.
    # A tool whose verdict depends on outside data is never narrowed (#3578).
    diff_base = merged_options.get("diff_base")
    incremental = definition.incremental_cacheable and bool(
        merged_options.get("incremental", False),
    )
    files = discover_files(
        paths=paths,
        definition=definition,
        exclude_patterns=exclude_patterns,
        include_venv=include_venv,
        diff_base=diff_base if isinstance(diff_base, str) else None,
        incremental=incremental,
        unsupported_files=unsupported_files,
    )

    if not files:
        file_type = "files"
        patterns = definition.file_patterns
        if patterns:
            extensions = [p.replace("*", "") for p in patterns if p.startswith("*.")]
            if extensions:
                file_type = "/".join(extensions) + " files"

        return ToolResult.from_outcome(
            ToolOutcome(execution=NoFiles()),
            name=definition.name,
            output=f"No {file_type} found to check.",
        )

    logger.debug(f"Files to process: {files}")

    # Compute cwd and relative paths. Anchor the tool subprocess to the files'
    # project root rather than the commonpath of discovered files, so the path
    # each tool sees for a given file — and thus config ``overrides`` keyed on
    # it — is identical whether the user passed a file, a directory, or ``.``
    # (#1616).
    #
    # Derived before the version check on purpose: the check must resolve the
    # same binary the run will use, which for project-local tools depends on
    # this directory (#1727).
    cwd = get_execution_cwd(files)

    # Check version requirements (only when files exist to check). The gate
    # records the command it probed so execution runs that same binary
    # without resolving it again (#2043).
    resolved_commands: ResolvedCommands = {}
    # Read-only planning runs no tool: a version probe can write files, as
    # Semgrep writes its settings and log (#3677). The plan says so instead.
    version_result = (
        None
        if planning_session() is not None
        else verify_tool_version(
            definition,
            cwd=cwd,
            resolved_commands=resolved_commands,
        )
    )
    # Get timeout (keep as float to preserve precision)
    timeout_value = merged_options.get("timeout")
    timeout = get_effective_timeout(
        timeout_value if isinstance(timeout_value, (int, float)) else None,
        merged_options,
        definition.default_timeout,
    )

    if version_result is not None:
        # A refused tool still reports the version the gate read. Without a
        # read version the result is left for the executor to describe.
        refused_version = cached_tool_version(definition.name, cache_root=Path(cwd))
        if refused_version is None or version_result.run_facts is not None:
            return version_result
        return replace(
            version_result,
            run_facts=RunFacts(
                timeout_budget_seconds=timeout,
                tool_version=refused_version,
            ),
        )

    rel_files = [os.path.relpath(os.path.abspath(f), cwd) for f in files]

    logger.debug(
        f"Prepared execution: {len(files)} files, cwd={cwd}, timeout={timeout}s",
    )
    return PreparedExecution(
        files=files,
        rel_files=rel_files,
        cwd=cwd,
        timeout=timeout,
        resolved_commands=resolved_commands,
        # Read from the gate's own probe; nothing is probed again.
        tool_version=cached_tool_version(definition.name, cache_root=Path(cwd)),
        # Every run of a cacheable tool is tracked, narrowed or not: a full
        # check must be able to remove a stale clean entry (#3578).
        incremental=(
            PendingCheck(
                definition.name,
                cwd,
                snapshot_fingerprints(files),
                narrowed=incremental,
            )
            if definition.incremental_cacheable
            else None
        ),
    )


# -------------------------------------------------------------------------
# Lintro Config Support Functions
# -------------------------------------------------------------------------


def get_lintro_config() -> LintroConfig:
    """Get the current Lintro configuration.

    Returns:
        The current LintroConfig instance.
    """
    from lintro.tools.core.config_injection import _get_lintro_config

    result: LintroConfig = _get_lintro_config()
    return result


def get_enforced_settings(
    lintro_config: LintroConfig | None = None,
) -> dict[str, object]:
    """Get enforced settings as a dictionary.

    Args:
        lintro_config: Optional config to use, or None to get current.

    Returns:
        Dictionary of enforced settings.
    """
    from lintro.tools.core.config_injection import _get_enforced_settings

    config = lintro_config or get_lintro_config()
    result: dict[str, object] = _get_enforced_settings(lintro_config=config)
    return result


def get_enforce_cli_args(
    tool_name: str,
    lintro_config: LintroConfig | None = None,
) -> list[str]:
    """Get CLI arguments for enforced settings.

    Args:
        tool_name: Name of the tool.
        lintro_config: Optional config to use, or None to get current.

    Returns:
        List of CLI arguments for enforced settings.
    """
    from lintro.tools.core.config_injection import _get_enforce_cli_args

    config = lintro_config or get_lintro_config()
    result: list[str] = _get_enforce_cli_args(tool_name=tool_name, lintro_config=config)
    return result


def get_defaults_config_args(
    tool_name: str,
    lintro_config: LintroConfig | None = None,
) -> list[str]:
    """Get CLI arguments for defaults config injection.

    Args:
        tool_name: Name of the tool.
        lintro_config: Optional config to use, or None to get current.

    Returns:
        List of CLI arguments for defaults config.
    """
    from lintro.tools.core.config_injection import _get_defaults_config_args

    config = lintro_config or get_lintro_config()
    result: list[str] = _get_defaults_config_args(
        tool_name=tool_name,
        lintro_config=config,
    )
    return result


def should_use_lintro_config(tool_name: str) -> bool:
    """Check if Lintro config should be used for this tool.

    Args:
        tool_name: Name of the tool.

    Returns:
        True if Lintro config should be used.
    """
    from lintro.tools.core.config_injection import _should_use_lintro_config

    result: bool = _should_use_lintro_config(tool_name=tool_name)
    return result


def build_config_args(
    tool_name: str,
    lintro_config: LintroConfig | None = None,
) -> list[str]:
    """Build combined CLI arguments for config injection.

    Args:
        tool_name: Name of the tool.
        lintro_config: Optional config to use, or None to get current.

    Returns:
        List of combined CLI arguments for config.
    """
    from lintro.tools.core.config_injection import _build_config_args

    config = lintro_config or get_lintro_config()
    result: list[str] = _build_config_args(tool_name=tool_name, lintro_config=config)
    return result
