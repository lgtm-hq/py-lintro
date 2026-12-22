"""Check orchestration helpers for TypeScript-checker plugins."""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - used safely with shell disabled
from dataclasses import dataclass, replace
from enum import StrEnum, auto
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from lintro.models.core.tool_outcome import (
    Checked,
    NoFiles,
    Skipped,
    TimedOut,
    ToolOutcome,
)
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.base_parser import strip_ansi_codes
from lintro.plugins.base import PreparedExecution
from lintro.tools.core.timeout_utils import create_timeout_result
from lintro.utils.option_paths import option_path_value, option_safe_paths
from lintro.utils.tsconfig import (
    discover_tsconfigs,
    has_explicit_scoping,
    partition_files,
    resolve_extends_chain,
)
from lintro.utils.tsconfig_info import TsconfigInfo

if TYPE_CHECKING:
    from lintro.tools.ts_checker.base import TypeScriptCheckerPlugin

__all__ = [
    "check",
]


def check(
    plugin: TypeScriptCheckerPlugin,
    paths: list[str],
    options: dict[str, object],
) -> ToolResult:
    """Check files with the TypeScript checker.

    By default, lintro respects your file selection even when
    tsconfig.json exists, by creating a temporary tsconfig that extends
    your project's config but targets only the specified files. Set
    ``use_project_files=True`` to use native tsconfig file selection.

    Args:
        plugin: TypeScript-checker plugin instance.
        paths: List of file or directory paths to check.
        options: Runtime options that override defaults.

    Returns:
        ToolResult with check results.
    """
    # Merge runtime options
    merged_options = dict(plugin.options)
    merged_options.update(options)

    # Use shared preparation for version check, path validation, discovery
    ctx = plugin.prepare(
        paths,
        merged_options,
        no_files_message=plugin._no_files_message,
    )

    if isinstance(ctx, ToolResult):
        return ctx

    logger.debug(
        "[{}] Discovered {} {} file(s)",
        plugin._tool_label,
        len(ctx.files),
        plugin._file_kind,
    )

    # Determine project configuration strategy
    cwd_path = Path(ctx.cwd)

    # Decide which tsconfig governs which file, then drop the files that
    # governing config would not type-check. Gating runs before the
    # dependency install so a run with nothing to check installs nothing.
    discovered_files = list(ctx.files)
    route = _plan_route(plugin, cwd_path, paths, merged_options)
    gated = _gate_files(plugin, ctx, cwd_path, route)
    if isinstance(gated, ToolResult):
        return gated
    ctx = gated

    installed = _ensure_node_deps(plugin, cwd_path, merged_options)
    if isinstance(installed, ToolResult):
        return installed
    if installed:
        # An ``extends`` parent shipped by an npm package resolves only once
        # it is installed, which can change the governing compiler options.
        route = _plan_route(plugin, cwd_path, paths, merged_options)
        gated = _gate_files(plugin, ctx, cwd_path, route)
        if isinstance(gated, ToolResult):
            return gated
        ctx = gated

    # A scoped tsconfig run natively could select a dropped file again
    # through its own ``include`` glob; remember them so it can be narrowed.
    kept_files = {os.path.abspath(f) for f in ctx.files}
    dropped = frozenset(
        os.path.realpath(f)
        for f in discovered_files
        if os.path.abspath(f) not in kept_files
    )

    if route.kind is _RouteKind.NATIVE:
        return _check_single_project(
            plugin,
            ctx,
            cwd_path,
            merged_options,
            use_project_files=True,
            explicit_project=route.explicit_project,
        )
    if route.kind is _RouteKind.MULTI:
        return _check_multi_project(
            plugin,
            ctx,
            cwd_path,
            list(route.tsconfigs),
            merged_options,
            dropped=dropped,
        )
    return _check_single_project(
        plugin,
        ctx,
        cwd_path,
        merged_options,
        discovered_tsconfig=route.discovered_tsconfig,
        dropped=dropped,
    )


