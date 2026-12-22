"""TypeScript tsconfig.json parsing, resolution, and project partitioning.

Provides utilities for:
- Parsing tsconfig.json files (with JSONC support via :mod:`lintro.utils.jsonc`)
- Resolving ``extends`` chains to compute effective include/exclude/files
- Discovering all tsconfig.json files in a project tree (via ``references``
  and directory walking)
- Partitioning discovered files across sub-projects ("deepest tsconfig wins")
- Creating temporary tsconfig.json files (shared by tsc and vue-tsc plugins)

These utilities are consumed by :mod:`lintro.tools.tsc.definition` and
:mod:`lintro.tools.vue_tsc.definition`.
"""

from __future__ import annotations

import fnmatch
import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from loguru import logger

from lintro.utils.jsonc import (
    extract_tsconfig_fields,
    extract_type_roots,
    load_jsonc,
)
from lintro.utils.tsconfig_info import TsconfigInfo

__all__ = [
    "TsconfigInfo",
    "create_temp_tsconfig",
    "remove_temp_tsconfig",
    "discover_tsconfigs",
    "has_explicit_scoping",
    "may_hide_build_info",
    "parse_tsconfig",
    "partition_files",
    "resolve_extends_chain",
]

# Config file names that are NOT used for type-checking by default.
# These are only included when explicitly referenced via ``references``.
_NON_CHECKING_CONFIGS: frozenset[str] = frozenset(
    {
        "tsconfig.build.json",
        "tsconfig.node.json",
        "tsconfig.emit.json",
    },
)


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def parse_tsconfig(path: Path) -> TsconfigInfo:
    """Parse a single tsconfig.json file.

    Args:
        path: Path to the tsconfig.json file.

    Returns:
        Populated :class:`TsconfigInfo` (without ``extends`` resolution).
    """
    abs_path = path.resolve()
    project_dir = abs_path.parent

    try:
        content = load_jsonc(abs_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.debug("[tsconfig] Failed to parse {}: {}", abs_path, exc)
        return TsconfigInfo(path=abs_path, project_dir=project_dir)

    if not isinstance(content, dict):
        return TsconfigInfo(path=abs_path, project_dir=project_dir)

    fields = extract_tsconfig_fields(content, project_dir)

    return TsconfigInfo(
        path=abs_path,
        project_dir=project_dir,
        include_patterns=fields["include"],
        exclude_patterns=fields["exclude"],
        files_list=fields["files"],
        references=[Path(r) for r in fields["references"]],
        is_composite=fields["composite"],
        compiler_options=_compiler_options_from_raw(content),
        raw_config=content,
    )


def _compiler_options_from_raw(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Copy ``compilerOptions`` from a parsed tsconfig dict.

    Args:
        raw: Parsed tsconfig content, or ``None``.

    Returns:
        A shallow copy of ``compilerOptions``, or ``{}`` when absent.
    """
    if not raw:
        return {}
    opts = raw.get("compilerOptions")
    if isinstance(opts, dict):
        return dict(opts)
    return {}


# ---------------------------------------------------------------------------
# Extends resolution
# ---------------------------------------------------------------------------


def resolve_extends_chain(
    path: Path,
    *,
    _seen: set[str] | None = None,
) -> TsconfigInfo:
    """Recursively resolve the ``extends`` chain for a tsconfig.

    Walks up the ``extends`` hierarchy to compute the effective
    ``include``, ``exclude``, ``files``, and ``compilerOptions`` fields.
    The child's values override the parent's (matching TypeScript
    semantics). ``compilerOptions`` is merged per-key; later entries in a
    TS 5.0+ array ``extends`` list override earlier ones.

    Circular references are detected and short-circuited. Unresolvable
    ``extends`` targets set :attr:`TsconfigInfo.unresolved_extends`, and
    :attr:`TsconfigInfo.settled_options` then names the options a later
    config sets, which no unresolved target can override.

    Args:
        path: Path to the tsconfig.json file.
        _seen: Internal set for cycle detection.

    Returns:
        A :class:`TsconfigInfo` with effective fields merged from the chain.
    """
    if _seen is None:
        _seen = set()

    abs_path = str(path.resolve())
    if abs_path in _seen:
        logger.warning("[tsconfig] Circular extends detected: {}", abs_path)
        return TsconfigInfo(path=Path(abs_path), project_dir=Path(abs_path).parent)

    _seen.add(abs_path)

    info = parse_tsconfig(path)
    extends_val = info.raw_config.get("extends") if info.raw_config else None

    if extends_val is None:
        return info

    extends_list = _extends_targets(extends_val)

    # Resolve parents and merge (later parents override earlier ones,
    # child overrides everything).  None means "not set"; [] means
    # "explicitly empty" — a child can clear a parent by setting [].
    merged_include: list[str] | None = None
    merged_exclude: list[str] | None = None
    merged_files: list[str] | None = None
    merged_compiler: dict[str, Any] = {}
    unresolved_extends = False
    package_extends = False
    # Options set after the last unresolved target; tsc applies a target
    # before every later ``extends`` entry and before the child itself.
    settled: set[str] = set()

    for ext in extends_list:
        parent_path = _resolve_extends_path(
            extends=ext,
            base_dir=info.project_dir,
        )
        if not ext.startswith((".", "/")):
            package_extends = True
        if parent_path is None:
            unresolved_extends = True
            settled = set()
            continue
        # Pass a copy so sibling extends branches don't share visited state
        parent_info = resolve_extends_chain(parent_path, _seen=set(_seen))
        if parent_info.unresolved_extends:
            unresolved_extends = True
            settled = set(parent_info.settled_options)
        else:
            settled.update(parent_info.compiler_options)
        package_extends = package_extends or parent_info.package_extends
        # Parent values become the base (None means parent didn't set it)
        if parent_info.include_patterns is not None:
            merged_include = parent_info.include_patterns
        if parent_info.exclude_patterns is not None:
            merged_exclude = parent_info.exclude_patterns
        if parent_info.files_list is not None:
            merged_files = parent_info.files_list
        merged_compiler.update(parent_info.compiler_options)

    # Child overrides parent if it explicitly set the field ([] clears parent)
    if info.include_patterns is not None:
        merged_include = info.include_patterns
    if info.exclude_patterns is not None:
        merged_exclude = info.exclude_patterns
    if info.files_list is not None:
        merged_files = info.files_list
    merged_compiler.update(info.compiler_options)
    settled.update(info.compiler_options)

    return TsconfigInfo(
        path=info.path,
        project_dir=info.project_dir,
        include_patterns=merged_include,
        exclude_patterns=merged_exclude,
        files_list=merged_files,
        references=info.references,
        is_composite=info.is_composite,
        compiler_options=merged_compiler,
        unresolved_extends=unresolved_extends,
        settled_options=frozenset(settled) if unresolved_extends else frozenset(),
        package_extends=package_extends,
        raw_config=info.raw_config,
    )


def _extends_targets(extends_val: object) -> list[str]:
    """Return the ``extends`` targets of a tsconfig in application order.

    Args:
        extends_val: The raw ``extends`` value: a string, or a TS 5.0+ list.

    Returns:
        The string targets; anything else is ignored.
    """
    if isinstance(extends_val, str):
        return [extends_val]
    if isinstance(extends_val, list):
        return [v for v in extends_val if isinstance(v, str)]
    return []


def _resolve_extends_path(extends: str, base_dir: Path) -> Path | None:
    """Resolve an ``extends`` value to an absolute path.

    Args:
        extends: The extends value (relative path or package name).
        base_dir: Directory of the config file containing the extends.

    Returns:
        Resolved path or ``None`` if unresolvable.
    """
    # Relative paths
    if extends.startswith((".", "/")):
        candidate = (base_dir / extends).resolve()
        if candidate.is_file():
            return candidate
        with_json = _with_json_extension(candidate)
        if with_json is not None and with_json.is_file():
            return with_json
        return None

    # Node module resolution — walk ancestors to find hoisted packages
    # (e.g. "@tsconfig/node18/tsconfig.json" may live in a monorepo root).
    # When the resolved path is a package directory, follow TypeScript's
    # behaviour: read package.json's ``tsconfig`` field if present, else
    # fall back to ``<package>/tsconfig.json``.  Always return a file
    # path — never a directory — so callers can read it directly.
    package_name = _package_name(extends)
    ancestor = base_dir
    while True:
        package_dir = ancestor / "node_modules" / package_name
        package_json = _read_package_json(package_dir)
        if package_json is not None and "exports" in package_json:
            # tsc follows the package's ``exports`` map, which can point the
            # specifier at a different file than the one at the same path.
            return _resolve_export(
                package_dir,
                subpath="." + extends[len(package_name) :],
                exports=package_json["exports"],
            )
        node_modules = ancestor / "node_modules" / extends
        if node_modules.is_file():
            return node_modules.resolve()
        if node_modules.is_dir():
            resolved = _resolve_package_tsconfig(node_modules)
            if resolved is not None:
                return resolved
        with_json = _with_json_extension(node_modules)
        if with_json is not None and with_json.is_file():
            return with_json.resolve()
        parent = ancestor.parent
        if parent == ancestor:
            break
        ancestor = parent

    return None


def _package_name(specifier: str) -> str:
    """Return the npm package name of a bare ``extends`` specifier.

    Args:
        specifier: A package specifier such as ``my-config/base`` or
            ``@scope/config/tsconfig.json``.

    Returns:
        The package name: the first path segment, or the first two for a
        scoped package.
    """
    parts = specifier.split("/")
    count = 2 if specifier.startswith("@") else 1
    return "/".join(parts[:count])


def _read_package_json(package_dir: Path) -> dict[str, Any] | None:
    """Read an installed package's ``package.json``.

    Args:
        package_dir: Directory of an installed node package.

    Returns:
        The parsed object, or ``None`` when it is missing, unreadable, or
        not a JSON object.
    """
    try:
        data = json.loads((package_dir / "package.json").read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    return data if isinstance(data, dict) else None


def _resolve_export(package_dir: Path, *, subpath: str, exports: object) -> Path | None:
    """Resolve an ``extends`` subpath through a package's ``exports`` map.

    Only a target every resolver agrees on is followed: a string, or a
    conditions object whose first condition is ``default``. Other conditions
    depend on the resolver's condition set, so lintro leaves them to tsc.

    Args:
        package_dir: Directory of the installed package.
        subpath: The exported subpath, such as ``./base`` or ``.``.
        exports: The package's ``exports`` value.

    Returns:
        The exported file, or ``None`` when the map does not export
        *subpath* to one deterministic file inside the package.
    """
    if isinstance(exports, str):
        mapping: dict[Any, Any] = {".": exports}
    elif isinstance(exports, dict) and exports:
        subpaths = {str(key).startswith(".") for key in exports}
        if subpaths == {True}:
            mapping = exports
        elif subpaths == {False}:
            # A conditions object exports the package root.
            mapping = {".": exports}
        else:
            # Mixing subpaths and conditions is an invalid map.
            return None
    else:
        return None
    target = mapping.get(subpath)
    if isinstance(target, dict) and next(iter(target), None) == "default":
        target = target["default"]
    if not isinstance(target, str) or not target.startswith("./") or "*" in target:
        return None
    root = package_dir.resolve()
    resolved = (root / target).resolve()
    if not resolved.is_relative_to(root) or not resolved.is_file():
        return None
    return resolved


def _with_json_extension(path: Path) -> Path | None:
    """Append ``.json`` to a whole ``extends`` target, as TypeScript does.

    ``Path.with_suffix`` would replace a dotted basename's last part, so
    ``tsconfig.base`` became ``tsconfig.json`` instead of
    ``tsconfig.base.json``.

    Args:
        path: The ``extends`` target as written, made absolute.

    Returns:
        *path* with ``.json`` appended, or ``None`` when it already ends in
        ``.json``.
    """
    if path.name.endswith(".json"):
        return None
    return path.with_name(f"{path.name}.json")


def _resolve_package_tsconfig(package_dir: Path) -> Path | None:
    """Resolve a tsconfig file path inside a node_modules package directory.

    Honours TypeScript's lookup order: ``package.json``'s ``tsconfig`` field
    first, then ``tsconfig.json`` inside the package.

    Args:
        package_dir: Directory of an installed node package.

    Returns:
        Resolved path to a tsconfig file, or ``None`` if none found.
    """
    package_json = package_dir / "package.json"
    if package_json.is_file():
        try:
            data = json.loads(package_json.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            data = None
        if isinstance(data, dict):
            tsconfig_field = data.get("tsconfig")
            if isinstance(tsconfig_field, str):
                candidate = (package_dir / tsconfig_field).resolve()
                if candidate.is_file():
                    return candidate
                with_json = _with_json_extension(candidate)
                if with_json is not None and with_json.is_file():
                    return with_json
    fallback = package_dir / "tsconfig.json"
    if fallback.is_file():
        return fallback.resolve()
    return None


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def discover_tsconfigs(
    root: Path,
    exclude_patterns: list[str] | None = None,
    *,
    basenames: list[str] | None = None,
) -> list[TsconfigInfo]:
    """Discover all TypeScript sub-projects in a directory tree.

    Strategy:

    1. If the root tsconfig has ``references``, follow them recursively.
    2. Walk the directory tree for ``tsconfig.json`` files, respecting
       *exclude_patterns*.
    3. Deduplicate — configs found via references take precedence.
    4. Filter non-checking configs (``tsconfig.build.json``, etc.) unless
       they were explicitly referenced.
    5. Sort by path depth (deepest first) for "deepest wins" partitioning.

    Args:
        root: Root directory to search.
        exclude_patterns: Gitignore-style patterns to skip directories.
        basenames: Tsconfig filenames to look for during the directory walk.
            Defaults to ``["tsconfig.json", "tsconfig.app.json"]``.

    Returns:
        List of :class:`TsconfigInfo` sorted deepest-first.
    """
    root = root.resolve()
    exclude_patterns = exclude_patterns or []

    # Phase 1: Follow references from root tsconfig
    ref_configs: dict[str, TsconfigInfo] = {}
    ref_seen: set[str] = set()
    root_tsconfig = root / "tsconfig.json"
    if root_tsconfig.exists():
        _collect_references(root_tsconfig, ref_configs, _seen=ref_seen)

    # Phase 2: Walk the directory tree
    walked_configs: dict[str, TsconfigInfo] = {}
    _walk_for_tsconfigs(
        root,
        walked_configs,
        exclude_patterns,
        basenames=basenames,
    )

    # Phase 2b: Collect references from each walked tsconfig too.  Without
    # this, a non-checking config (e.g. ``tsconfig.build.json``) referenced
    # only by a sub-project would be filtered out in Phase 4 because it was
    # never recorded as ref-discovered.
    for walked_path in list(walked_configs):
        _collect_references(Path(walked_path), ref_configs, _seen=ref_seen)

    # Phase 3: Merge — references take precedence
    all_configs: dict[str, TsconfigInfo] = {}
    all_configs.update(walked_configs)
    all_configs.update(ref_configs)  # overwrite with ref versions

    # Phase 4: Filter non-checking configs (unless found via references)
    result: list[TsconfigInfo] = []
    for key, info in all_configs.items():
        filename = info.path.name
        if filename in _NON_CHECKING_CONFIGS and key not in ref_configs:
            continue
        result.append(info)

    # Phase 5: Sort deepest-first (more path parts = deeper)
    result.sort(key=lambda info: len(info.path.parts), reverse=True)

    return result


def _collect_references(
    tsconfig_path: Path,
    result: dict[str, TsconfigInfo],
    *,
    _seen: set[str],
) -> None:
    """Recursively collect tsconfigs from ``references`` arrays.

    Args:
        tsconfig_path: Path to a tsconfig.json file.
        result: Accumulator dict keyed by resolved path string.
        _seen: Cycle detection set.
    """
    abs_path = str(tsconfig_path.resolve())
    if abs_path in _seen:
        return
    _seen.add(abs_path)

    info = resolve_extends_chain(tsconfig_path)
    result[abs_path] = info

    for ref_path in info.references:
        _collect_references(ref_path, result, _seen=_seen)


def _walk_for_tsconfigs(
    root: Path,
    result: dict[str, TsconfigInfo],
    exclude_patterns: list[str],
    *,
    basenames: list[str] | None = None,
) -> None:
    """Walk the directory tree finding tsconfig files.

    Skips ``node_modules``, ``.git``, and directories matching
    *exclude_patterns*.

    Args:
        root: Root directory to walk.
        result: Accumulator dict keyed by resolved path string.
        exclude_patterns: Patterns to exclude.
        basenames: Filenames to look for. Defaults to
            ``["tsconfig.json", "tsconfig.app.json"]``.  Callers (e.g. the
            vue-tsc plugin) can pass a different list to discover
            framework-specific configs.
    """
    if basenames is None:
        basenames = ["tsconfig.json", "tsconfig.app.json"]
    always_skip = {
        "node_modules",
        ".git",
        ".hg",
        ".svn",
        "__pycache__",
        "dist",
        "build",
    }

    for dirpath, dirnames, filenames in os.walk(root):
        # Prune excluded directories in-place — match both basename and
        # relative path so gitignore-style patterns like "packages/*/dist" work
        dirnames[:] = [
            d
            for d in dirnames
            if d not in always_skip
            and not d.startswith(".")
            and not any(
                fnmatch.fnmatch(d, pat)
                or fnmatch.fnmatch(
                    Path(os.path.relpath(os.path.join(dirpath, d), root)).as_posix(),
                    pat,
                )
                for pat in exclude_patterns
            )
        ]

        for basename in basenames:
            if basename in filenames:
                tsconfig_path = Path(dirpath) / basename
                abs_key = str(tsconfig_path.resolve())
                if abs_key not in result:
                    result[abs_key] = resolve_extends_chain(tsconfig_path)


# ---------------------------------------------------------------------------
# Partitioning
# ---------------------------------------------------------------------------


def partition_files(
    files: list[str],
    tsconfigs: list[TsconfigInfo],
    *,
    log_label: str = "tsconfig",
) -> list[tuple[TsconfigInfo | None, list[str]]]:
    """Assign files to their governing tsconfig ("deepest wins").

    Each file is assigned to the deepest :class:`TsconfigInfo` whose
    ``project_dir`` contains the file.  If a parent tsconfig also governs
    a file already claimed by a child, the file is stripped from the parent.

    Files not governed by any tsconfig are grouped under ``None``.

    Expects *tsconfigs* to be sorted deepest-first (as returned by
    :func:`discover_tsconfigs`).

    Args:
        files: Absolute file paths to partition.
        tsconfigs: Discovered tsconfigs, deepest-first.
        log_label: Prefix used in the overlap-stripping log line so the
            calling tool (e.g. ``"tsc"`` or ``"vue-tsc"``) is identifiable.

    Returns:
        List of ``(tsconfig_info_or_none, files)`` tuples.
    """
    claimed: set[str] = set()
    partitions: dict[str | None, list[str]] = {}
    tsconfig_map: dict[str | None, TsconfigInfo | None] = {}

    for info in tsconfigs:
        project_key = str(info.path)
        tsconfig_map[project_key] = info
        partitions[project_key] = []

    # Compare resolved paths: discovery resolves project dirs, so a file
    # reached through a symlinked directory (macOS ``/var`` is
    # ``/private/var``) must be resolved too or it matches no tsconfig.
    project_dirs = [info.project_dir.resolve() for info in tsconfigs]

    # Assign files to deepest matching tsconfig
    for filepath in files:
        abs_file = os.path.abspath(filepath)
        resolved_file = Path(abs_file).resolve()
        assigned = False
        for info, project_dir in zip(tsconfigs, project_dirs, strict=True):
            if not resolved_file.is_relative_to(project_dir):
                continue
            # This file is under this tsconfig's project_dir
            if abs_file not in claimed:
                project_key = str(info.path)
                partitions[project_key].append(abs_file)
                claimed.add(abs_file)
                assigned = True
            break  # deepest match found (tsconfigs sorted deepest-first)

        if not assigned and abs_file not in claimed:
            partitions.setdefault(None, []).append(abs_file)

    # Log overlap stripping
    for info in tsconfigs:
        project_key = str(info.path)
        assigned_files = partitions.get(project_key, [])
        if not assigned_files:
            continue
        # Check if a parent tsconfig also covers this directory
        for parent_info in tsconfigs:
            if parent_info is info:
                continue
            try:
                info.project_dir.relative_to(parent_info.project_dir)
            except ValueError:
                continue
            # parent_info is a parent of info
            if assigned_files:
                logger.info(
                    "[{}] {} — skipping {} file(s) under {} (governed by {})",
                    log_label,
                    parent_info.path,
                    len(assigned_files),
                    info.project_dir,
                    info.path,
                )
            break

    # Build result list
    result: list[tuple[TsconfigInfo | None, list[str]]] = []
    for info in tsconfigs:
        project_key = str(info.path)
        files_for_project = partitions.get(project_key, [])
        result.append((info, files_for_project))

    # Add fallback group
    fallback_files = partitions.get(None, [])
    if fallback_files:
        result.append((None, fallback_files))

    return result


# ---------------------------------------------------------------------------
# Scoping predicate
# ---------------------------------------------------------------------------


def has_explicit_scoping(info: TsconfigInfo) -> bool:
    """Return whether the tsconfig has explicit file scoping.

    A tsconfig has explicit scoping when ``include``, ``files``, or
    ``exclude`` was provided in the config (or anywhere in its ``extends``
    chain) — including when the value is an explicit empty list (e.g.
    ``"files": []``).  Lintro should respect this rather than overriding
    with all discovered files.  An explicit empty list still counts as
    explicit scoping because the user has signaled intent: a child config
    may use ``[]`` to clear a parent's value, and a temp tsconfig would
    silently undo that.  ``exclude`` counts for the same reason — a temp
    tsconfig would clear the exclusions, which is equally incorrect.

    The check uses ``is not None`` rather than truthiness so that an
    explicit empty list is distinguished from an absent field.

    A chain with an unresolved ``extends`` target also counts: the target
    may set any of the three, and a temp tsconfig would replace that
    unknown scope with the discovered files, so tsc's own selection is used.

    Args:
        info: Parsed tsconfig metadata.

    Returns:
        ``True`` if ``include_patterns``, ``files_list``, or
        ``exclude_patterns`` is not ``None`` (i.e. was explicitly set,
        possibly to an empty list), or an unresolved ``extends`` target
        may set one.
    """
    return (
        info.include_patterns is not None
        or info.files_list is not None
        or info.exclude_patterns is not None
        or info.unresolved_extends
    )


# ---------------------------------------------------------------------------
# Shared temp-tsconfig creation
# ---------------------------------------------------------------------------


def may_hide_build_info(info: TsconfigInfo) -> bool:
    """Return whether a chain may turn on build info lintro cannot see.

    Args:
        info: Effective tsconfig from :func:`resolve_extends_chain`.

    Returns:
        ``True`` when an ``extends`` target is unresolved or is an npm
        package. Node resolution of a package can pick a different file than
        lintro's resolver, so lintro does not trust its own reading of one.
    """
    return info.unresolved_extends or info.package_extends


def create_temp_tsconfig(
    base_tsconfig: Path,
    files: list[str] | None,
    cwd: Path,
    *,
    prefix: str = ".lintro-tsc-",
    tool_label: str = "tsc",
    exact_files: bool = False,
    resolved_options: Mapping[str, Any] | None = None,
) -> Path:
    """Create a temporary tsconfig.json extending a base config.

    Shared implementation used by both tsc and vue-tsc plugins.

    The temp config inherits ``compilerOptions`` from the base via
    ``extends`` and overrides ``include`` with the provided file list.
    Creates the temp file next to the base config when possible, falling
    back to the system temp directory for read-only filesystems.

    When the base enables ``incremental`` or ``composite``, tsc writes build
    info even with ``noEmit``. The temp config then points
    ``tsBuildInfoFile`` at a private path next to itself, which
    :func:`remove_temp_tsconfig` deletes, so no stray file is left and the
    user's own build-info cache is not touched. The decision uses
    *resolved_options* when given. Otherwise it uses lintro's ``extends``
    resolver, and when that cannot follow the chain it also sets
    ``incremental``, because tsc rejects ``tsBuildInfoFile`` without it.

    With *files* ``None`` the temp config keeps the base's own scope: it
    sets no ``include``, ``files`` or ``exclude``, and copies the base's
    ``references``, which ``extends`` does not inherit. It must then sit
    next to the base, so ``${configDir}`` and the default ``include`` mean
    the same directory.

    Args:
        base_tsconfig: Path to the original tsconfig.json to extend.
        files: File paths to include (relative to *cwd*), or ``None`` to
            keep the base's own scope.
        cwd: Working directory for resolving paths.
        prefix: Filename prefix for the temp file.
        tool_label: Label used in log messages (``"tsc"`` or ``"vue-tsc"``).
        exact_files: List *files* as the exact root files (``files``) and
            clear ``include``, so neither an inherited ``include`` nor an
            inherited ``files`` list can add another root file.
        resolved_options: The base's effective ``compilerOptions`` as tsc
            resolved them (``--showConfig``), when already known.

    Returns:
        Path to the temporary tsconfig.json file.

    Raises:
        OSError: If the temporary file cannot be created or written, or
            cannot sit next to the base when *files* is ``None``.
    """
    abs_base = base_tsconfig.resolve()

    # Convert relative file paths to absolute paths since the temp tsconfig
    # may be in a different directory than cwd
    abs_files = [str((cwd / f).resolve()) for f in files or []]

    compiler_options: dict[str, Any] = {
        # Ensure noEmit is set (type checking only)
        "noEmit": True,
    }

    # Read typeRoots from the base tsconfig once, up-front, and reuse the
    # extracted value in both the main and the read-only-fallback paths
    # below.  TypeScript resolves typeRoots relative to the config file,
    # so we resolve them to absolute paths here because the temp config
    # lives in a different directory.
    resolved_roots: list[str] | None = None
    try:
        base_content = load_jsonc(abs_base.read_text(encoding="utf-8"))
        resolved_roots = extract_type_roots(base_content, abs_base.parent)
    except (json.JSONDecodeError, OSError) as exc:
        logger.debug(
            "[{}] Could not read typeRoots from {}: {}",
            tool_label,
            abs_base,
            exc,
        )
    if resolved_roots is not None:
        compiler_options["typeRoots"] = resolved_roots

    temp_config: dict[str, Any] = {"extends": str(abs_base)}
    if files is None:
        references = _absolute_references(abs_base)
        if references is not None:
            temp_config["references"] = references
    elif exact_files:
        temp_config["files"] = abs_files
        temp_config["include"] = []
        temp_config["exclude"] = []
    else:
        temp_config["include"] = abs_files
        temp_config["exclude"] = []
    temp_config["compilerOptions"] = compiler_options
    writes_build_info = _writes_build_info(abs_base, resolved_options)

    # Create temp file next to the base tsconfig so TypeScript can resolve
    # types/typeRoots by walking up from the temp file to node_modules.
    # Falls back to system temp dir with explicit typeRoots for read-only
    # filesystems (e.g. Docker volume mounts).
    try:
        fd, temp_path = tempfile.mkstemp(
            suffix=".json",
            prefix=prefix,
            dir=abs_base.parent,
        )
    except OSError:
        if files is None:
            raise
        fd, temp_path = tempfile.mkstemp(
            suffix=".json",
            prefix=prefix.lstrip("."),
        )
        # Preserve existing typeRoots from the base tsconfig and add
        # the default node_modules/@types path so TypeScript can still
        # resolve type packages from the system temp dir.  Reuse the
        # already-extracted typeRoots from the up-front read above
        # instead of re-parsing the file.
        existing_type_roots: list[str] = (
            list(resolved_roots) if resolved_roots is not None else []
        )
        type_roots_explicit = resolved_roots is not None
        default_root = str(cwd / "node_modules" / "@types")
        # Add the default root when typeRoots was absent or had
        # entries (the temp file lives outside the project tree so
        # TypeScript cannot discover it by walking up).  When the
        # user explicitly set typeRoots: [] to disable global types,
        # honour that intent and leave the list empty.
        if (
            not type_roots_explicit or existing_type_roots
        ) and default_root not in existing_type_roots:
            existing_type_roots.append(default_root)
        compiler_options["typeRoots"] = existing_type_roots

    if writes_build_info is not False:
        if writes_build_info is None:
            compiler_options["incremental"] = True
        compiler_options["tsBuildInfoFile"] = str(_build_info_path(Path(temp_path)))

    try:
        with open(fd, "w", encoding="utf-8") as f:
            json.dump(temp_config, f, indent=2)
    except OSError:
        # Clean up on failure
        Path(temp_path).unlink(missing_ok=True)
        raise

    logger.debug(
        "[{}] Created temp tsconfig at {} extending {} with {} files",
        tool_label,
        temp_path,
        abs_base,
        "its own" if files is None else len(files),
    )
    return Path(temp_path)


def _absolute_references(base_tsconfig: Path) -> list[Any] | None:
    """Return a tsconfig's ``references`` with absolute paths.

    Args:
        base_tsconfig: Resolved path of the tsconfig.

    Returns:
        Its ``references`` list with each string ``path`` made absolute, or
        ``None`` when it has none or cannot be read.
    """
    references = parse_tsconfig(base_tsconfig).raw_config.get("references")
    if not isinstance(references, list):
        return None
    return [
        (
            {**ref, "path": str((base_tsconfig.parent / ref["path"]).resolve())}
            if isinstance(ref, dict) and isinstance(ref.get("path"), str)
            else ref
        )
        for ref in references
    ]


def _writes_build_info(
    base_tsconfig: Path,
    resolved_options: Mapping[str, Any] | None,
) -> bool | None:
    """Return whether tsc writes build info for a base tsconfig.

    Args:
        base_tsconfig: Resolved path of the base tsconfig.
        resolved_options: The base's effective ``compilerOptions`` from tsc,
            or ``None`` to use lintro's ``extends`` resolver.

    Returns:
        Whether ``incremental`` or ``composite`` is on, or ``None`` when an
        ``extends`` target lintro cannot resolve, or any npm package
        ``extends`` target, may turn either on. Node resolution of a package
        can pick a different file than lintro's resolver, so lintro does not
        trust its own reading of one.
    """
    if resolved_options is None:
        info = resolve_extends_chain(base_tsconfig)
        if may_hide_build_info(info):
            return None
        resolved_options = info.compiler_options
    return (
        resolved_options.get("incremental") is True
        or resolved_options.get("composite") is True
    )


def _build_info_path(temp_tsconfig: Path) -> Path:
    """Return the private build-info path of a temporary tsconfig.

    Args:
        temp_tsconfig: Temporary tsconfig created by
            :func:`create_temp_tsconfig`.

    Returns:
        The ``.tsbuildinfo`` path next to it, sharing its unique name.
    """
    return temp_tsconfig.with_suffix(".tsbuildinfo")


def remove_temp_tsconfig(temp_tsconfig: Path, *, tool_label: str = "tsc") -> None:
    """Delete a temporary tsconfig and the private build info it names.

    Args:
        temp_tsconfig: Temporary tsconfig created by
            :func:`create_temp_tsconfig`.
        tool_label: Label used in log messages (``"tsc"`` or ``"vue-tsc"``).
    """
    for path in (temp_tsconfig, _build_info_path(temp_tsconfig)):
        try:
            path.unlink(missing_ok=True)
        except OSError as e:
            logger.warning(
                "[{}] Failed to clean up temp file {}: {}",
                tool_label,
                path,
                e,
            )
