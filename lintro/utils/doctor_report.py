"""Print-free data layer behind ``lintro doctor``.

``lintro doctor`` grew as one 1000-line click command that interleaved probing
with rendering: the only way to learn whether a binary was present was to let
the command print a Rich table and read it back. That is fine for a terminal
and useless for anything else, which is why the MCP ``lintro_doctor`` tool
(issue #1240) needed the probes extracted rather than reimplemented.

Two layers live here:

* The **raw probes** — :class:`ToolCheckResult`, :func:`check_tool`,
  :func:`collect_tool_checks`, :func:`mcp_extra_status` — moved verbatim out of
  :mod:`lintro.cli_utils.commands.doctor`, which now imports them. The CLI's
  output is unchanged; what changed is that its data collection is importable,
  testable, and free of ``click``/``rich``.
* The **health report** — :class:`DoctorReport`, a list of
  :class:`DoctorCheck` records shaped ``{check, status, detail, remediation}``.
  This is the agent-facing projection: one record per *condition an operator
  can act on* rather than one per tool, because per-tool installation detail is
  already the job of ``lintro_list_tools``.

Nothing here prints, and nothing here raises for an unhealthy environment: a
broken config, a missing provider, and an absent binary are all *data*. The
CLI keeps owning exit codes.
"""

from __future__ import annotations

import shutil
import subprocess  # nosec B404 - subprocess is the only way to ask a binary its version; every call below is a fixed argv list with shell=False
from dataclasses import dataclass
from enum import StrEnum, auto
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from lintro.enums.tool_status import ToolStatus
from lintro.tools.core.install_strategies import get_strategy
from lintro.tools.core.tool_installer import (
    has_path_separator,
    is_resolved_command_discoverable,
    package_json_source,
    package_json_version,
    resolve_version_command,
)
from lintro.tools.core.tool_registry import ManifestRegistry, ManifestTool
from lintro.tools.core.update_channels import (
    VersionAdvisory,
    resolve_channel_binary_path,
)
from lintro.tools.core.version_checking import (
    build_outdated_version_advisory,
    version_probe_answered,
)
from lintro.tools.core.version_parsing import (
    compare_versions,
    extract_version_from_output,
    find_known_bad_version,
)
from lintro.utils.tool_snapshots import known_bad_install_hint

if TYPE_CHECKING:
    from collections.abc import Sequence

    from lintro.config.lintro_config import LintroConfig
    from lintro.models.core.tool_snapshot import ToolSnapshot
    from lintro.tools.core.install_context import RuntimeContext
    from lintro.tools.core.tool_registry import KnownBadVersion

__all__ = [
    "DoctorCheck",
    "DoctorCheckCategory",
    "DoctorCheckStatus",
    "DoctorHealth",
    "DoctorReport",
    "ToolCheckResult",
    "check_tool",
    "collect_doctor_report",
    "collect_tool_checks",
    "mcp_extra_status",
    "tool_status_for_versions",
]

#: Wall-clock budget for a single ``<tool> --version`` probe.
VERSION_PROBE_TIMEOUT_SECONDS: Final[int] = 10


@dataclass
class ToolCheckResult:
    """Result of a tool health check.

    Attributes:
        tool: The manifest tool entry.
        status: ToolStatus value (OK, MISSING, OUTDATED, UNKNOWN).
        installed_version: Detected version string, or None.
        error: Error type if check failed.
        details: Additional error details.
        path: Filesystem path where the tool was found.
        install_hint: Context-aware install command.
        upgrade_hint: Context-aware upgrade command for outdated tools.
        advisory: Structured update advisory when outdated/incompatible.
    """

    tool: ManifestTool
    status: ToolStatus
    installed_version: str | None = None
    error: str | None = None
    details: str | None = None
    path: str | None = None
    install_hint: str = ""
    upgrade_hint: str = ""
    advisory: VersionAdvisory | None = None

    @property
    def installed(self) -> bool:
        """Return whether the tool's binary was found and answered a probe.

        ``UNKNOWN`` counts as installed: the binary ran, lintro just could not
        parse a version out of what it printed. Everything ``MISSING`` covers
        — absent from ``PATH``, non-zero exit, timeout — is reported as not
        installed, because from a caller's point of view the tool cannot run.

        Returns:
            bool: True when the tool is usable.
        """
        return self.status in (
            ToolStatus.OK,
            ToolStatus.OUTDATED,
            ToolStatus.INCOMPATIBLE,
            ToolStatus.UNKNOWN,
        )