class _RouteKind(StrEnum):
    """How a check run maps its files onto tsconfigs."""

    #: ``use_project_files`` or ``project``: the tsconfig selects the files.
    NATIVE = auto()
    #: Several sub-projects: each file goes to its deepest governing config.
    MULTI = auto()
    #: One project: every file goes to the same (possibly absent) config.
    SINGLE = auto()


@dataclass(frozen=True)
class _Route:
    """The tsconfig layout a check run uses, decided once per run.

    Attributes:
        kind: How files map onto tsconfigs.
        tsconfigs: Discovered configs, deepest-first, for ``MULTI``.
        discovered_tsconfig: Discovered or preferred config for ``SINGLE``.
        explicit_project: The ``project`` option for ``NATIVE``.
    """

    kind: _RouteKind
    tsconfigs: tuple[TsconfigInfo, ...] = ()
    discovered_tsconfig: Path | None = None
    explicit_project: str | None = None


def _plan_route(
    plugin: TypeScriptCheckerPlugin,
    cwd_path: Path,
    paths: list[str],
    options: dict[str, object],
) -> _Route:
    """Decide how this run maps its files onto tsconfigs.

    Args:
        plugin: TypeScript-checker plugin instance.
        cwd_path: Prepared execution working directory.
        paths: Original input paths.
        options: Merged runtime options.

    Returns:
        The route both file gating and execution follow.
    """
    explicit_project_opt = options.get("project")
    explicit_project = str(explicit_project_opt) if explicit_project_opt else None

    # Bypass partitioning when user explicitly controls the config
    if options.get("use_project_files", False) or explicit_project:
        return _Route(kind=_RouteKind.NATIVE, explicit_project=explicit_project)

    # Compute the discovery root (per-tool: cwd by default, common
    # ancestor of input paths for tsc's multi-package support).
    discovery_root = plugin._compute_discovery_root(cwd_path, paths)

    # Discover tsconfigs for multi-project support. When the discovered
    # configs span several directories the inputs cover multiple packages,
    # and multi-project partitioning must keep precedence: each file is
    # checked against its nearest package config, so a root-level
    # preferred config must not short-circuit and route child-package
    # files through the root app config.
    tsconfigs = discover_tsconfigs(discovery_root, plugin.exclude_patterns)
    distinct_dirs = {info.path.parent.resolve() for info in tsconfigs}
    if len(distinct_dirs) > 1:
        return _Route(kind=_RouteKind.MULTI, tsconfigs=tuple(tsconfigs))

    # Single project directory: respect the subclass's preferred tsconfig
    # ordering. A subclass (e.g. VueTscPlugin) may declare a
    # framework-specific config such as ``tsconfig.app.json`` ahead of
    # ``tsconfig.json``; when that preferred config is present it must win
    # over generic discovery, which would otherwise select
    # ``tsconfig.json`` and bypass the Vue preference (issue #1112).
    # ``tsc`` — whose sole candidate is ``tsconfig.json`` — is unaffected.
    preferred_tsconfig = plugin._preferred_candidate_tsconfig(discovery_root)
    if preferred_tsconfig is not None:
        logger.debug(
            "[{}] Using preferred tsconfig ahead of discovery: {}",
            plugin._tool_label,
            preferred_tsconfig,
        )
        return _Route(
            kind=_RouteKind.SINGLE,
            discovered_tsconfig=preferred_tsconfig,
        )

    if len(tsconfigs) > 1:
        return _Route(kind=_RouteKind.MULTI, tsconfigs=tuple(tsconfigs))

    # Pass the discovered tsconfig (if any) so _check_single_project
    # doesn't have to re-discover it from a potentially different cwd.
    return _Route(
        kind=_RouteKind.SINGLE,
        discovered_tsconfig=tsconfigs[0].path if tsconfigs else None,
    )


