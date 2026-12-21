"""Cached capability probing for registered Lintro tools.

Probes each tool once (availability, version, capabilities), caches the
result under ``.lintro-cache/tool-snapshots.json`` keyed on binary path,
mtime, and lintro version, and exposes snapshots to check/format runners,
``list-tools``, and ``doctor``.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import shutil
import sys
import sysconfig
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, cast

from loguru import logger

from lintro import __version__
from lintro.enums.probe_failure import ProbeFailure
from lintro.enums.tool_name import normalize_tool_name, tool_name_aliases
from lintro.models.core.tool_snapshot import ToolCapabilities as ToolCapabilities
from lintro.models.core.tool_snapshot import ToolSnapshot as ToolSnapshot
from lintro.tools.core.command_builders import CommandBuilderRegistry, NodeJSBuilder
from lintro.tools.core.node_fallback import (
    EXACT_SEMVER,
    is_registry_fallback_command,
    npx_pin_refusal,
    registry_fallback_install_hint,
    registry_fallback_spec,
    split_npm_spec,
)
from lintro.tools.core.npm_package_version import (
    package_json_source,
    package_json_stamp,
)
from lintro.utils.planning import ProbeRefusedError, planning_session
from lintro.utils.tool_snapshots import (
    SnapshotProvider,
    register_snapshot_provider,
    strict_failure_reason,
)
from lintro.utils.tool_snapshots import (
    lookup_snapshot as lookup_snapshot,
)

if TYPE_CHECKING:
    from lintro.models.core.tool_result import ToolResult
    from lintro.tools.core.tool_registry import ManifestTool
    from lintro.tools.core.version_parsing import ToolVersionInfo

# Default TTL for on-disk snapshot cache (seconds).
DEFAULT_SNAPSHOT_TTL_SECONDS: int = 600

# Relative cache path under the project / cwd root.
SNAPSHOT_CACHE_RELPATH: str = ".lintro-cache/tool-snapshots.json"

_cache_lock = threading.Lock()
_disk_write_lock = threading.Lock()
_memory_caches: dict[Path, dict[str, ToolSnapshot]] = {}
_force_fresh: bool = False
_bypass_disk_cache: bool = False


class UnspecifiedExecutionModeError(ValueError):
    """An ungated plugin lacks evidence that execution can start.

    Attributes:
        snapshot: Diagnostic evidence for introspection, never execution or caching.
    """

    snapshot: ToolSnapshot

    def __init__(self, snapshot: ToolSnapshot) -> None:
        """Keep the diagnostic separate from executable availability evidence.

        Args:
            snapshot: Unavailable snapshot explaining the required plugin migration.
        """
        super().__init__(snapshot.probe_error)
        self.snapshot = snapshot


def _manifest_tool(name: str) -> ManifestTool | None:
    """Resolve version-only manifest entries that have no execution plugin.

    Args:
        name: Manifest or registry spelling of the tool.

    Returns:
        Matching manifest entry, or None when the name is unknown.
    """
    from lintro.tools.core.tool_registry import ManifestRegistry

    registry = ManifestRegistry.load()
    for alias in tool_name_aliases(name):
        if alias in registry:
            return registry.get(alias)
    return None


def _version_source_stamp(name: str, binary_path: str) -> str:
    """Fingerprint the metadata a tool's version is read from, if any.

    Args:
        name: Tool name.
        binary_path: Resolved executable.

    Returns:
        :func:`package_json_stamp` for a tool whose version comes from its
        ``package.json`` (#3758); an empty string for every other tool.
    """
    manifest = _manifest_tool(name) if binary_path else None
    package = package_json_source(manifest) if manifest is not None else None
    if package is None:
        return ""
    return package_json_stamp(binary_path, package)


def _version_source_still_matches(snap: ToolSnapshot) -> bool:
    """Return whether a cached version still describes the installed package.

    For a tool whose version comes from its ``package.json`` (#3758), a
    cached version is served only with a non-empty stamp equal to the
    current one. An entry without a stamp was written by a build that read
    ``--version`` (TypeScript's version for vue-tsc), so it is never trusted.

    Args:
        snap: Cached snapshot with a resolved binary path.

    Returns:
        True for every other tool, or when the stamp still matches.
    """
    manifest = _manifest_tool(snap.name)
    if manifest is None or package_json_source(manifest) is None:
        return True
    if snap.version is not None and not snap.version_source_stamp:
        return False
    return snap.version_source_stamp == _version_source_stamp(
        snap.name,
        snap.binary_path,
    )


def get_executable_command(
    tool_name: str,
    cwd: Path | None = None,
) -> list[str]:
    """Resolve the same command builders used by execution preparation.

    Args:
        tool_name: Registered name to resolve.
        cwd: Execution directory for project-local resolution.

    Returns:
        Command prefix selected for this directory.
    """
    from lintro.tools import tool_manager

    if not tool_manager.is_tool_registered(tool_name):
        manifest = _manifest_tool(tool_name)
        if manifest is not None and manifest.version_command:
            return list(manifest.version_command)
    try:
        normalized = normalize_tool_name(tool_name)
    except ValueError:
        normalized = None
    return CommandBuilderRegistry.get_command(tool_name, normalized, cwd)


def _resolved_binary(command: list[str], *, search_root: Path) -> str:
    """Identify the tool executable behind an interpreter command.

    Args:
        command: Resolved execution or version-probe prefix.
        search_root: Directory in which the command executes.

    Returns:
        Executable path whose mtime changes when the tool is upgraded.
    """
    if not command:
        return ""
    if len(command) >= 3 and command[1] == "-m" and command[0] == sys.executable:
        scripts_dir = sysconfig.get_path("scripts")
        module_binary = (
            shutil.which(command[2], path=scripts_dir) if scripts_dir else None
        )
        if module_binary:
            return module_binary
        # Python's mtime says nothing about the module it launches.
        return ""
    executable = command[0]
    if os.path.dirname(executable) and not os.path.isabs(executable):
        executable = str((search_root / executable).absolute())
    # Match subprocess cwd for relative PATH entries, including empty entries.
    search_path = os.pathsep.join(
        entry if os.path.isabs(entry) else str((search_root / entry).absolute())
        for entry in os.get_exec_path()
    )
    return shutil.which(executable, path=search_path) or ""


def _has_untracked_package(command: list[str], *, search_root: Path) -> bool:
    """Require fresh probes when only a wrapper's identity is known."""
    if not command:
        return False
    if Path(command[0]).name in {
        "bunx",
        "npx",
        "bun",
        "npm",
        "cargo",
        "rustup",
        "rustc",
        "rustdoc",
        "rustfmt",
        "cargo-fmt",
        "cargo-clippy",
        "clippy-driver",
        "rust-analyzer",
        "rust-gdb",
        "rust-gdbgui",
        "rust-lldb",
    }:
        return True
    binary_path = _resolved_binary(command, search_root=search_root)
    if binary_path and Path(binary_path).resolve().name == "rustup":
        # Proxies can also use an arbitrary symlink name.
        return True
    return (
        len(command) >= 3
        and command[1] == "-m"
        and (command[0] != sys.executable or not binary_path)
    )


def _is_cached_snapshot_fresh(snap: ToolSnapshot, *, search_root: Path) -> bool:
    """Return True when a cached snapshot should still be served.

    Available snapshots with a binary path are keyed on path + mtime.
    In-process tools (available, empty path) stay valid until TTL.
    Unavailable empty-path snapshots are re-checked with ``shutil.which`` on
    the resolved executable (``get_executable_command()[0]``) so a binary
    installed inside the TTL window is not served as missing. Alias-only PATH
    checks miss tools whose command name differs from the lintro tool name
    (e.g. ``markdownlint-cli2`` for ``markdownlint``).
    """
    if not snap.available and snap.binary_path:
        # A resolved executable's probe may have failed transiently. Neither
        # memory nor disk should suppress a retry after it recovers.
        return False
    command = get_executable_command(snap.name, cwd=search_root)
    if _has_untracked_package(command, search_root=search_root):
        return False
    if snap.command:
        resolved = _resolved_binary(command, search_root=search_root)
        if tuple(command) != snap.command or resolved != snap.binary_path:
            return False
    if snap.binary_path:
        if not Path(snap.binary_path).exists():
            return False
        return snap.cache_key_matches(
            binary_path=snap.binary_path,
            binary_mtime=_binary_mtime(snap.binary_path),
        ) and _version_source_still_matches(snap)
    from lintro.tools import tool_manager

    if tool_manager.is_tool_registered(snap.name):
        definition = tool_manager.get_tool(snap.name).definition
        if definition.in_process is True:
            return snap.available
        if (
            definition.in_process is None
            and definition.version_command is None
            and definition.min_version is None
        ):
            # Old successful unavailable entries must not bypass migration.
            return False
    return not snap.available and not _resolved_binary(
        command or [snap.name],
        search_root=search_root,
    )


def set_force_fresh_probes(force: bool) -> None:
    """Invalidate memory on the next cycle and bypass disk caches for this run.

    Args:
        force: When True, probes re-run even if a valid cache exists.
    """
    global _force_fresh, _bypass_disk_cache
    with _cache_lock:
        _force_fresh = force
        _bypass_disk_cache = force


def clear_snapshot_cache(
    *,
    cache_root: Path | None = None,
    include_disk: bool = True,
) -> None:
    """Clear in-memory and optionally on-disk tool snapshot caches.

    Args:
        cache_root: Directory containing ``.lintro-cache``; defaults to cwd.
        include_disk: When False, only the in-process memory cache is reset.
    """
    with _cache_lock:
        _memory_caches.clear()
    if not include_disk:
        return
    cache_file = _cache_file_path(cache_root=cache_root)
    try:
        cache_file.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Could not delete snapshot cache {}: {}", cache_file, exc)


def get_snapshot_ttl() -> int:
    """Return the configured snapshot TTL in seconds.

    Returns:
        TTL from the validated execution config.
    """
    from lintro.config.config_loader import get_config

    return get_config().execution.tool_snapshot_ttl


def is_strict_missing_tools() -> bool:
    """Return whether missing tools should fail the run.

    Returns:
        True when ``execution.strict_missing_tools`` is enabled.
    """
    from lintro.config.config_loader import get_config

    return get_config().execution.strict_missing_tools


def _cache_file_path(*, cache_root: Path | None = None) -> Path:
    """Resolve the on-disk snapshot cache path.

    Args:
        cache_root: Optional project root; defaults to the current working directory.

    Returns:
        Absolute path to ``tool-snapshots.json``.
    """
    root = cache_root if cache_root is not None else Path.cwd()
    return (root / SNAPSHOT_CACHE_RELPATH).resolve()


def _binary_mtime(path: str) -> float:
    """Return mtime for ``path``, or 0.0 when unavailable.

    Args:
        path: Filesystem path to the binary.

    Returns:
        Modification time as a float epoch seconds.
    """
    if not path:
        return 0.0
    try:
        return float(os.path.getmtime(path))
    except OSError:
        return 0.0


def _find_native_config(native_configs: list[str], *, search_root: Path) -> bool:
    """Return True when any native config file exists under ``search_root``.

    Args:
        native_configs: Candidate config filenames / relative paths.
        search_root: Directory to search.

    Returns:
        True if at least one native config path exists.
    """
    for name in native_configs:
        candidate = search_root / name
        if candidate.exists():
            return True
    return False


def _unavailable_snapshot(
    name: str,
    *,
    probe_error: str,
    remediation_hint: str | None = None,
    binary_path: str = "",
    binary_mtime: float = 0.0,
    capabilities: ToolCapabilities | None = None,
    min_version: str = "",
    command: tuple[str, ...] = (),
) -> ToolSnapshot:
    """Build an unavailable snapshot with remediation context.

    Args:
        name: Tool name.
        probe_error: Why the tool is unavailable.
        remediation_hint: Optional install hint.
        binary_path: Path if partially resolved.
        binary_mtime: mtime if binary exists but probe failed.
        capabilities: Optional capability flags.
        min_version: Minimum version string for display.
        command: Command used for the failed probe.

    Returns:
        Unavailable ToolSnapshot.
    """
    return ToolSnapshot(
        name=name,
        available=False,
        version=None,
        capabilities=capabilities or ToolCapabilities(),
        probe_error=probe_error,
        remediation_hint=remediation_hint,
        binary_path=binary_path,
        binary_mtime=binary_mtime,
        version_check_passed=False,
        min_version=min_version,
        command=command,
    )


def probe_tool(
    tool_name: str,
    *,
    search_root: Path | None = None,
) -> ToolSnapshot:
    """Probe a single tool's availability, version, and capabilities.

    Args:
        tool_name: Registered tool name (case-insensitive).
        search_root: Execution root for binaries and native configs; defaults to cwd.

    Returns:
        Fresh ToolSnapshot (not read from cache).

    Raises:
        UnspecifiedExecutionModeError: An ungated plugin has no execution evidence.
    """
    from lintro.tools import tool_manager
    from lintro.tools.core.version_checking import get_install_hints
    from lintro.tools.core.version_parsing import check_tool_version

    root = search_root if search_root is not None else Path.cwd()
    name = tool_name.lower()

    if not tool_manager.is_tool_registered(name):
        manifest = _manifest_tool(name)
        if manifest is None or not manifest.version_command:
            return _unavailable_snapshot(
                name,
                probe_error=f"Tool not registered: {name}",
            )
        command = list(manifest.version_command)
        binary_path = _resolved_binary(command, search_root=root)
        snapshot = ToolSnapshot(
            name=name,
            binary_path=binary_path,
            binary_mtime=_binary_mtime(binary_path),
            command=tuple(command),
        )
        version_info = check_tool_version(
            name,
            command,
            append_version=False,
            cwd=root,
        )
        return _snapshot_from_version(
            snapshot,
            version_info,
            get_install_hints().get(name, f"Install {name} and ensure it is on PATH"),
        )

    definition = tool_manager.get_tool(name).definition
    can_fix = bool(definition.can_fix)
    supports_stdin = definition.supports_stdin
    if not isinstance(supports_stdin, bool):
        supports_stdin = None
    config_found = _find_native_config(
        list(definition.native_configs or []),
        search_root=root,
    )
    capabilities = ToolCapabilities(
        can_fix=can_fix,
        supports_stdin=supports_stdin,
        config_found=config_found,
    )

    install_hints = get_install_hints()
    remediation = install_hints.get(name) or install_hints.get(
        name.replace("-", "_"),
        f"Install {name} and ensure it is on PATH",
    )

    # In-process tools (e.g. idiom-review) have no external binary and no
    # version gate — treat them as available without a PATH probe.
    if definition.in_process is True:
        return ToolSnapshot(
            name=name,
            available=True,
            version=None,
            capabilities=capabilities,
            probe_error=None,
            remediation_hint=None,
            binary_path="",
            binary_mtime=0.0,
            version_check_passed=True,
            min_version="",
            recommended_version="",
            below_recommended=False,
        )

    command = get_executable_command(definition.name, cwd=root)
    binary_path = _resolved_binary(command, search_root=root)
    binary_mtime = _binary_mtime(binary_path)

    if definition.version_command is None and definition.min_version is None:
        if not binary_path and definition.in_process is None:
            remediation = (
                "Set ToolDefinition(in_process=True) for an "
                "in-process plugin, or in_process=False for an external tool "
                "and ensure its executable is on PATH."
            )
            raise UnspecifiedExecutionModeError(
                _unavailable_snapshot(
                    name,
                    probe_error=(
                        f"{name}: no executable or version metadata; execution mode is "
                        f"unspecified. {remediation}"
                    ),
                    remediation_hint=remediation,
                    capabilities=capabilities,
                    command=tuple(command),
                ),
            )
        return ToolSnapshot(
            name=name,
            available=bool(binary_path),
            capabilities=capabilities,
            binary_path=binary_path,
            binary_mtime=binary_mtime,
            command=tuple(command),
            version_check_passed=bool(binary_path),
            probe_error=None if binary_path else "Executable not found in PATH",
            remediation_hint=remediation,
            probe_failure=None if binary_path else ProbeFailure.BINARY_MISSING,
        )

    refusal = None if binary_path else _image_registry_refusal(name)
    if refusal is not None:
        return replace(
            _unavailable_snapshot(
                name,
                probe_error=refusal,
                remediation_hint=remediation,
                capabilities=capabilities,
                min_version=definition.min_version or "",
                command=tuple(command),
            ),
            probe_failure=ProbeFailure.BINARY_MISSING,
        )

    if is_registry_fallback_command(command):
        return _registry_fallback_snapshot(
            name,
            command=command,
            search_root=root,
            min_version=definition.min_version or "",
            capabilities=capabilities,
            binary_path=binary_path,
            binary_mtime=binary_mtime,
        )

    # Always run the version probe — do not gate on shutil.which alone.
    # Wrappers (python -m) and test mocks of subprocess.run can succeed even
    # when the bare binary name is absent from PATH.
    version_info = check_tool_version(
        definition.name,
        command,
        append_version=True,
        cwd=root,
    )
    snapshot = ToolSnapshot(
        name=name,
        capabilities=capabilities,
        binary_path=binary_path,
        binary_mtime=binary_mtime,
        command=tuple(command),
        version_source_stamp=_version_source_stamp(name, binary_path),
    )
    return _snapshot_from_version(snapshot, version_info, remediation)


def _image_registry_refusal(name: str) -> str | None:
    """Explain why a Node tool missing from the lintro image is not fetched.

    Args:
        name: Canonical tool name.

    Returns:
        The refusal message for a Node tool under ``LINTRO_TOOLS_IMAGE=1``,
        otherwise None.
    """
    try:
        tool_name_enum = normalize_tool_name(name)
    except ValueError:
        return None
    return NodeJSBuilder().registry_refusal(tool_name_enum)


def _registry_fallback_refusal(
    package: str,
    pinned: str | None,
    min_version: str,
) -> str | None:
    """Explain why a registry-runner pin must not run, if it must not.

    Args:
        package: npm package the runner would install.
        pinned: Version the spec pins, or None when it carries none.
        min_version: Minimum version the tool requires, or empty when none.

    Returns:
        The refusal reason, or None when the pin is exact and meets the
        minimum.
    """
    from lintro.tools.core.version_parsing import compare_versions

    if pinned is None:
        return (
            f"registry fallback for {package} has no version pin; "
            "refusing to run an unpinned package"
        )
    if not EXACT_SEMVER.fullmatch(pinned):
        return (
            f"registry fallback pin {package}@{pinned} is not an exact "
            "version; refusing to run it"
        )
    if not min_version:
        return None
    try:
        below = compare_versions(pinned, min_version) < 0
    except ValueError:
        return (
            f"minimum requirement {min_version} for {package} is not a "
            "comparable version; refusing to run the registry fallback"
        )
    if below:
        return (
            f"registry fallback pin {package}@{pinned} is below "
            f"minimum requirement {min_version}"
        )
    return None


def _npx_refusal(
    command: list[str],
    *,
    package: str,
    pinned: str,
    search_root: Path,
) -> str | None:
    """Refuse an npx command unless npx can only run the pinned package.

    Args:
        command: Resolved registry-runner command.
        package: npm package from the spec.
        pinned: Exact pinned version from the spec.
        search_root: Directory npx would run in.

    Returns:
        The refusal reason, or None for a bunx command or a trusted npx pin.
    """
    if Path(command[0]).name != "npx":
        return None
    return npx_pin_refusal(
        cwd=search_root,
        package=package,
        pin=pinned,
        command=command,
    )


def _registry_fallback_snapshot(
    name: str,
    *,
    command: list[str],
    search_root: Path,
    min_version: str,
    capabilities: ToolCapabilities,
    binary_path: str,
    binary_mtime: float,
) -> ToolSnapshot:
    """Gate a ``bunx``/``npx`` registry-runner command on its pin, offline.

    Nothing is installed locally or on ``PATH``, so the chain fell through to
    a package runner. Running it for ``--version`` would fetch the package
    from the registry during planning (#2043, #940). The version the runner
    would install is the one its spec pins, so the gate reads it from the
    spec instead and compares it with the minimum. A spec without an exact
    pin would let the runner resolve ``@latest``; one pinned below the
    minimum would run a version the gate rejects. Both are refused.

    Args:
        name: Canonical tool name.
        command: Resolved registry-runner command.
        search_root: Directory the runner would execute in.
        min_version: Minimum version the tool requires, or empty when none.
        capabilities: Declared capability evidence.
        binary_path: Resolved runner executable.
        binary_mtime: mtime of the runner executable.

    Returns:
        Runnable snapshot carrying the pinned version, or an unavailable one
        naming why the runner was refused.
    """
    hint = registry_fallback_install_hint(command)
    package, pinned = split_npm_spec(registry_fallback_spec(command) or "")
    refusal = _registry_fallback_refusal(package, pinned, min_version)
    if refusal is None and pinned is not None:
        refusal = _npx_refusal(
            command,
            package=package,
            pinned=pinned,
            search_root=search_root,
        )
    if refusal is not None:
        return _unavailable_snapshot(
            name,
            probe_error=refusal,
            remediation_hint=hint,
            binary_path=binary_path,
            binary_mtime=binary_mtime,
            capabilities=capabilities,
            min_version=min_version,
            command=tuple(command),
        )
    return ToolSnapshot(
        name=name,
        available=True,
        version=pinned,
        capabilities=capabilities,
        remediation_hint=hint,
        binary_path=binary_path,
        binary_mtime=binary_mtime,
        version_check_passed=True,
        min_version=min_version,
        command=tuple(command),
    )


def _snapshot_from_version(
    snapshot: ToolSnapshot,
    version_info: ToolVersionInfo,
    remediation: str,
) -> ToolSnapshot:
    """Combine one version probe with its resolution and capability evidence.

    Args:
        snapshot: Command, path and declared capability evidence.
        version_info: Result of the shared version parser.
        remediation: Installation or upgrade guidance.

    Returns:
        Available, below-minimum or degraded snapshot without re-probing.
    """
    error = version_info.error_message or ""
    # The probe ran and exited 0 but printed no readable version. That holds
    # whether or not an executable path was resolved: ``python -m bandit``
    # without a console script has none, yet the gate must still refuse an
    # unknown security scanner version (#3568).
    version_unreadable = version_info.parse_failed
    unparseable = bool(snapshot.binary_path and version_unreadable)
    passed = (
        version_info.version_check_passed
        and not version_info.probe_failed
        and not version_info.parse_failed
    )
    below_minimum = (
        version_info.current_version is not None and not version_info.probe_failed
    )
    available = passed or unparseable or below_minimum
    # Only the probe knows the cause: an empty binary_path alone does not
    # prove a missing executable (``python -m X`` can launch and exit non-zero).
    probe_failure = None if available else version_info.probe_failure
    # A probe that timed out did launch something (a wrapper such as bunx or
    # python -m), so it is not reported as a missing executable (#2337).
    if (
        not available
        and not snapshot.binary_path
        and not version_unreadable
        and probe_failure is not ProbeFailure.PROBE_TIMEOUT
    ):
        main_cmd = snapshot.command[0] if snapshot.command else snapshot.name
        error = f"{main_cmd} not found in PATH. {error}".strip()
    return replace(
        snapshot,
        available=available,
        version=version_info.current_version if available else None,
        probe_error=None if passed else error or "tool unavailable",
        remediation_hint=remediation,
        version_check_passed=passed or unparseable,
        min_version=version_info.min_version,
        recommended_version=version_info.recommended_version or "",
        below_recommended=version_info.below_recommended,
        known_bad=version_info.known_bad is not None,
        version_unreadable=version_unreadable,
        probe_failure=probe_failure,
        probe_seconds=(
            version_info.probe_seconds
            if probe_failure is ProbeFailure.PROBE_TIMEOUT
            else None
        ),
    )


def _recheck_cached_verdict(snap: ToolSnapshot) -> ToolSnapshot | None:
    """Re-apply the current manifest's version policy to a cached snapshot.

    The cache is keyed on lintro version, binary path and mtime, not on the
    manifest, and an entry written by older code has no ``known_bad`` field.
    A cached verdict is therefore never trusted on the known-bad question
    (#3556): the cached version is checked against the current known-bad
    list on every read, so a release listed after the cache was written is
    refused without a probe.

    An entry for a tool whose version could not be read must say so
    (``version_unreadable``), because the gate refuses such a security
    scanner (#3568); one written without that field is probed again.

    Args:
        snap: Snapshot read from the disk cache.

    Returns:
        The snapshot, refused when its version is now listed, or None when
        the entry must be probed again: it was refused as known-bad but is no
        longer listed, its verdict disagrees with the current minimum, or it
        has no version and does not record that the version was unreadable.
    """
    if not snap.available:
        return snap
    if snap.version is None:
        unflagged_unreadable = snap.probe_error is not None
        return None if unflagged_unreadable and not snap.version_unreadable else snap
    tool = _manifest_tool(snap.name)
    if tool is None:
        return snap

    from lintro.tools.core.version_parsing import (
        compare_versions,
        find_known_bad_version,
        known_bad_refusal,
    )

    entry = find_known_bad_version(snap.version, tool.known_bad_versions)
    if entry is not None:
        return replace(
            snap,
            version_check_passed=False,
            known_bad=True,
            below_recommended=False,
            probe_error=known_bad_refusal(snap.version, entry),
        )
    if snap.known_bad:
        return None
    try:
        meets_minimum = compare_versions(snap.version, tool.min_version) >= 0
    except ValueError:
        return snap
    return snap if meets_minimum == snap.version_check_passed else None


def _load_disk_cache(
    cache_file: Path,
    *,
    ttl: int,
    search_root: Path,
) -> dict[str, ToolSnapshot]:
    """Load snapshots from disk when the cache file is valid.

    Args:
        cache_file: Path to the JSON cache.
        ttl: Maximum age in seconds.
        search_root: Directory used to resolve current commands.

    Returns:
        Fresh entries, or an empty map when missing or corrupt.
    """
    try:
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
    except OSError as exc:
        logger.debug(
            "Could not read tool snapshot cache {}; re-probing: {}",
            cache_file,
            exc,
        )
        return {}
    except ValueError as exc:
        logger.debug("Corrupt tool snapshot cache {}; re-probing: {}", cache_file, exc)
        # Read-only planning treats it as a miss and leaves the file (#3677).
        if planning_session() is None:
            with contextlib.suppress(OSError):
                cache_file.unlink(missing_ok=True)
        return {}

    if not isinstance(raw, dict) or raw.get("lintro_version") != __version__:
        logger.debug("Snapshot cache lintro version mismatch; re-probing")
        return {}

    snapshots_raw = raw.get("snapshots")
    if not isinstance(snapshots_raw, dict):
        return {}

    snapshots: dict[str, ToolSnapshot] = {}
    for name, entry in snapshots_raw.items():
        if not isinstance(entry, dict):
            continue
        # Read old cache files without restarting their TTL on hydration.
        entry = {"probed_at": raw.get("probed_at"), **entry}
        try:
            snap = ToolSnapshot.from_dict(entry)
        except (TypeError, ValueError, KeyError):
            continue
        if snap.name != name or not _within_ttl(snap, ttl):
            continue
        if not _is_cached_snapshot_fresh(snap, search_root=search_root):
            continue
        rechecked = _recheck_cached_verdict(snap)
        if rechecked is None:
            continue
        snapshots[name.lower()] = rechecked

    return snapshots


def _write_disk_cache(
    cache_file: Path,
    snapshots: dict[str, ToolSnapshot],
    *,
    ttl: int,
) -> None:
    """Persist snapshots to disk.

    Args:
        cache_file: Destination JSON path.
        snapshots: Snapshot map to write.
        ttl: TTL recorded in the cache metadata.
    """
    payload = {
        "lintro_version": __version__,
        "probed_at": time.time(),
        "ttl_seconds": ttl,
        "snapshots": {name: snap.to_dict() for name, snap in snapshots.items()},
    }
    tmp_path: Path | None = None
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=cache_file.parent,
            delete=False,
            prefix=f"{cache_file.stem}.",
            suffix=".tmp",
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(json.dumps(payload, indent=2, sort_keys=True))
        tmp_path.replace(cache_file)
    except OSError as exc:
        logger.debug("Failed to write tool snapshot cache {}: {}", cache_file, exc)
    finally:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)


def _probe_all_fresh(
    tool_names: list[str],
    *,
    search_root: Path,
    max_workers: int,
    for_introspection: bool,
) -> tuple[dict[str, ToolSnapshot], dict[str, ToolSnapshot]]:
    """Probe tools in parallel and return the snapshot map.

    Args:
        tool_names: Tool names to probe.
        search_root: Project root for config discovery.
        max_workers: Thread pool size.
        for_introspection: Report registry fallbacks and ambiguous modes without
            executing them or caching their diagnostic snapshots.

    Returns:
        Cacheable snapshots and separate, uncached introspection diagnostics.

    Raises:
        UnspecifiedExecutionModeError: Execution requires a declared plugin mode.
    """
    results: dict[str, ToolSnapshot] = {}
    diagnostics: dict[str, ToolSnapshot] = {}
    if not tool_names:
        return results, diagnostics

    workers = max(1, min(max_workers, len(tool_names)))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {}
        for name in tool_names:
            if for_introspection:
                command = get_executable_command(name, cwd=search_root)
                if is_registry_fallback_command(command):
                    diagnostics[name.lower()] = _unavailable_snapshot(
                        name.lower(),
                        probe_error=(
                            "Tool not installed: registry fallback only; "
                            "introspection does not run package runners"
                        ),
                        remediation_hint=registry_fallback_install_hint(command),
                        command=tuple(command),
                    )
                    continue
            futures[executor.submit(probe_tool, name, search_root=search_root)] = name
        for future in as_completed(futures):
            name = futures[future]
            # Known subprocess failures are classified by check_tool_version.
            # Internal exceptions must reach the executor's error handling.
            try:
                results[name.lower()] = replace(future.result(), probed_at=time.time())
            except UnspecifiedExecutionModeError as exc:
                if not for_introspection:
                    raise
                diagnostics[name.lower()] = exc.snapshot
    return results, diagnostics


def _within_ttl(snap: ToolSnapshot, ttl: int) -> bool:
    """Check an entry's original age, including backwards clock changes."""
    return math.isfinite(snap.probed_at) and 0 <= time.time() - snap.probed_at <= ttl


def _fresh_entries(
    candidates: dict[str, ToolSnapshot],
    *,
    ttl: int,
    search_root: Path,
) -> dict[str, ToolSnapshot]:
    """Validate copied cache candidates without holding the memory lock."""
    return {
        name: snap
        for name, snap in candidates.items()
        if _within_ttl(snap, ttl)
        and _is_cached_snapshot_fresh(snap, search_root=search_root)
    }


def _configured_max_workers() -> int:
    """Return the configured probe parallelism.

    Returns:
        ``execution.max_workers`` from the validated config.
    """
    from lintro.config.config_loader import get_config

    return get_config().execution.max_workers


def _merge_cache_entries(
    cached: dict[str, ToolSnapshot],
    updates: dict[str, ToolSnapshot],
    *,
    prefer_newer: bool = False,
) -> dict[str, ToolSnapshot]:
    """Replace snapshot identities together with all their cached aliases.

    Args:
        cached: Entries already retained for this execution directory.
        updates: Newly loaded or probed entries to publish.
        prefer_newer: Preserve newer evidence when merging concurrent peers.

    Returns:
        Cache map with one spelling per updated tool identity.
    """
    merged = dict(cached)
    for name, snap in updates.items():
        existing = lookup_snapshot(merged, name)
        if (
            prefer_newer
            and existing is not None
            and existing.probed_at > snap.probed_at
        ):
            continue
        for alias in tool_name_aliases(name):
            merged.pop(alias, None)
        merged[name] = snap
    return merged


def probe_all_tools(
    *,
    force: bool = False,
    cache_root: Path | None = None,
    tool_names: list[str] | None = None,
    for_introspection: bool = False,
) -> dict[str, ToolSnapshot]:
    """Probe all registered tools (or a subset), using the snapshot cache.

    Args:
        force: Bypass cache and re-probe.
        cache_root: Directory for ``.lintro-cache``; defaults to cwd.
        tool_names: Optional subset of tool names; defaults to all registered.
        for_introspection: Return uncached diagnostics for registry fallbacks and
            ambiguous modes, without running package runners.
            Execution callers must leave this False to fail closed.

    Returns:
        Mapping of tool name → ToolSnapshot.

    Raises:
        ProbeRefusedError: During read-only planning, when a snapshot is not
            cached; no probe is spawned.
    """
    global _force_fresh

    from lintro.tools import tool_manager

    names = tool_names if tool_names is not None else tool_manager.get_tool_names()
    names = list(dict.fromkeys(n.lower() for n in names))
    search_root = (cache_root if cache_root is not None else Path.cwd()).resolve()
    cache_file = _cache_file_path(cache_root=cache_root)
    ttl = get_snapshot_ttl()

    with _cache_lock:
        if _force_fresh:
            _memory_caches.clear()
            _force_fresh = False
        candidates = dict(_memory_caches.get(cache_file, {}))
        bypass_disk = _bypass_disk_cache

    retained = _fresh_entries(candidates, ttl=ttl, search_root=search_root)
    hits = {name: lookup_snapshot(retained, name) for name in names}
    missing = [name for name, snap in hits.items() if force or snap is None]
    if missing and not force and not bypass_disk:
        disk = _load_disk_cache(cache_file, ttl=ttl, search_root=search_root)
        retained = {**disk, **retained}
        missing = [name for name in missing if lookup_snapshot(retained, name) is None]

    if not missing:
        with _cache_lock:
            _memory_caches[cache_file] = _merge_cache_entries(
                _memory_caches.get(cache_file, {}),
                retained,
                prefer_newer=True,
            )
        return {
            name: snap
            for name in names
            if (snap := lookup_snapshot(retained, name)) is not None
        }

    if planning_session() is not None:
        # Read-only planning spawns no probe: a version probe runs the tool,
        # which can write files (#3677). The caller reports it unconfirmed.
        raise ProbeRefusedError(missing)
    fresh, diagnostics = _probe_all_fresh(
        missing,
        search_root=search_root,
        max_workers=_configured_max_workers(),
        for_introspection=for_introspection,
    )
    with _cache_lock:
        # Preserve peers filled by another tool worker while probing this subset.
        # Candidates rejected above must not override validated disk entries.
        concurrent = {
            name: snap
            for name, snap in _memory_caches.get(cache_file, {}).items()
            if snap is not candidates.get(name)
        }
        merged = _merge_cache_entries(retained, concurrent, prefer_newer=True)
        merged = _merge_cache_entries(merged, fresh)
        _memory_caches[cache_file] = merged

    if planning_session() is not None:
        # Read-only planning keeps what it probed in memory only (#3677).
        return {
            name: snap
            for name in names
            if (snap := lookup_snapshot(merged, name)) is not None
        } | diagnostics
    # Filesystem work stays outside the memory lock. Each entry retains its age.
    with _disk_write_lock:
        with _cache_lock:
            to_write = dict(_memory_caches.get(cache_file, merged))
        _write_disk_cache(cache_file, to_write, ttl=ttl)
    return {
        name: snap
        for name in names
        if (snap := lookup_snapshot(merged, name)) is not None
    } | diagnostics


def get_tool_snapshot(
    tool_name: str,
    *,
    force: bool = False,
    cache_root: Path | None = None,
) -> ToolSnapshot:
    """Return a cached or freshly probed snapshot for one tool.

    Args:
        tool_name: Tool name (case-insensitive).
        force: Bypass cache for this tool.
        cache_root: Optional cache root directory.

    Returns:
        ToolSnapshot for the requested tool.

    Raises:
        RuntimeError: A probe returned no snapshot for the requested tool.
    """
    name = tool_name.lower()
    snapshots = probe_all_tools(
        force=force,
        cache_root=cache_root,
        tool_names=[name],
    )
    if name in snapshots:
        return snapshots[name]
    raise RuntimeError(f"Probe returned no snapshot for {name}")


def cached_tool_version(
    tool_name: str,
    *,
    cache_root: Path | None = None,
) -> str | None:
    """Return the version already probed for a tool in this process.

    Reads the in-memory snapshots only, so it never spawns a probe.

    Args:
        tool_name: Tool name (case-insensitive).
        cache_root: Cache root the tool was probed under.

    Returns:
        The probed version, or ``None`` when no snapshot is held or the
        version was unreadable.
    """
    cache_file = _cache_file_path(cache_root=cache_root)
    with _cache_lock:
        snapshots = dict(_memory_caches.get(cache_file, {}))
    snapshot = lookup_snapshot(snapshots, tool_name.lower())
    return snapshot.version if snapshot is not None else None


def snapshot_to_unavailable_result(
    snapshot: ToolSnapshot,
    *,
    strict: bool | None = None,
) -> ToolResult:
    """Build a ToolResult representing an unavailable tool.

    Args:
        snapshot: Unavailable (or version-failed) tool snapshot.
        strict: Override for ``strict_missing_tools``; None reads config. A
            Node tool missing from the lintro image is strict regardless.

    Returns:
        ToolResult with ``unavailable=True`` and remediation context.
    """
    from lintro.models.core.tool_outcome import ToolOutcome, Unavailable
    from lintro.models.core.tool_result import ToolResult

    strict_missing = is_strict_missing_tools() if strict is None else strict
    # A Node tool missing from the lintro image fails the run whatever the
    # missing-tool policy says: it is an image regression, and skipping it
    # would hide the refused registry fetch (#3619).
    if (
        snapshot.probe_failure is ProbeFailure.BINARY_MISSING
        and _image_registry_refusal(snapshot.name) is not None
    ):
        strict_missing = True
    error = snapshot.probe_error or "tool unavailable"
    hint = snapshot.remediation_hint or ""
    message = f"{snapshot.name} unavailable: {error}"
    if hint:
        message = f"{message}. {hint}"

    # A strict run fails on this row, so its reason carries the remedy (#3371).
    reason = strict_failure_reason(error, hint) if strict_missing else error
    result = ToolResult.from_outcome(
        ToolOutcome(
            execution=Unavailable(
                reason=reason,
                strict=strict_missing,
                probe_failure=snapshot.probe_failure,
                probe_seconds=snapshot.probe_seconds,
            ),
        ),
        name=snapshot.name,
        output=message,
    )
    return result


# The module itself satisfies the provider protocol; dynamic lookup preserves
# one cache authority, including scoped test replacements of probe functions.
register_snapshot_provider(cast(SnapshotProvider, sys.modules[__name__]))