def tool_status_for_versions(
    *,
    installed: str,
    recommended: str,
    minimum: str,
    known_bad: Sequence[KnownBadVersion] = (),
) -> ToolStatus:
    """Compare an installed version against recommended and minimum versions.

    Args:
        installed: Installed version string.
        recommended: Recommended/tested version from manifest.
        minimum: Hard minimum compatible version from manifest.
        known_bad: The tool's known-bad releases; one of them is refused like
            a version below the minimum, as the run refuses it (#3556).

    Returns:
        ToolStatus.OK, OUTDATED, INCOMPATIBLE, or UNKNOWN.
    """
    if find_known_bad_version(installed, known_bad) is not None:
        return ToolStatus.INCOMPATIBLE
    try:
        if compare_versions(installed, minimum) < 0:
            return ToolStatus.INCOMPATIBLE
        if compare_versions(installed, recommended) < 0:
            return ToolStatus.OUTDATED
        return ToolStatus.OK
    except ValueError:
        return ToolStatus.UNKNOWN


def _known_bad_details(tool: ManifestTool, installed: str) -> str | None:
    """Say why an installed known-bad release is refused, or None.

    Args:
        tool: Manifest tool entry.
        installed: Installed version string.

    Returns:
        The refusal reason with its reference, or None when not listed.
    """
    entry = find_known_bad_version(installed, tool.known_bad_versions)
    if entry is None:
        return None
    return f"known to give wrong results: {entry.reason} (see {entry.reference})"


def _upgrade_hint(tool: ManifestTool, installed: str, upgrade_hint: str) -> str:
    """Return the upgrade hint, or what to install instead of a known-bad release.

    The install strategy's upgrade command can install the newest release,
    which can be the bad one, so for one the hint names only the version
    lintro tests; ``lintro install`` installs exactly that version (#3567).

    Args:
        tool: Manifest tool entry.
        installed: Installed version string.
        upgrade_hint: The install strategy's upgrade hint.

    Returns:
        The hint to show.
    """
    if find_known_bad_version(installed, tool.known_bad_versions) is None:
        return upgrade_hint
    return known_bad_install_hint(tool.version)


def _check_tool_from_snapshot(
    *,
    tool: ManifestTool,
    snapshot: ToolSnapshot,
    hint: str,
    upgrade_hint: str,
) -> ToolCheckResult:
    """Build a tool check result from a cached capability snapshot.

    Args:
        tool: Manifest tool entry.
        snapshot: ToolSnapshot from the shared probe cache.
        hint: Install hint for the tool.
        upgrade_hint: Upgrade hint for the tool.

    Returns:
        ToolCheckResult with status and details.
    """
    available = snapshot.available
    version = snapshot.version
    binary_path = snapshot.binary_path or None
    probe_error = snapshot.probe_error
    if not available:
        return ToolCheckResult(
            tool=tool,
            status=ToolStatus.MISSING,
            error="probe_failed",
            details=probe_error or "unavailable",
            path=binary_path,
            install_hint=hint,
            upgrade_hint=upgrade_hint,
        )
    if not version:
        return ToolCheckResult(
            tool=tool,
            status=ToolStatus.UNKNOWN,
            error="no_version",
            details=probe_error or "no version",
            path=binary_path,
            install_hint=hint,
            upgrade_hint=upgrade_hint,
        )
    status = tool_status_for_versions(
        installed=version,
        recommended=tool.version,
        minimum=tool.min_version,
        known_bad=tool.known_bad_versions,
    )
    advisory = None
    if status in (ToolStatus.OUTDATED, ToolStatus.INCOMPATIBLE):
        channel_path = resolve_channel_binary_path(
            tool_name=tool.name,
            install_bin=tool.install_bin,
            install_component=tool.install_component,
            probe_path=binary_path,
            which=shutil.which,
        )
        advisory = build_outdated_version_advisory(
            tool=tool.name,
            installed=version,
            latest_known=tool.version,
            binary_path=(
                str(channel_path) if channel_path is not None else binary_path
            ),
            install_package=tool.install_package,
            install_type=tool.install_type,
            channel_override=tool.update_channel,
        )
    return ToolCheckResult(
        tool=tool,
        status=status,
        installed_version=version,
        details=_known_bad_details(tool, version),
        path=binary_path,
        install_hint=hint,
        upgrade_hint=_upgrade_hint(tool, version, upgrade_hint),
        advisory=advisory,
    )