def _resolve_base_tsconfig(
    plugin: TypeScriptCheckerPlugin,
    cwd_path: Path,
    *,
    discovered_tsconfig: Path | None,
    explicit_project: str | None,
) -> Path | None:
    """Return the tsconfig a single-project run is based on.

    Args:
        plugin: TypeScript-checker plugin instance.
        cwd_path: Working directory.
        discovered_tsconfig: Discovered or preferred tsconfig, if any.
        explicit_project: Explicit ``--project`` path, if any.

    Returns:
        The base tsconfig path, or ``None`` when there is none.
    """
    if discovered_tsconfig is not None:
        return discovered_tsconfig
    if explicit_project:
        explicit_path = Path(explicit_project)
        if not explicit_path.is_absolute():
            explicit_path = (cwd_path / explicit_path).resolve()
        # ``--project`` also accepts a directory; callers parse the file.
        if explicit_path.is_dir():
            explicit_path = explicit_path / "tsconfig.json"
        if explicit_path.is_file():
            return explicit_path
    return plugin._find_tsconfig(cwd_path)


def _governing_partitions(
    plugin: TypeScriptCheckerPlugin,
    ctx: PreparedExecution,
    cwd_path: Path,
    route: _Route,
) -> list[tuple[TsconfigInfo | None, list[str]]] | None:
    """Group the discovered files by the tsconfig that governs each one.

    Args:
        plugin: TypeScript-checker plugin instance.
        ctx: Prepared execution context with discovered files.
        cwd_path: Working directory.
        route: The route this run follows.

    Returns:
        ``(governing tsconfig, files)`` pairs, or ``None`` when a tsconfig
        selects the files natively and the discovered list is not used.
    """
    if route.kind is _RouteKind.MULTI:
        return partition_files(
            ctx.files,
            list(route.tsconfigs),
            log_label=plugin._tool_label,
        )
    base_tsconfig = _resolve_base_tsconfig(
        plugin,
        cwd_path,
        discovered_tsconfig=route.discovered_tsconfig,
        explicit_project=route.explicit_project,
    )
    if route.kind is _RouteKind.NATIVE and base_tsconfig is not None:
        return None
    if base_tsconfig is None:
        return [(None, list(ctx.files))]
    # The one tsconfig governs only files under its own directory, as on
    # the multi-project route. Files outside it are ungoverned: TypeScript
    # there is still checked, but its compiler options (``checkJs``) must
    # not decide for them.
    info = resolve_extends_chain(base_tsconfig)
    project_dir = base_tsconfig.parent.resolve()
    governed: list[str] = []
    ungoverned: list[str] = []
    for file_path in ctx.files:
        if Path(os.path.abspath(file_path)).resolve().is_relative_to(project_dir):
            governed.append(file_path)
        else:
            ungoverned.append(file_path)
    return [(info, governed), (None, ungoverned)]


def _gate_files(
    plugin: TypeScriptCheckerPlugin,
    ctx: PreparedExecution,
    cwd_path: Path,
    route: _Route,
) -> PreparedExecution | ToolResult:
    """Keep only the files each governing tsconfig would type-check.

    Each tsconfig partition is gated on its own compiler options, so one
    package's settings never widen what a sibling package checks.

    Args:
        plugin: TypeScript-checker plugin instance.
        ctx: Prepared execution context with discovered files.
        cwd_path: Working directory.
        route: The route this run follows.

    Returns:
        The context narrowed to the checkable files, or a no-files result
        when none remain.
    """
    partitions = _governing_partitions(plugin, ctx, cwd_path, route)
    if partitions is None:
        return ctx
    keep: set[str] = set()
    for tsconfig_info, project_files in partitions:
        keep.update(
            os.path.abspath(f)
            for f in plugin._checkable_files(project_files, tsconfig_info)
        )
    kept = [
        (abs_file, rel_file)
        for abs_file, rel_file in zip(ctx.files, ctx.rel_files, strict=True)
        if os.path.abspath(abs_file) in keep
    ]
    if len(kept) == len(ctx.files):
        return ctx
    if not kept:
        logger.debug(
            "[{}] No discovered file is checkable under its tsconfig",
            plugin._tool_label,
        )
        return ToolResult.from_outcome(
            ToolOutcome(execution=NoFiles()),
            name=plugin.definition.name,
            output=plugin._no_checkable_files_message,
        )
    logger.debug(
        "[{}] Checking {} of {} discovered file(s)",
        plugin._tool_label,
        len(kept),
        len(ctx.files),
    )
    return replace(
        ctx,
        files=[abs_file for abs_file, _ in kept],
        rel_files=[rel_file for _, rel_file in kept],
    )


