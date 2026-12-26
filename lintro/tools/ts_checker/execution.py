"""Check orchestration helpers for TypeScript-checker plugins."""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - used safely with shell disabled
import tempfile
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
    project_precedence,
    remove_temp_tsconfig,
    resolve_extends_chain,
    tsconfig_key,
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

    if route.kind is _RouteKind.NATIVE and route.tsconfigs:
        return _check_multi_project(
            plugin,
            ctx,
            cwd_path,
            list(route.tsconfigs),
            merged_options,
            native=True,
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
    lone_scoped = _lone_scoped_project(plugin, ctx, cwd_path, route)
    if lone_scoped is not None:
        # The scoped config's own selection decides what it checks, so
        # inputs outside its directory would never reach tsc. Check them as
        # an ungoverned partition, exactly as the multi-project route does.
        return _check_multi_project(
            plugin,
            ctx,
            cwd_path,
            [lone_scoped],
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
        tsconfigs: Discovered configs, deepest-first, for ``MULTI``, and for
            ``NATIVE`` when no tsconfig governs the working directory.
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

    # Compute the discovery root (per-tool: cwd by default, common
    # ancestor of input paths for tsc's multi-package support).
    discovery_root = plugin._compute_discovery_root(cwd_path, paths)

    # Bypass partitioning when user explicitly controls the config
    if options.get("use_project_files", False) or explicit_project:
        if explicit_project or plugin._find_tsconfig(cwd_path) is not None:
            return _Route(kind=_RouteKind.NATIVE, explicit_project=explicit_project)
        # No tsconfig governs the working directory, so the tsconfigs the
        # inputs live under select the files, each run as native tsc would.
        # A tsconfig above an input's directory governs it too, so the walk
        # down from the discovery root is joined by each input's nearest
        # ancestor config.
        discovered = discover_tsconfigs(discovery_root, plugin.exclude_patterns)
        return _Route(
            kind=_RouteKind.NATIVE,
            tsconfigs=_with_ancestor_tsconfigs(plugin, cwd_path, paths, discovered),
        )

    # Discover tsconfigs for multi-project support. When the discovered
    # configs span several directories the inputs cover multiple packages,
    # and multi-project partitioning must keep precedence: each file is
    # checked against its nearest package config, so a root-level
    # preferred config must not short-circuit and route child-package
    # files through the root app config.
    tsconfigs = discover_tsconfigs(discovery_root, plugin.exclude_patterns)
    distinct_dirs = {info.project_dir.resolve() for info in tsconfigs}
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
        discovered_tsconfig=tsconfigs[0].config_path if tsconfigs else None,
    )


def _with_ancestor_tsconfigs(
    plugin: TypeScriptCheckerPlugin,
    cwd_path: Path,
    paths: list[str],
    discovered: list[TsconfigInfo],
) -> tuple[TsconfigInfo, ...]:
    """Add each input's nearest ancestor tsconfig to the discovered ones.

    Discovery walks down from the inputs' common directory, so it misses a
    tsconfig in a directory above an input, such as ``plain/tsconfig.json``
    for ``plain/sub/ok.js``. The search stops at the working directory.

    Args:
        plugin: TypeScript-checker plugin instance.
        cwd_path: Prepared execution working directory.
        paths: Original input paths.
        discovered: Configs found by walking down, deepest-first.

    Returns:
        The discovered configs plus the ancestor configs, deepest-first.
    """
    root = cwd_path.resolve()
    # Key by tsconfig identity so a symlinked tsconfig stays separate from
    # the file it points at in another directory.
    by_path = {tsconfig_key(info.config_path): info for info in discovered}
    for raw_path in paths:
        resolved = Path(raw_path).resolve()
        directory = resolved if resolved.is_dir() else resolved.parent
        while directory.is_relative_to(root):
            candidate = next(
                (
                    directory / name
                    for name in plugin._tsconfig_candidates
                    if (directory / name).is_file()
                ),
                None,
            )
            if candidate is not None:
                by_path.setdefault(
                    tsconfig_key(candidate),
                    resolve_extends_chain(candidate),
                )
                break
            if directory == root:
                break
            directory = directory.parent
    return tuple(sorted(by_path.values(), key=project_precedence))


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
    if route.kind is _RouteKind.MULTI or (
        route.kind is _RouteKind.NATIVE and route.tsconfigs
    ):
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
    governed, ungoverned = _split_by_project_dir(ctx.files, base_tsconfig)
    return [(info, governed), (None, ungoverned)]


def _split_by_project_dir(
    files: list[str],
    tsconfig_path: Path,
) -> tuple[list[str], list[str]]:
    """Split files into those under a tsconfig's directory and the rest.

    Args:
        files: File paths to split.
        tsconfig_path: tsconfig whose directory governs files.

    Returns:
        ``(files under its directory, files outside it)``, in input order.
    """
    project_dir = tsconfig_path.parent.resolve()
    governed: list[str] = []
    ungoverned: list[str] = []
    for file_path in files:
        if Path(os.path.abspath(file_path)).resolve().is_relative_to(project_dir):
            governed.append(file_path)
        else:
            ungoverned.append(file_path)
    return governed, ungoverned


def _lone_scoped_project(
    plugin: TypeScriptCheckerPlugin,
    ctx: PreparedExecution,
    cwd_path: Path,
    route: _Route,
) -> TsconfigInfo | None:
    """Return a lone scoped tsconfig that leaves some inputs outside it.

    Args:
        plugin: TypeScript-checker plugin instance.
        ctx: Prepared execution context with the gated files.
        cwd_path: Working directory.
        route: The route this run follows.

    Returns:
        The effective tsconfig when the run's only tsconfig has explicit
        scoping and some input lies outside its directory, else ``None``.
    """
    if route.kind is not _RouteKind.SINGLE:
        return None
    base_tsconfig = _resolve_base_tsconfig(
        plugin,
        cwd_path,
        discovered_tsconfig=route.discovered_tsconfig,
        explicit_project=route.explicit_project,
    )
    if base_tsconfig is None:
        return None
    info = resolve_extends_chain(base_tsconfig)
    if not has_explicit_scoping(info):
        return None
    _, ungoverned = _split_by_project_dir(ctx.files, base_tsconfig)
    return info if ungoverned else None


def _gate_files(
    plugin: TypeScriptCheckerPlugin,
    ctx: PreparedExecution,
    cwd_path: Path,
    route: _Route,
) -> PreparedExecution | ToolResult:
    """Keep only the files each governing tsconfig would type-check.

    Each tsconfig partition is gated on its own compiler options, so one
    package's settings never widen what a sibling package checks. On the
    native route a tsconfig selects its own files, so only the files no
    tsconfig governs are gated.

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
        if route.kind is _RouteKind.NATIVE and tsconfig_info is not None:
            keep.update(os.path.abspath(f) for f in project_files)
            continue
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
            ToolOutcome(
                execution=Skipped("directory not writable", could_not_start=True),
            ),
            name=plugin.definition.name,
            output=f"Skipping {plugin._tool_label}: {e}",
        )

    if not needs_install:
        return False

    if not options.get("auto_install", False):
        return ToolResult.from_outcome(
            ToolOutcome(
                execution=Skipped("node_modules not found", could_not_start=True),
            ),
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
            ToolOutcome(execution=Skipped("auto-install failed", could_not_start=True)),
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
    config = _ProjectConfig(None)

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
            try:
                config = _native_project(
                    plugin,
                    cwd_path,
                    base_tsconfig=base_tsconfig,
                    explicit_project=explicit_project,
                )
            except _ScopedProjectError as e:
                return e.result(plugin)
            logger.debug(
                "[{}] Using native tsconfig file selection: {}",
                plugin._tool_label,
                config.project_path,
            )
        elif base_tsconfig:
            # Issue #851: respect tsconfig include/exclude/files scoping.
            # When the tsconfig has explicit scoping, run the checker -p
            # directly instead of creating a temp tsconfig that overrides
            # include.
            tsconfig_info = resolve_extends_chain(base_tsconfig)
            if has_explicit_scoping(tsconfig_info):
                try:
                    narrowed = _narrow_scoped_project(
                        plugin,
                        tsconfig_info,
                        dropped=dropped,
                        timeout=ctx.timeout,
                    )
                    if narrowed is None:
                        config = _as_is_project(plugin, tsconfig_info)
                except _ScopedProjectError as e:
                    return e.result(plugin)
                if narrowed is None:
                    logger.info(
                        "[{}] Respecting native tsconfig scoping: {}",
                        plugin._tool_label,
                        base_tsconfig,
                    )
                elif not narrowed.files:
                    return ToolResult.from_outcome(
                        ToolOutcome(execution=NoFiles()),
                        name=plugin.definition.name,
                        output=plugin._no_checkable_files_message,
                    )
                else:
                    temp_tsconfig = plugin._create_temp_tsconfig(
                        base_tsconfig=base_tsconfig,
                        files=narrowed.files,
                        cwd=cwd_path,
                        exact_files=True,
                    )
                    config = _ProjectConfig(
                        str(temp_tsconfig),
                        temp_tsconfig=temp_tsconfig,
                    )
            else:
                temp_tsconfig = plugin._create_temp_tsconfig(
                    base_tsconfig=base_tsconfig,
                    files=ctx.rel_files,
                    cwd=cwd_path,
                )
                config = _ProjectConfig(str(temp_tsconfig), temp_tsconfig=temp_tsconfig)
                logger.debug(
                    "[{}] Using temp tsconfig for file targeting: {}",
                    plugin._tool_label,
                    temp_tsconfig,
                )
        else:
            logger.debug(
                "[{}] No tsconfig.json found, passing files directly",
                plugin._tool_label,
            )

        return _run_and_parse(
            plugin,
            ctx=ctx,
            project_path=config.project_path,
            options=options,
            build_info_file=config.build_info_file,
        )
    finally:
        config.cleanup(plugin)


def _check_multi_project(
    plugin: TypeScriptCheckerPlugin,
    ctx: PreparedExecution,
    cwd_path: Path,
    tsconfigs: list[Any],
    options: dict[str, object],
    *,
    dropped: frozenset[str] = frozenset(),
    native: bool = False,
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
        native: Run each tsconfig with its own file selection, as
            ``use_project_files`` asks.

    Returns:
        Aggregated ToolResult across all sub-projects.
    """
    partitions = partition_files(ctx.files, tsconfigs, log_label=plugin._tool_label)

    all_issues: list[Any] = []
    output_sections: list[str] = []
    configs: list[_ProjectConfig] = []
    any_succeeded = False
    had_subproject_error = False
    any_subproject_timed_out = False
    coverage: bool | None = False

    # Issues are rebased from the resolved directory tsc runs in, so the
    # base is resolved too; an invocation through a symlinked workspace
    # otherwise reports paths that climb out of it to the link's target.
    report_dir = cwd_path.resolve()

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

            try:
                rel_project = project_dir.relative_to(cwd_path)
            except ValueError:
                rel_project = project_dir

            # Determine project_path for this sub-project
            try:
                selection = _sub_project_config(
                    plugin,
                    tsconfig_info,
                    project_files,
                    project_dir,
                    dropped=dropped,
                    timeout=ctx.timeout,
                    native=native,
                )
            except _ScopedProjectError as e:
                # The scope cannot be enforced, so this sub-project fails
                # rather than running a selection that may include opt-outs.
                had_subproject_error = True
                any_subproject_timed_out = any_subproject_timed_out or e.timed_out
                output_sections.append(f"── {rel_project} ──\n  {e.message}")
                continue
            if selection is None:
                # Every file the scoped config selects was dropped, so this
                # sub-project has nothing to check; that is not a failure.
                any_succeeded = True
                continue
            configs.append(selection)
            project_path = selection.project_path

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
                build_info_file=selection.build_info_file,
            )

            # The process runs in the resolved directory whatever path names
            # it: tsc 6 prints paths relative to that, and tsc 7 to PWD, so
            # PWD is set to it too and both are rebased from it below.
            run_dir = project_dir.resolve()
            try:
                proc_success, output = plugin._run_subprocess(
                    cmd=cmd,
                    timeout=ctx.timeout,
                    cwd=str(project_dir),
                    env={"PWD": str(run_dir)},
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
            all_issues.extend(
                _rebase_issue(issue, run_dir, report_dir) for issue in issues
            )
            # Clean execution on selected source also establishes coverage.
            # Preserve affirmative evidence from earlier projects on failure.
            coverage = bool(proc_success or issues) or coverage or None

            count = len(issues)
            section = f"── {rel_project} ({count} issue{'s' if count != 1 else ''}) ──"
            output_sections.append(section)

        all_issues = _unique_issues(all_issues)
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
        for config in configs:
            config.cleanup(plugin)


def _rebase_issue(issue: Any, project_dir: Path, cwd_path: Path) -> Any:
    """Return *issue* with its file relative to the invocation directory.

    The checker runs in each sub-project's directory and prints paths
    relative to it, so ``bad.js`` from ``pkg/`` and ``pkg/bad.js`` from the
    root name the same file. Rebasing makes them comparable and matches the
    paths a single-project run reports. Symlinks inside the project are
    kept, as tsc keeps them. *project_dir* and *cwd_path* must both be
    resolved, or both unresolved, for the relative path to stay inside the
    invocation directory.

    Args:
        issue: Parsed issue whose ``file`` is relative to *project_dir*.
        project_dir: Directory the checker ran in.
        cwd_path: Invocation directory the result is reported from.

    Returns:
        The issue with a rebased ``file``; unchanged when it has no file.
    """
    file = getattr(issue, "file", "")
    if not file:
        return issue
    absolute = os.path.abspath(os.path.join(project_dir, file))
    try:
        rebased = os.path.relpath(absolute, cwd_path)
    except ValueError:
        # Another drive on Windows has no relative path.
        rebased = absolute
    return replace(issue, file=rebased)


def _unique_issues(issues: list[Any]) -> list[Any]:
    """Drop repeats of a finding that more than one sub-project reported.

    Overlapping projects can each select the same file, and tsc then reports
    the same diagnostic once per project. Count it once, keeping the first.

    Args:
        issues: Issues with files rebased by :func:`_rebase_issue`.

    Returns:
        The issues in order, each distinct finding once.
    """
    seen: set[tuple[Any, ...]] = set()
    unique: list[Any] = []
    for issue in issues:
        key = (
            getattr(issue, "file", ""),
            getattr(issue, "line", None),
            getattr(issue, "column", None),
            getattr(issue, "code", None),
            getattr(issue, "message", None),
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(issue)
    return unique


def _sub_project_config(
    plugin: TypeScriptCheckerPlugin,
    tsconfig_info: TsconfigInfo | None,
    project_files: list[str],
    project_dir: Path,
    *,
    dropped: frozenset[str],
    timeout: int | float | None,
    native: bool = False,
) -> _ProjectConfig | None:
    """Choose the ``--project`` config for one sub-project.

    Args:
        plugin: TypeScript-checker plugin instance.
        tsconfig_info: Governing tsconfig, or ``None`` for ungoverned files.
        project_files: Absolute paths of the files assigned to it.
        project_dir: Directory the checker runs in.
        dropped: Resolved paths of discovered files that gating removed.
        timeout: Timeout for a ``--showConfig`` call.
        native: Run the tsconfig with its own file selection, as
            ``use_project_files`` asks.

    Returns:
        The project config; its project path is ``None`` when files are
        passed directly. ``None`` when the scoped tsconfig selects nothing
        but dropped files and must not run.
        :class:`_ScopedProjectError` from :func:`_narrow_scoped_project` or
        :func:`_as_is_project` propagates to the caller.
    """
    if tsconfig_info is None:
        return _ProjectConfig(None)
    if native:
        return _as_is_project(plugin, tsconfig_info)
    scoped = has_explicit_scoping(tsconfig_info)
    if scoped:
        narrowed = _narrow_scoped_project(
            plugin,
            tsconfig_info,
            dropped=dropped,
            timeout=timeout,
        )
        if narrowed is None:
            return _as_is_project(plugin, tsconfig_info)
        if not narrowed.files:
            return None
        files = narrowed.files
    else:
        files = [os.path.relpath(f, project_dir) for f in project_files]
    temp_tsconfig = plugin._create_temp_tsconfig(
        tsconfig_info.config_path,
        files,
        project_dir,
        exact_files=scoped,
    )
    return _ProjectConfig(str(temp_tsconfig), temp_tsconfig=temp_tsconfig)


@dataclass(frozen=True)
class _ProjectConfig:
    """How the checker runs one project.

    Attributes:
        project_path: ``--project`` path, or ``None`` to pass files directly.
        temp_tsconfig: Temporary tsconfig to delete after the run.
        build_info_file: Private build-info path passed on the command line,
            to delete with its directory after the run.
    """

    project_path: str | None
    temp_tsconfig: Path | None = None
    build_info_file: Path | None = None

    def cleanup(self, plugin: TypeScriptCheckerPlugin) -> None:
        """Delete the temporary files this run created.

        Args:
            plugin: TypeScript-checker plugin instance.
        """
        if self.temp_tsconfig is not None:
            remove_temp_tsconfig(self.temp_tsconfig, tool_label=plugin._tool_label)
        if self.build_info_file is not None:
            _remove_private_build_info(plugin, self.build_info_file)


def _native_project(
    plugin: TypeScriptCheckerPlugin,
    cwd_path: Path,
    *,
    base_tsconfig: Path | None,
    explicit_project: str | None,
) -> _ProjectConfig:
    """Return the config that runs a tsconfig with its own file selection.

    Args:
        plugin: TypeScript-checker plugin instance.
        cwd_path: Working directory.
        base_tsconfig: The tsconfig the run is based on, if any.
        explicit_project: Explicit ``--project`` path, if any.

    Returns:
        The project config to run. Its project path is ``explicit_project``
        as given when there is one, so tsc resolves it as the user wrote it.
        :class:`_ScopedProjectError` from :func:`_as_is_project` propagates
        when no private build-info file can be made.
    """
    if base_tsconfig is None:
        return _ProjectConfig(explicit_project)
    if explicit_project and not _names_tsconfig(
        cwd_path,
        explicit_project,
        base_tsconfig,
    ):
        # The base tsconfig is not the one tsc will run, so its build-info
        # options say nothing about this run.
        return _ProjectConfig(explicit_project)
    config = _as_is_project(plugin, resolve_extends_chain(base_tsconfig))
    if explicit_project:
        return replace(config, project_path=explicit_project)
    return config


def _names_tsconfig(cwd_path: Path, project: str, tsconfig_path: Path) -> bool:
    """Return whether a ``--project`` value names a given tsconfig.

    Args:
        cwd_path: Working directory a relative ``project`` resolves from.
        project: ``--project`` value as given.
        tsconfig_path: tsconfig to compare with.

    Returns:
        ``True`` when ``project`` is that file or the directory holding it
        as ``tsconfig.json``.
    """
    project_path = Path(project)
    if not project_path.is_absolute():
        project_path = cwd_path / project_path
    if project_path.is_dir():
        project_path = project_path / "tsconfig.json"
    return project_path.resolve() == tsconfig_path.resolve()


def _as_is_project(
    plugin: TypeScriptCheckerPlugin,
    tsconfig_info: TsconfigInfo,
) -> _ProjectConfig:
    """Return the config that runs a tsconfig with its own selection.

    The tsconfig itself runs, so its scope, ``${configDir}`` and
    ``typeRoots`` mean exactly what they mean to tsc. The command line
    always points build info at a private file outside the project, so the
    user's cache is never written and nothing is added to the project
    directory, even when it is read-only. lintro does not guess whether
    the chain turns build info on: tsc writes nothing there when it does
    not, and ``--tsBuildInfoFile`` alone changes no other option.

    Args:
        plugin: TypeScript-checker plugin instance.
        tsconfig_info: Effective tsconfig.

    Returns:
        The project config to run.
        :class:`_ScopedProjectError` from :func:`_private_build_info`
        propagates when no private build-info file can be made.
    """
    # A symlinked tsconfig runs as the link: tsc resolves its relative
    # paths from the directory of the path it is given.
    return _ProjectConfig(
        str(tsconfig_info.config_path),
        build_info_file=_private_build_info(plugin, tsconfig_info.config_path),
    )


def _private_build_info(plugin: TypeScriptCheckerPlugin, tsconfig_path: Path) -> Path:
    """Return a build-info path in a new private temporary directory.

    Args:
        plugin: TypeScript-checker plugin instance.
        tsconfig_path: tsconfig the build info belongs to, for the message.

    Returns:
        A path tsc may write, inside a directory only this run uses.

    Raises:
        _ScopedProjectError: When no temporary directory can be made, since
            running without one would write the user's build-info cache.
    """
    try:
        build_dir = tempfile.mkdtemp(prefix=plugin._temp_config_prefix.lstrip("."))
    except OSError as e:
        message = (
            f"{plugin._tool_label} could not create a private build-info file "
            f"for {tsconfig_path} ({e}). That project was not checked: running "
            "it would write the build-info cache its tsconfig names."
        )
        logger.warning("[{}] {}", plugin._tool_label, message)
        raise _ScopedProjectError(message) from e
    return Path(build_dir) / "lintro.tsbuildinfo"


def _remove_private_build_info(
    plugin: TypeScriptCheckerPlugin,
    build_info_file: Path,
) -> None:
    """Delete a private build-info file and the directory made for it.

    Args:
        plugin: TypeScript-checker plugin instance.
        build_info_file: Path from :func:`_private_build_info`.
    """
    try:
        build_info_file.unlink(missing_ok=True)
        build_info_file.parent.rmdir()
    except OSError as e:
        logger.warning(
            "[{}] Failed to clean up temp build info {}: {}",
            plugin._tool_label,
            build_info_file,
            e,
        )


@dataclass(frozen=True)
class _Selection:
    """Root files a scoped tsconfig selects, as listed by ``--showConfig``.

    Attributes:
        files: Absolute paths of the root files.
    """

    files: list[str]


class _ScopedProjectError(Exception):
    """A scoped tsconfig cannot run without checking or writing too much.

    Raised when tsc cannot list the files a scoped tsconfig selects although
    narrowing is needed to keep out files whose own tsconfig disables
    checking, or when no private build-info file can be made for it. Running
    the tsconfig anyway would check those files or write the user's
    build-info cache, so the project fails instead.

    Attributes:
        message: Explanation shown as the tool output.
        timed_out: Whether the ``--showConfig`` call timed out.
    """

    message: str
    timed_out: bool

    def __init__(self, message: str, *, timed_out: bool = False) -> None:
        """Store the explanation and whether the listing timed out.

        Args:
            message: Explanation shown as the tool output.
            timed_out: Whether the ``--showConfig`` call timed out.
        """
        super().__init__(message)
        self.message = message
        self.timed_out = timed_out

    def result(self, plugin: TypeScriptCheckerPlugin) -> ToolResult:
        """Build the failed (or timed-out) result for a single-project run.

        Args:
            plugin: TypeScript-checker plugin instance.

        Returns:
            A result that reports the run as incomplete.
        """
        execution: TimedOut | Checked = (
            TimedOut(self.message)
            if self.timed_out
            else Checked(success=False, inspected_files=False)
        )
        return ToolResult.from_outcome(
            ToolOutcome(execution=execution),
            name=plugin.definition.name,
            output=self.message,
        )


def _narrow_scoped_project(
    plugin: TypeScriptCheckerPlugin,
    tsconfig_info: TsconfigInfo,
    *,
    dropped: frozenset[str],
    timeout: int | float | None,
) -> _Selection | None:
    """Remove files gating rejects from what a scoped tsconfig selects.

    A tsconfig with explicit ``include``/``files``/``exclude`` runs as-is,
    so its own selection can reach a file that gating removes, such as
    JavaScript under a nested tsconfig that disables ``checkJs``, even when
    that file was not an input. tsc's ``--showConfig`` lists the files the
    tsconfig selects. A listed file is taken out when gating dropped it, or
    when the deepest nested tsconfig governing it would not check it.

    Args:
        plugin: TypeScript-checker plugin instance.
        tsconfig_info: Effective tsconfig.
        dropped: Resolved paths of discovered files that gating removed.
        timeout: Timeout for the ``--showConfig`` call.

    Returns:
        The files the tsconfig should check (none when it selects nothing
        else), or ``None`` when its native
        selection can run as-is.
        :class:`_ScopedProjectError` from :func:`_native_project_files`
        propagates when narrowing may be needed but tsc could not list the
        selected files.
    """
    options = tsconfig_info.compiler_options
    loads_javascript = (
        options.get("allowJs") is True
        or options.get("checkJs") is True
        or tsconfig_info.unresolved_extends
    )
    # Gating only drops JavaScript, which tsc never selects without allowJs.
    if not loads_javascript:
        return None
    children = _nested_tsconfigs(tsconfig_info)
    child_opts_out = any(
        not plugin._checkable_files([str(child.project_dir / "_.js")], child)
        for child, _ in children
    )
    if not dropped and not child_opts_out:
        return None
    native = _native_project_files(
        plugin,
        tsconfig_info.config_path,
        timeout=timeout,
    )
    narrowed = [
        f
        for f in native.files
        if os.path.realpath(f) not in dropped
        and _nested_gate_keeps(plugin, f, children)
    ]
    if len(narrowed) == len(native.files):
        return None
    logger.debug(
        "[{}] Narrowed {} to {} of {} natively selected file(s)",
        plugin._tool_label,
        tsconfig_info.path,
        len(narrowed),
        len(native.files),
    )
    return replace(native, files=narrowed)


def _nested_tsconfigs(
    tsconfig_info: TsconfigInfo,
) -> list[tuple[TsconfigInfo, Path]]:
    """List the tsconfigs below a tsconfig's directory, deepest first.

    Args:
        tsconfig_info: The enclosing tsconfig.

    Returns:
        ``(nested tsconfig, its resolved directory)`` pairs for every
        tsconfig in a subdirectory, in "deepest wins" order.
    """
    project_dir = tsconfig_info.project_dir.resolve()
    nested: list[tuple[TsconfigInfo, Path]] = []
    for info in discover_tsconfigs(project_dir):
        child_dir = info.project_dir.resolve()
        if child_dir != project_dir and child_dir.is_relative_to(project_dir):
            nested.append((info, child_dir))
    return nested


def _nested_gate_keeps(
    plugin: TypeScriptCheckerPlugin,
    file_path: str,
    nested: list[tuple[TsconfigInfo, Path]],
) -> bool:
    """Return whether the nested tsconfig governing a file would check it.

    Args:
        plugin: TypeScript-checker plugin instance.
        file_path: Absolute path a parent tsconfig selects.
        nested: Nested tsconfigs with their resolved directories,
            deepest first.

    Returns:
        ``False`` when the deepest nested tsconfig containing the file
        gates it out; ``True`` when it keeps the file or none contains it.
    """
    resolved = Path(file_path).resolve()
    for info, child_dir in nested:
        if resolved.is_relative_to(child_dir):
            return bool(plugin._checkable_files([file_path], info))
    return True


def _native_project_files(
    plugin: TypeScriptCheckerPlugin,
    tsconfig_path: Path,
    *,
    timeout: int | float | None,
) -> _Selection:
    """List the root files a tsconfig selects, using tsc's ``--showConfig``.

    tsc leaves ``files`` out of the listing when it is empty. That is only
    taken as "no root files" for a solution tsconfig: one with project
    ``references`` and no ``include``, which tsc accepts with ``files: []``.

    Args:
        plugin: TypeScript-checker plugin instance.
        tsconfig_path: tsconfig to inspect.
        timeout: Timeout for the call.

    Returns:
        The selected files as absolute paths.

    Raises:
        _ScopedProjectError: When tsc fails, times out, or prints no file list.
    """
    project_dir = tsconfig_path.parent
    cmd = [
        *plugin._command_prefix(cwd=project_dir),
        "--project",
        option_path_value(str(tsconfig_path)),
        "--showConfig",
    ]
    timed_out = False
    try:
        result = plugin._run_subprocess_result(
            cmd=cmd,
            timeout=timeout,
            cwd=str(project_dir),
        )
        if result.returncode != 0:
            detail = f"exited with code {result.returncode}"
            if result.output.strip():
                detail += f": {strip_ansi_codes(result.output).strip()}"
            config = None
        else:
            config = json.loads(result.stdout)
            detail = "printed no file list"
    except subprocess.TimeoutExpired:
        timed_out = True
        detail = f"timed out after {timeout}s"
        config = None
    except (OSError, ValueError) as e:
        detail = f"failed: {e}"
        config = None
    if isinstance(config, dict):
        files = config.get("files")
        if isinstance(files, list) and all(isinstance(f, str) for f in files):
            return _Selection(
                files=[os.path.normpath(os.path.join(project_dir, f)) for f in files],
            )
        if _is_rootless_solution(config):
            return _Selection(files=[])
    message = (
        f"{plugin._tool_label} --showConfig could not list the files "
        f"{tsconfig_path} selects ({detail}). That project was not checked: "
        "without the list, files whose own tsconfig turns off checking "
        "cannot be left out."
    )
    logger.warning("[{}] {}", plugin._tool_label, message)
    raise _ScopedProjectError(message, timed_out=timed_out)


def _is_rootless_solution(config: dict[str, Any]) -> bool:
    """Return whether a ``--showConfig`` listing is a solution without roots.

    Args:
        config: Parsed ``--showConfig`` output.

    Returns:
        ``True`` when it has no ``files`` or ``include`` key and a non-empty
        list of project ``references``, each with a ``path``, so tsc
        accepted an explicit empty ``files`` list.
    """
    references = config.get("references")
    return (
        "files" not in config
        and "include" not in config
        and isinstance(references, list)
        and bool(references)
        and all(
            isinstance(ref, dict) and isinstance(ref.get("path"), str) and ref["path"]
            for ref in references
        )
    )


def _run_and_parse(
    plugin: TypeScriptCheckerPlugin,
    ctx: PreparedExecution,
    project_path: str | None,
    options: dict[str, object],
    *,
    build_info_file: Path | None = None,
) -> ToolResult:
    """Build the checker command, run it, and parse the output.

    Args:
        plugin: TypeScript-checker plugin instance.
        ctx: Prepared execution context.
        project_path: ``--project`` path or ``None``.
        options: Merged runtime options.
        build_info_file: Private build-info path for the command line.

    Returns:
        ToolResult with parsed issues.
    """
    cmd = plugin._build_command(
        files=ctx.rel_files if not project_path else [],
        project_path=project_path,
        options=options,
        cwd=Path(ctx.cwd),
        build_info_file=build_info_file,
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