def check_tool(
    *,
    tool: ManifestTool,
    context: RuntimeContext,
    snapshot: ToolSnapshot | None = None,
) -> ToolCheckResult:
    """Check a single tool's installation status and version.

    When a capability ``snapshot`` is provided (from the shared probe cache),
    version/availability come from that snapshot instead of an ad-hoc
    subprocess. Direct subprocess probing remains as a fallback for unit
    tests and environments where the snapshot layer is unavailable.

    Args:
        tool: Manifest tool entry.
        context: Runtime context for install hints.
        snapshot: Optional ToolSnapshot from the shared probe cache.

    Returns:
        ToolCheckResult with status and details.
    """
    strategy = get_strategy(tool.install_type)
    env = context.environment
    if strategy:
        hint = strategy.tool_hint(env, tool, upgrade=False)
        upgrade_hint = strategy.tool_hint(env, tool, upgrade=True)
    else:
        hint = f"Install {tool.name} manually"
        upgrade_hint = f"Upgrade {tool.name} manually"

    if snapshot is not None and not snapshot.available:
        return _check_tool_from_snapshot(
            tool=tool,
            snapshot=snapshot,
            hint=hint,
            upgrade_hint=upgrade_hint,
        )

    if not tool.version_command:
        return ToolCheckResult(
            tool=tool,
            status=ToolStatus.MISSING,
            error="no_command",
            details="No version command defined",
            install_hint=hint,
            upgrade_hint=upgrade_hint,
        )

    command = resolve_version_command(tool, context=context)

    if not is_resolved_command_discoverable(command):
        main_cmd = command[0] if command else ""
        return ToolCheckResult(
            tool=tool,
            status=ToolStatus.MISSING,
            error="not_in_path",
            details=main_cmd,
            install_hint=hint,
            upgrade_hint=upgrade_hint,
        )

    main_cmd = command[0]
    tool_path: str | None
    if Path(main_cmd).is_absolute():
        tool_path = main_cmd
    else:
        tool_path = shutil.which(main_cmd)
        # Wrapper probes (cargo/bash/sh) count as discoverable for install
        # verification because they cannot prove the *tool* is absent. Doctor
        # still needs the host binary on PATH; otherwise subprocess raises
        # FileNotFoundError and we mislabel the miss as os_error (#2026).
        # A path argv0 that is missing was already rejected above (#2042).
        if tool_path is None and not has_path_separator(main_cmd):
            return ToolCheckResult(
                tool=tool,
                status=ToolStatus.MISSING,
                error="not_in_path",
                details=main_cmd,
                install_hint=hint,
                upgrade_hint=upgrade_hint,
            )

    if snapshot is not None:
        return _check_tool_from_snapshot(
            tool=tool,
            snapshot=snapshot,
            hint=hint,
            upgrade_hint=upgrade_hint,
        )

    channel_path = resolve_channel_binary_path(
        tool_name=tool.name,
        install_bin=tool.install_bin,
        install_component=tool.install_component,
        probe_path=tool_path,
        probe_argv0=main_cmd,
        which=shutil.which,
    )
    if channel_path is not None:
        tool_path = str(channel_path)

    try:
        probed = _probe_version(tool, command, tool_path=tool_path)
        if isinstance(probed, _ProbeFailure):
            return ToolCheckResult(
                tool=tool,
                status=probed.status,
                error=probed.error,
                details=probed.details,
                path=tool_path,
                install_hint=hint,
                upgrade_hint=upgrade_hint,
            )
        version = probed
        status = tool_status_for_versions(
            installed=version,
            recommended=tool.version,
            minimum=tool.min_version,
            known_bad=tool.known_bad_versions,
        )
        advisory = None
        if status in (ToolStatus.OUTDATED, ToolStatus.INCOMPATIBLE):
            advisory = build_outdated_version_advisory(
                tool=tool.name,
                installed=version,
                latest_known=tool.version,
                binary_path=tool_path,
                install_package=tool.install_package,
                install_type=tool.install_type,
                channel_override=tool.update_channel,
            )
        return ToolCheckResult(
            tool=tool,
            status=status,
            installed_version=version,
            details=_known_bad_details(tool, version),
            path=tool_path,
            install_hint=hint,
            upgrade_hint=_upgrade_hint(tool, version, upgrade_hint),
            advisory=advisory,
        )
    except subprocess.TimeoutExpired:
        return ToolCheckResult(
            tool=tool,
            status=ToolStatus.MISSING,
            error="timeout",
            path=tool_path,
            install_hint=hint,
            upgrade_hint=upgrade_hint,
        )
    except OSError as e:
        # FileNotFoundError is an OSError subclass; naming both said nothing.
        return ToolCheckResult(
            tool=tool,
            status=ToolStatus.MISSING,
            error="os_error",
            details=str(e),
            path=tool_path,
            install_hint=hint,
            upgrade_hint=upgrade_hint,
        )