def _ensure_node_deps(
    plugin: TypeScriptCheckerPlugin,
    cwd_path: Path,
    options: dict[str, object],
) -> bool | ToolResult:
    """Install Node.js dependencies when they are missing and allowed.

    Args:
        plugin: TypeScript-checker plugin instance.
        cwd_path: Working directory.
        options: Merged runtime options.

    Returns:
        ``True`` when dependencies were installed now, ``False`` when none
        were needed, or a skipped result when they are missing.
    """
    from lintro.utils.node_deps import install_node_deps, should_install_deps

    try:
        needs_install = should_install_deps(cwd_path)
    except PermissionError as e:
        logger.warning("[{}] {}", plugin._tool_label, e)
        return ToolResult.from_outcome(
            ToolOutcome(execution=Skipped("directory not writable")),
            name=plugin.definition.name,
            output=f"Skipping {plugin._tool_label}: {e}",
        )

    if not needs_install:
        return False

    if not options.get("auto_install", False):
        return ToolResult.from_outcome(
            ToolOutcome(execution=Skipped("node_modules not found")),
            name=plugin.definition.name,
            output=(
                "node_modules not found. Use --auto-install to install dependencies."
            ),
        )

    logger.info(
        "[{}] Auto-installing Node.js dependencies...",
        plugin._tool_label,
    )
    install_ok, install_output = install_node_deps(cwd_path)
    if not install_ok:
        logger.warning(
            "[{}] Auto-install failed, skipping: {}",
            plugin._tool_label,
            install_output,
        )
        return ToolResult.from_outcome(
            ToolOutcome(execution=Skipped("auto-install failed")),
            name=plugin.definition.name,
            output=(
                f"Skipping {plugin._tool_label}: auto-install failed.\n"
                f"{install_output}"
            ),
        )
    logger.info(
        "[{}] Dependencies installed successfully",
        plugin._tool_label,
    )
    return True


def _check_single_project(
    plugin: TypeScriptCheckerPlugin,
    ctx: PreparedExecution,
    cwd_path: Path,
    options: dict[str, object],
    *,
    use_project_files: bool = False,
    explicit_project: str | None = None,
    discovered_tsconfig: Path | None = None,
    dropped: frozenset[str] = frozenset(),
) -> ToolResult:
    """Run the checker against a single project.

    Args:
        plugin: TypeScript-checker plugin instance.
        ctx: Prepared execution context with discovered files.
        cwd_path: Working directory.
        options: Merged runtime options.
        use_project_files: Use native tsconfig file selection.
        explicit_project: Explicit ``--project`` path.
        discovered_tsconfig: Pre-discovered tsconfig path from
            :func:`discover_tsconfigs`, avoiding re-discovery from a
            potentially different cwd.
        dropped: Resolved paths of discovered files that file gating
            removed, which a scoped tsconfig must not select again.

    Returns:
        ToolResult with check results.
    """
    temp_tsconfig: Path | None = None
    project_path: str | None = None

    try:
        # Resolve explicit_project first so framework detection runs
        # against the project the user pointed at, not cwd_path.
        base_tsconfig = _resolve_base_tsconfig(
            plugin,
            cwd_path,
            discovered_tsconfig=discovered_tsconfig,
            explicit_project=explicit_project,
        )

        # Per-project framework detection. Use the tsconfig's project_dir
        # when available (so a sub-project nested under cwd is still
        # detected), falling back to cwd_path when no tsconfig was found.
        # Tools without framework detection return None here (no-op).
        detection_dir = base_tsconfig.parent if base_tsconfig else cwd_path
        framework_info = plugin._detect_framework_project(detection_dir)
        if framework_info:
            framework_name, recommended_tool = framework_info
            return ToolResult.from_outcome(
                ToolOutcome(execution=Skipped(f"deferred to {recommended_tool}")),
                name=plugin.definition.name,
                output=(
                    f"SKIPPED: {framework_name} project detected.\n"
                    f"{framework_name} has its own type checker that handles "
                    f"framework-specific syntax.\n"
                    f"Use '{recommended_tool}' instead: "
                    f"lintro check . --tools {recommended_tool}"
                ),
            )

        if use_project_files or explicit_project:
            project_path = explicit_project or (
                str(base_tsconfig) if base_tsconfig else None
            )
            logger.debug(
                "[{}] Using native tsconfig file selection: {}",
                plugin._tool_label,
                project_path,
            )
        elif base_tsconfig:
            # Issue #851: respect tsconfig include/exclude/files scoping.
            # When the tsconfig has explicit scoping, run the checker -p
            # directly instead of creating a temp tsconfig that overrides
            # include.
            tsconfig_info = resolve_extends_chain(base_tsconfig)
            if has_explicit_scoping(tsconfig_info):
                narrowed = _narrow_scoped_project(
                    plugin,
                    tsconfig_info,
                    dropped=dropped,
                    timeout=ctx.timeout,
                )
                if narrowed is None:
                    project_path = str(base_tsconfig)
                    logger.info(
                        "[{}] Respecting native tsconfig scoping: {}",
                        plugin._tool_label,
                        base_tsconfig,
                    )
                elif not narrowed:
                    return ToolResult.from_outcome(
                        ToolOutcome(execution=NoFiles()),
                        name=plugin.definition.name,
                        output=plugin._no_checkable_files_message,
                    )
                else:
                    temp_tsconfig = plugin._create_temp_tsconfig(
                        base_tsconfig=base_tsconfig,
                        files=narrowed,
                        cwd=cwd_path,
                    )
                    project_path = str(temp_tsconfig)
            else:
                temp_tsconfig = plugin._create_temp_tsconfig(
                    base_tsconfig=base_tsconfig,
                    files=ctx.rel_files,
                    cwd=cwd_path,
                )
                project_path = str(temp_tsconfig)
                logger.debug(
                    "[{}] Using temp tsconfig for file targeting: {}",
                    plugin._tool_label,
                    project_path,
                )
        else:
            project_path = None
            logger.debug(
                "[{}] No tsconfig.json found, passing files directly",
                plugin._tool_label,
            )

        return _run_and_parse(
            plugin,
            ctx=ctx,
            project_path=project_path,
            options=options,
        )
    finally:
        if temp_tsconfig and temp_tsconfig.exists():
            try:
                temp_tsconfig.unlink()
                logger.debug(
                    "[{}] Cleaned up temp tsconfig: {}",
                    plugin._tool_label,
                    temp_tsconfig,
                )
            except OSError as e:
                logger.warning(
                    "[{}] Failed to clean up temp tsconfig: {}",
                    plugin._tool_label,
                    e,
                )