@dataclass(frozen=True)
class _ProbeFailure:
    """Why a direct version probe produced no version."""

    status: ToolStatus
    error: str
    details: str


def _probe_version(
    tool: ManifestTool,
    command: list[str],
    *,
    tool_path: str | None,
) -> str | _ProbeFailure:
    """Read a tool's installed version without the snapshot cache.

    A tool that declares ``"version_source": "npm-package-json"`` is never
    run: its version comes from its own ``package.json``, and metadata that
    cannot be read is UNKNOWN, never OK (#3758). Every other tool runs its
    resolved version command.

    Args:
        tool: Manifest tool entry.
        command: Resolved version command.
        tool_path: The tool's executable, when found.

    Returns:
        The version, or why there is none. ``subprocess.TimeoutExpired`` and
        ``OSError`` from the version command propagate to the caller.
    """
    package = package_json_source(tool)
    if package is not None:
        version = package_json_version(tool, command) or (
            package_json_version(tool, [tool_path]) if tool_path else None
        )
        if version:
            return version
        return _ProbeFailure(
            status=ToolStatus.UNKNOWN,
            error="no_version",
            details=f"No readable version in the {package} package.json",
        )
    result = subprocess.run(  # nosec B603 - argv is an internally-built list run with shell=False; binary resolved from a known command, no user shell input
        command,
        capture_output=True,
        text=True,
        timeout=VERSION_PROBE_TIMEOUT_SECONDS,
        check=False,
    )
    output = result.stdout + result.stderr
    if not version_probe_answered(command, result.returncode, output):
        return _ProbeFailure(
            status=ToolStatus.MISSING,
            error="command_failed",
            details=f"Exit {result.returncode}: {output[:100]}",
        )
    version = extract_version_from_output(output, tool.name)
    if not version:
        return _ProbeFailure(
            status=ToolStatus.UNKNOWN,
            error="no_version",
            details=f"Output: {output[:100]}",
        )
    return version


def _snapshot_for_tool(
    *,
    snapshots: dict[str, ToolSnapshot],
    name: str,
) -> ToolSnapshot | None:
    """Look up a capability snapshot, accepting hyphen/underscore aliases.

    Args:
        snapshots: Map returned by ``probe_all_tools``.
        name: Manifest or registry tool name.

    Returns:
        Matching snapshot, or None.
    """
    from lintro.utils.tool_snapshots import lookup_snapshot

    return lookup_snapshot(snapshots=snapshots, name=name)


def collect_tool_checks(
    *,
    registry: ManifestRegistry,
    context: RuntimeContext,
    config: LintroConfig | None = None,
    tool_names: list[str] | None = None,
    check_all: bool = False,
) -> list[ToolCheckResult]:
    """Probe the selected manifest tools and report each one's status.

    Tools the workspace config disables are reported as
    :attr:`ToolStatus.DISABLED` rather than dropped, so a caller can tell
    "turned off here" apart from "not installed" — the distinction the whole
    report exists to make.

    Args:
        registry: Loaded manifest registry.
        context: Runtime context used for install hints.
        config: Workspace config deciding tool enablement. ``None`` behaves
            like ``check_all``.
        tool_names: Explicit tool subset. When given, enablement is ignored:
            an operator naming a tool wants it probed. Names are looked up with
            ``registry.get``, which raises ``KeyError`` for an unknown tool;
            callers validate names before reaching here.
        check_all: Probe every tool regardless of config enablement.

    Returns:
        list[ToolCheckResult]: One result per selected tool, in manifest order.
    """
    from lintro.utils.tool_snapshots import probe_all_tools

    if tool_names:
        tools = [registry.get(name) for name in tool_names]
        snapshots = probe_all_tools(
            tool_names=[t.name for t in tools],
            for_introspection=True,
        )
        return [
            check_tool(
                tool=tool,
                context=context,
                snapshot=_snapshot_for_tool(snapshots=snapshots, name=tool.name),
            )
            for tool in tools
        ]

    all_tools = list(registry.all_tools(include_dev=True))
    if check_all or config is None:
        snapshots = probe_all_tools(
            tool_names=[t.name for t in all_tools],
            for_introspection=True,
        )
        return [
            check_tool(
                tool=tool,
                context=context,
                snapshot=_snapshot_for_tool(snapshots=snapshots, name=tool.name),
            )
            for tool in all_tools
        ]

    enabled = [tool for tool in all_tools if config.is_tool_enabled(tool.name)]
    snapshots = (
        probe_all_tools(
            tool_names=[t.name for t in enabled],
            for_introspection=True,
        )
        if enabled
        else {}
    )
    results: list[ToolCheckResult] = []
    for tool in all_tools:
        if config.is_tool_enabled(tool.name):
            results.append(
                check_tool(
                    tool=tool,
                    context=context,
                    snapshot=_snapshot_for_tool(
                        snapshots=snapshots,
                        name=tool.name,
                    ),
                ),
            )
        else:
            results.append(
                ToolCheckResult(
                    tool=tool,
                    status=ToolStatus.DISABLED,
                    install_hint="",
                    upgrade_hint="",
                ),
            )
    return results


def mcp_extra_status() -> dict[str, str]:
    """Return informational status for the optional ``lintro[mcp]`` extra.

    Missing MCP is reported but never treated as a doctor failure.

    Returns:
        Dict with ``name``, ``status``, ``message``, and ``hint`` keys.
    """
    from lintro.mcp import is_mcp_available

    if is_mcp_available():
        return {
            "name": "mcp",
            "status": ToolStatus.OK.value,
            "message": "Python mcp SDK installed (lintro[mcp])",
            "hint": "Start with: lintro mcp",
        }
    return {
        "name": "mcp",
        "status": ToolStatus.DISABLED.value,
        "message": "optional extra not installed",
        "hint": "uv pip install 'lintro[mcp]'",
    }


class DoctorCheckStatus(StrEnum):
    """Outcome of a single doctor check.

    Attributes:
        OK: The condition holds; nothing to do.
        WARNING: Degraded but usable — an outdated binary, a config
            inconsistency, a credential that could not be probed.
        ERROR: Something an operator must fix before the affected feature
            works at all.
        SKIPPED: The check does not apply to this environment (an optional
            extra that is not installed, AI checks with no AI feature
            enabled). Never counts against health.
    """

    OK = auto()
    WARNING = auto()
    ERROR = auto()
    SKIPPED = auto()


class DoctorCheckCategory(StrEnum):
    """Which part of the environment a doctor check covers.

    Attributes:
        CONFIG: Workspace configuration loading and consistency.
        TOOLS: External tool binaries.
        AI: AI provider availability and authentication.
        EXTRAS: Optional lintro extras such as ``lintro[mcp]``.
    """

    CONFIG = auto()
    TOOLS = auto()
    AI = auto()
    EXTRAS = auto()


class DoctorHealth(StrEnum):
    """Overall verdict for a doctor report.

    Attributes:
        HEALTHY: Every applicable check passed.
        DEGRADED: At least one check reported a warning or an error. A single
            vocabulary covers both, because the actionable question an agent
            asks is "can I trust this environment as-is", and the per-check
            statuses already carry the severity.
    """

    HEALTHY = auto()
    DEGRADED = auto()