def _check_multi_project(
    plugin: TypeScriptCheckerPlugin,
    ctx: PreparedExecution,
    cwd_path: Path,
    tsconfigs: list[Any],
    options: dict[str, object],
    *,
    dropped: frozenset[str] = frozenset(),
) -> ToolResult:
    """Run the checker against each discovered sub-project and aggregate.

    Args:
        plugin: TypeScript-checker plugin instance.
        ctx: Prepared execution context with discovered files.
        cwd_path: Working directory (monorepo root).
        tsconfigs: Discovered TsconfigInfo objects, deepest-first.
        options: Merged runtime options.
        dropped: Resolved paths of discovered files that file gating
            removed, which a scoped tsconfig must not select again.

    Returns:
        Aggregated ToolResult across all sub-projects.
    """
    partitions = partition_files(ctx.files, tsconfigs, log_label=plugin._tool_label)

    all_issues: list[Any] = []
    output_sections: list[str] = []
    temp_files: list[Path] = []
    any_succeeded = False
    had_subproject_error = False
    any_subproject_timed_out = False
    coverage: bool | None = False

    try:
        for tsconfig_info, project_files in partitions:
            if not project_files and tsconfig_info is not None:
                continue

            project_dir = tsconfig_info.project_dir if tsconfig_info else cwd_path

            # Per-project framework detection (no-op for tools without it)
            if tsconfig_info is not None:
                framework_info = plugin._detect_framework_project(project_dir)
                if framework_info:
                    framework_name, recommended_tool = framework_info
                    try:
                        rel = project_dir.relative_to(cwd_path)
                    except ValueError:
                        rel = project_dir
                    output_sections.append(
                        f"── {rel} ──\n"
                        f"  Skipped: {framework_name} project "
                        f"(use {recommended_tool})",
                    )
                    # An intentional skip is not a failure — mark as
                    # succeeded so an all-framework monorepo doesn't
                    # report as failed.
                    any_succeeded = True
                    continue

            # Determine project_path for this sub-project
            selection = _sub_project_config(
                plugin,
                tsconfig_info,
                project_files,
                project_dir,
                dropped=dropped,
                timeout=ctx.timeout,
            )
            if selection is None:
                # Every file the scoped config selects was dropped, so this
                # sub-project has nothing to check; that is not a failure.
                any_succeeded = True
                continue
            project_path, temp_tsconfig = selection
            if temp_tsconfig is not None:
                temp_files.append(temp_tsconfig)

            # Build and run
            cmd = plugin._build_command(
                # Guard against option and argument-file parsing (#3584).
                files=(
                    option_safe_paths(
                        [os.path.relpath(f, project_dir) for f in project_files],
                    )
                    if not project_path
                    else []
                ),
                project_path=project_path,
                options=options,
                cwd=Path(project_dir),
            )

            try:
                proc_success, output = plugin._run_subprocess(
                    cmd=cmd,
                    timeout=ctx.timeout,
                    cwd=str(project_dir),
                )
            except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
                logger.warning(
                    "[{}] Sub-project {} failed: {}",
                    plugin._tool_label,
                    project_dir,
                    e,
                )
                had_subproject_error = True
                if isinstance(e, subprocess.TimeoutExpired):
                    any_subproject_timed_out = True
                continue

            if proc_success:
                any_succeeded = True
            else:
                had_subproject_error = True
            issues = plugin._parse_output(output or "")
            all_issues.extend(issues)
            # Clean execution on selected source also establishes coverage.
            # Preserve affirmative evidence from earlier projects on failure.
            coverage = bool(proc_success or issues) or coverage or None

            try:
                rel_project = project_dir.relative_to(cwd_path)
            except ValueError:
                rel_project = project_dir
            count = len(issues)
            section = f"── {rel_project} ({count} issue{'s' if count != 1 else ''}) ──"
            output_sections.append(section)

        total_issues = len(all_issues)
        output_text = "\n".join(output_sections) if output_sections else None
        success = any_succeeded and not had_subproject_error and total_issues == 0
        return ToolResult.from_outcome(
            ToolOutcome(
                execution=(
                    TimedOut(output_text)
                    if any_subproject_timed_out
                    else Checked(success=success, inspected_files=coverage)
                ),
                issues_count=total_issues,
            ),
            name=plugin.definition.name,
            output=output_text,
            issues=all_issues,
        )
    finally:
        for temp in temp_files:
            try:
                if temp.exists():
                    temp.unlink()
            except OSError:
                pass


def _sub_project_config(
    plugin: TypeScriptCheckerPlugin,
    tsconfig_info: TsconfigInfo | None,
    project_files: list[str],
    project_dir: Path,
    *,
    dropped: frozenset[str],
    timeout: int | float | None,
) -> tuple[str | None, Path | None] | None:
    """Choose the ``--project`` config for one sub-project.

    Args:
        plugin: TypeScript-checker plugin instance.
        tsconfig_info: Governing tsconfig, or ``None`` for ungoverned files.
        project_files: Absolute paths of the files assigned to it.
        project_dir: Directory the checker runs in.
        dropped: Resolved paths of discovered files that gating removed.
        timeout: Timeout for a ``--showConfig`` call.

    Returns:
        ``(project path, temp tsconfig to delete)``; the project path is
        ``None`` when files are passed directly. ``None`` when the scoped
        tsconfig selects nothing but dropped files and must not run.
    """
    if tsconfig_info is None:
        return None, None
    if has_explicit_scoping(tsconfig_info):
        narrowed = _narrow_scoped_project(
            plugin,
            tsconfig_info,
            dropped=dropped,
            timeout=timeout,
        )
        if narrowed is None:
            return str(tsconfig_info.path), None
        if not narrowed:
            return None
        files = narrowed
    else:
        files = [os.path.relpath(f, project_dir) for f in project_files]
    temp_tsconfig = plugin._create_temp_tsconfig(
        tsconfig_info.path,
        files,
        project_dir,
    )
    return str(temp_tsconfig), temp_tsconfig


def _narrow_scoped_project(
    plugin: TypeScriptCheckerPlugin,
    tsconfig_info: TsconfigInfo,
    *,
    dropped: frozenset[str],
    timeout: int | float | None,
) -> list[str] | None:
    """Remove dropped files from what a scoped tsconfig selects natively.

    A tsconfig with explicit ``include``/``files``/``exclude`` runs as-is,
    so its own glob can select a file that gating removed, such as
    JavaScript under a nested tsconfig that disables ``checkJs``. tsc's
    ``--showConfig`` lists the files the tsconfig selects; any dropped file
    in that list is taken out.

    Args:
        plugin: TypeScript-checker plugin instance.
        tsconfig_info: Effective scoped tsconfig.
        dropped: Resolved paths of discovered files that gating removed.
        timeout: Timeout for the ``--showConfig`` call.

    Returns:
        Absolute paths the tsconfig should check, ``[]`` when it selects
        nothing else, or ``None`` when its native selection can run as-is.
    """
    options = tsconfig_info.compiler_options
    loads_javascript = (
        options.get("allowJs") is True
        or options.get("checkJs") is True
        or tsconfig_info.unresolved_extends
    )
    # Gating only drops JavaScript, which tsc never selects without allowJs.
    if not dropped or not loads_javascript:
        return None
    native = _native_project_files(plugin, tsconfig_info.path, timeout=timeout)
    if native is None:
        return None
    narrowed = [f for f in native if os.path.realpath(f) not in dropped]
    if len(narrowed) == len(native):
        return None
    logger.debug(
        "[{}] Narrowed {} to {} of {} natively selected file(s)",
        plugin._tool_label,
        tsconfig_info.path,
        len(narrowed),
        len(native),
    )
    return narrowed


def _native_project_files(
    plugin: TypeScriptCheckerPlugin,
    tsconfig_path: Path,
    *,
    timeout: int | float | None,
) -> list[str] | None:
    """List the root files a tsconfig selects, using tsc's ``--showConfig``.

    Args:
        plugin: TypeScript-checker plugin instance.
        tsconfig_path: tsconfig to inspect.
        timeout: Timeout for the call.

    Returns:
        Absolute paths of the selected files, or ``None`` when tsc could
        not list them.
    """
    project_dir = tsconfig_path.parent
    cmd = [
        *plugin._command_prefix(cwd=project_dir),
        "--project",
        option_path_value(str(tsconfig_path)),
        "--showConfig",
    ]
    try:
        result = plugin._run_subprocess_result(
            cmd=cmd,
            timeout=timeout,
            cwd=str(project_dir),
        )
        config = json.loads(result.stdout) if result.returncode == 0 else None
    except (subprocess.TimeoutExpired, OSError, ValueError) as e:
        logger.debug(
            "[{}] Could not list files for {}: {}",
            plugin._tool_label,
            tsconfig_path,
            e,
        )
        return None
    files = config.get("files") if isinstance(config, dict) else None
    if not isinstance(files, list) or not all(isinstance(f, str) for f in files):
        return None
    return [os.path.normpath(os.path.join(project_dir, f)) for f in files]