#: How a tool/AI :class:`ToolStatus` projects onto a doctor check status.
_STATUS_PROJECTION: Final[dict[ToolStatus, DoctorCheckStatus]] = {
    ToolStatus.OK: DoctorCheckStatus.OK,
    ToolStatus.MISSING: DoctorCheckStatus.ERROR,
    ToolStatus.INCOMPATIBLE: DoctorCheckStatus.ERROR,
    ToolStatus.OUTDATED: DoctorCheckStatus.WARNING,
    # "Ran, but lintro could not read a version out of it" is not proof of a
    # broken environment, so it must not read as one.
    ToolStatus.UNKNOWN: DoctorCheckStatus.WARNING,
    ToolStatus.DISABLED: DoctorCheckStatus.SKIPPED,
}


@dataclass(frozen=True)
class DoctorCheck:
    """One actionable statement about the environment's health.

    Attributes:
        check: Stable machine-readable identifier (``tools.missing``,
            ``ai.cli.claude``). Agents branch on this, so renaming one is a
            breaking change.
        status: The outcome.
        detail: Human-readable description of what was found.
        remediation: The command or config change that resolves it. Empty when
            the check passed or nothing can be done.
        category: Which part of the environment the check covers.
    """

    check: str
    status: DoctorCheckStatus
    detail: str
    remediation: str = ""
    category: DoctorCheckCategory = DoctorCheckCategory.TOOLS

    def to_dict(self) -> dict[str, Any]:
        """Serialize the check to a JSON-compatible dict.

        Returns:
            dict[str, Any]: The check's wire representation.
        """
        return {
            "check": self.check,
            "status": self.status.value,
            "detail": self.detail,
            "remediation": self.remediation,
            "category": self.category.value,
        }


@dataclass(frozen=True)
class DoctorReport:
    """A full environment health report.

    Attributes:
        checks: Every check that was run, in report order.
    """

    checks: tuple[DoctorCheck, ...]

    @property
    def health(self) -> DoctorHealth:
        """Return the overall verdict.

        Returns:
            DoctorHealth: ``DEGRADED`` when any check warned or errored.
        """
        degraded = (DoctorCheckStatus.WARNING, DoctorCheckStatus.ERROR)
        if any(check.status in degraded for check in self.checks):
            return DoctorHealth.DEGRADED
        return DoctorHealth.HEALTHY

    def summary(self) -> dict[str, int]:
        """Count the checks by status.

        Returns:
            dict[str, int]: One count per :class:`DoctorCheckStatus` member,
            plus ``total``.
        """
        counts = {
            status.value: sum(1 for c in self.checks if c.status is status)
            for status in DoctorCheckStatus
        }
        counts["total"] = len(self.checks)
        return counts

    def to_dict(self) -> dict[str, Any]:
        """Serialize the report to a JSON-compatible dict.

        Returns:
            dict[str, Any]: Mapping with ``health``, ``checks``, ``summary``.
        """
        return {
            "health": self.health.value,
            "checks": [check.to_dict() for check in self.checks],
            "summary": self.summary(),
        }


def _config_checks() -> tuple[LintroConfig | None, list[DoctorCheck]]:
    """Load the workspace config and report on it.

    Returns:
        tuple: The loaded config (``None`` when loading failed) and its checks.
    """
    from lintro.config.config_loader import get_config
    from lintro.utils.config_validation import validate_config_consistency

    try:
        config = get_config(reload=True)
    except Exception as exc:
        # Any parse failure is a report line, not a crash.
        return None, [
            DoctorCheck(
                category=DoctorCheckCategory.CONFIG,
                check="config.load",
                status=DoctorCheckStatus.ERROR,
                detail=f"Configuration could not be loaded: {exc}",
                remediation=(
                    "Fix the syntax of .lintro-config.yaml (or [tool.lintro] "
                    "in pyproject.toml), then re-run lintro doctor"
                ),
            ),
        ]

    if config.config_path:
        source = config.config_path
    elif config.global_config_path:
        # A user-level global file is a real config source; reporting
        # "no config file found" here would contradict lintro config (#1235).
        source = f"{config.global_config_path} (user-level global config)"
    else:
        source = "built-in defaults (no config file found)"
    checks = [
        DoctorCheck(
            category=DoctorCheckCategory.CONFIG,
            check="config.load",
            status=DoctorCheckStatus.OK,
            detail=f"Configuration loaded from {source}",
        ),
    ]

    try:
        warnings = validate_config_consistency()
    except Exception as exc:
        # A broken native config must not abort the report.
        warnings = [f"consistency check failed: {exc}"]

    if warnings:
        checks.append(
            DoctorCheck(
                category=DoctorCheckCategory.CONFIG,
                check="config.consistency",
                status=DoctorCheckStatus.WARNING,
                detail="; ".join(warnings),
                remediation=(
                    "Align the native tool configs with lintro's line_length, "
                    "or run lintro config to inspect the effective settings"
                ),
            ),
        )
    else:
        checks.append(
            DoctorCheck(
                category=DoctorCheckCategory.CONFIG,
                check="config.consistency",
                status=DoctorCheckStatus.OK,
                detail="No conflicting settings between lintro and native configs",
            ),
        )
    return config, checks


def _tool_checks(*, config: LintroConfig | None) -> list[DoctorCheck]:
    """Probe every enabled tool and fold the results into two checks.

    One record per tool would put ~40 near-duplicate entries in front of an
    agent that already has ``lintro_list_tools`` for the per-tool view. What
    the report adds is the verdict: is anything missing, is anything too old.

    Args:
        config: Workspace config, or ``None`` when it failed to load.

    Returns:
        list[DoctorCheck]: The ``tools.missing`` and ``tools.versions`` checks.
    """
    from lintro.tools.core.install_context import RuntimeContext

    registry = ManifestRegistry.load()
    results = collect_tool_checks(
        registry=registry,
        context=RuntimeContext.detect(),
        config=config,
    )
    # Dev-tier tools are optional by construction; the CLI already excludes
    # them from its failure counts and the report must agree.
    production = [
        result
        for result in results
        if result.tool.tier != "dev" and result.status is not ToolStatus.DISABLED
    ]
    missing = [r for r in production if r.status is ToolStatus.MISSING]
    incompatible = [r for r in production if r.status is ToolStatus.INCOMPATIBLE]
    outdated = [r for r in production if r.status is ToolStatus.OUTDATED]
    unreadable = [r for r in production if r.status is ToolStatus.UNKNOWN]
    # Enablement is only applied when a config was loaded; saying "enabled"
    # after a failed load would claim a filter that never ran.
    scope = "enabled tool(s)" if config is not None else "tool(s)"

    checks: list[DoctorCheck] = []
    if missing:
        names = sorted(r.tool.name for r in missing)
        checks.append(
            DoctorCheck(
                category=DoctorCheckCategory.TOOLS,
                check="tools.missing",
                status=DoctorCheckStatus.ERROR,
                detail=f"{len(names)} {scope} not installed: " + ", ".join(names),
                remediation=f"lintro install {' '.join(names)}",
            ),
        )
    else:
        checks.append(
            DoctorCheck(
                category=DoctorCheckCategory.TOOLS,
                check="tools.missing",
                status=DoctorCheckStatus.OK,
                detail=f"All {len(production)} {scope} are installed",
            ),
        )

    if incompatible or outdated or unreadable:
        upgradable = sorted(r.tool.name for r in (*incompatible, *outdated))
        parts: list[str] = []
        if incompatible:
            parts.append(
                "below the required minimum: "
                + ", ".join(sorted(r.tool.name for r in incompatible)),
            )
        if outdated:
            parts.append(
                "outdated: " + ", ".join(sorted(r.tool.name for r in outdated)),
            )
        if unreadable:
            parts.append(
                "version unreadable: "
                + ", ".join(sorted(r.tool.name for r in unreadable)),
            )
        checks.append(
            DoctorCheck(
                category=DoctorCheckCategory.TOOLS,
                check="tools.versions",
                # A version below the hard minimum is not "a bit old": lintro
                # skips such a tool outright, so it must not read as a warning
                # when the same status is an error everywhere else.
                status=(
                    DoctorCheckStatus.ERROR
                    if incompatible
                    else DoctorCheckStatus.WARNING
                ),
                detail="; ".join(parts),
                remediation=(
                    f"lintro install --upgrade {' '.join(upgradable)}"
                    if upgradable
                    else "Run the tool manually to see what it reports"
                ),
            ),
        )
    else:
        checks.append(
            DoctorCheck(
                category=DoctorCheckCategory.TOOLS,
                check="tools.versions",
                status=DoctorCheckStatus.OK,
                detail="Every installed tool meets its minimum version",
            ),
        )
    return checks