def _run_and_parse(
    plugin: TypeScriptCheckerPlugin,
    ctx: PreparedExecution,
    project_path: str | None,
    options: dict[str, object],
) -> ToolResult:
    """Build the checker command, run it, and parse the output.

    Args:
        plugin: TypeScript-checker plugin instance.
        ctx: Prepared execution context.
        project_path: ``--project`` path or ``None``.
        options: Merged runtime options.

    Returns:
        ToolResult with parsed issues.
    """
    cmd = plugin._build_command(
        files=ctx.rel_files if not project_path else [],
        project_path=project_path,
        options=options,
        cwd=Path(ctx.cwd),
    )
    logger.debug(
        "[{}] Running with cwd={} and cmd={}",
        plugin._tool_label,
        ctx.cwd,
        cmd,
    )

    try:
        success, output = plugin._run_subprocess(
            cmd=cmd,
            timeout=ctx.timeout,
            cwd=ctx.cwd,
        )
    except subprocess.TimeoutExpired:
        timeout_result = create_timeout_result(
            tool=plugin,
            timeout=ctx.timeout,
            cmd=cmd,
        )
        return ToolResult.from_outcome(
            ToolOutcome(
                execution=TimedOut(timeout_result.output),
                issues_count=timeout_result.issues_count,
            ),
            name=plugin.definition.name,
            issues=timeout_result.issues,
        )
    except FileNotFoundError as e:
        return ToolResult.from_outcome(
            ToolOutcome(execution=Checked(success=False, inspected_files=False)),
            name=plugin.definition.name,
            output=plugin._not_found_output(e),
        )
    except OSError as e:
        logger.error(
            "[{}] Failed to run {}: {}",
            plugin._tool_label,
            plugin._tool_label,
            e,
        )
        return ToolResult.from_outcome(
            ToolOutcome(execution=Checked(success=False, inspected_files=False)),
            name=plugin.definition.name,
            output=f"{plugin._tool_label} execution failed: " + str(e),
        )

    # Parse output (parser handles ANSI stripping internally)
    all_issues = plugin._parse_output(output or "")
    issues_count = len(all_issues)

    # Normalize output for fallback substring matching below
    normalized_output = strip_ansi_codes(output) if output else ""

    # Categorize issues into type errors vs dependency errors
    type_errors, dependency_errors = plugin._categorize_issues(all_issues)

    # If we have dependency errors, provide helpful guidance
    if dependency_errors:
        missing_modules = plugin._extract_missing_modules(dependency_errors)
        dep_output_lines = [
            "Missing dependencies detected:",
            f"  {len(dependency_errors)} dependency error(s)",
        ]
        if missing_modules:
            modules_str = ", ".join(missing_modules[:10])
            if len(missing_modules) > 10:
                modules_str += f", ... (+{len(missing_modules) - 10} more)"
            dep_output_lines.append(f"  Missing: {modules_str}")

        dep_output_lines.extend(
            [
                "",
                "Suggestions:",
                "  - Run 'bun install' or 'npm install' in your project",
                "  - Use '--auto-install' flag to auto-install dependencies",
                "  - If using Docker, ensure node_modules is available",
            ],
        )

        if type_errors:
            dep_output_lines.insert(0, f"Type errors: {len(type_errors)}")
            dep_output_lines.insert(1, "")

        return ToolResult.from_outcome(
            ToolOutcome(
                execution=Checked(success=False, inspected_files=True),
                issues_count=issues_count,
            ),
            name=plugin.definition.name,
            output="\n".join(dep_output_lines),
            issues=all_issues,
        )

    if not success and issues_count == 0 and normalized_output:
        if (
            "Cannot find type definition file" in normalized_output
            or "Cannot find module" in normalized_output
        ):
            return ToolResult.from_outcome(
                ToolOutcome(execution=Checked(success=False)),
                name=plugin.definition.name,
                output=plugin._config_error_output(normalized_output),
            )

        return ToolResult.from_outcome(
            ToolOutcome(execution=Checked(success=False)),
            name=plugin.definition.name,
            output=normalized_output or f"{plugin._tool_label} execution failed.",
        )

    if not success and issues_count == 0:
        return ToolResult.from_outcome(
            ToolOutcome(execution=Checked(success=False)),
            name=plugin.definition.name,
            output=f"{plugin._tool_label} execution failed.",
        )

    return ToolResult.from_outcome(
        ToolOutcome(
            execution=Checked(
                success=success and issues_count == 0,
                inspected_files=True,
            ),
            issues_count=issues_count,
        ),
        name=plugin.definition.name,
        # Unsuccessful invocations without findings returned above.
        output=None,
        issues=all_issues,
    )