def _ai_checks(*, config: LintroConfig | None) -> list[DoctorCheck]:
    """Report AI provider availability and authentication.

    Args:
        config: Workspace config, or ``None`` when it failed to load.

    Returns:
        list[DoctorCheck]: One check per AI probe, or a single skipped record
        when no AI feature is enabled or the ``[ai]`` extra is absent.
    """
    if config is None:
        return [
            DoctorCheck(
                category=DoctorCheckCategory.AI,
                check="ai.provider",
                status=DoctorCheckStatus.SKIPPED,
                detail="Configuration could not be loaded, so AI was not checked",
                remediation="Fix the configuration first",
            ),
        ]

    try:
        from lintro.ai.doctor_checks import check_ai_configuration
        from lintro.ai.interface import resolve_ai_config
    except ImportError as exc:
        return [
            DoctorCheck(
                category=DoctorCheckCategory.AI,
                check="ai.extra",
                status=DoctorCheckStatus.SKIPPED,
                detail=f"AI support is not installed: {exc}",
                remediation="uv pip install 'lintro[ai]'",
            ),
        ]

    try:
        results = check_ai_configuration(resolve_ai_config(config))
    except Exception as exc:
        # A malformed ``ai:`` block or a provider whose presence check raises
        # must not take the whole report down with it: the caller asked what is
        # wrong with the environment, and this is an answer.
        return [
            DoctorCheck(
                category=DoctorCheckCategory.AI,
                check="ai.provider",
                status=DoctorCheckStatus.WARNING,
                detail=f"AI configuration could not be checked: {exc}",
                remediation="Review the ai.* settings, then re-run lintro doctor",
            ),
        ]

    if not results:
        return [
            DoctorCheck(
                category=DoctorCheckCategory.AI,
                check="ai.provider",
                status=DoctorCheckStatus.SKIPPED,
                detail="No AI feature is enabled (ai.lint / ai.review)",
                remediation=(
                    "Enable ai.review and set ai.transport in the workspace config"
                ),
            ),
        ]
    return [
        DoctorCheck(
            category=DoctorCheckCategory.AI,
            check=result.name,
            status=_STATUS_PROJECTION.get(result.status, DoctorCheckStatus.WARNING),
            detail=result.message,
            remediation=result.hint,
        )
        for result in results
    ]


def _extras_checks() -> list[DoctorCheck]:
    """Report availability of lintro's optional extras.

    Returns:
        list[DoctorCheck]: The ``extras.mcp`` check. Never an error: the MCP
        SDK being absent is a fact about the install, not a fault.
    """
    info = mcp_extra_status()
    installed = info["status"] == ToolStatus.OK.value
    return [
        DoctorCheck(
            category=DoctorCheckCategory.EXTRAS,
            check="extras.mcp",
            status=(DoctorCheckStatus.OK if installed else DoctorCheckStatus.SKIPPED),
            detail=info["message"],
            remediation=info["hint"],
        ),
    ]


def collect_doctor_report() -> DoctorReport:
    """Run every doctor check against the current working directory.

    The workspace is the process cwd, the same anchor ``lintro doctor`` uses:
    the config file, native tool configs, and ``PATH`` are all resolved from
    there. Callers that need a different root (the MCP server) chdir first.

    Returns:
        DoctorReport: Config, tool, AI, and extras checks.
    """
    config, checks = _config_checks()
    if config is None:
        checks.append(
            DoctorCheck(
                category=DoctorCheckCategory.TOOLS,
                check="tools.availability",
                status=DoctorCheckStatus.SKIPPED,
                detail="Tool probes require a valid execution configuration",
            ),
        )
    else:
        try:
            checks.extend(_tool_checks(config=config))
        except Exception as exc:
            # Doctor must still report config, AI and extras health when an
            # internal probe error prevents an availability verdict.
            checks.append(
                DoctorCheck(
                    category=DoctorCheckCategory.TOOLS,
                    check="tools.availability",
                    status=DoctorCheckStatus.WARNING,
                    detail=f"Tool probes failed: {type(exc).__name__}: {exc}",
                    remediation="Resolve the probe error, then re-run lintro doctor",
                ),
            )
    checks.extend(_ai_checks(config=config))
    checks.extend(_extras_checks())
    return DoctorReport(checks=tuple(checks))
