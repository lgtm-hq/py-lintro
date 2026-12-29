"""Configuration loader for Lintro.

Loads configuration from .lintro-config.yaml with fallback to
[tool.lintro] in pyproject.toml for backward compatibility.

Supports the new tiered configuration model:
1. execution: What tools run and how
2. enforce: Cross-cutting settings (replaces 'global')
3. defaults: Fallback config when no native config exists
4. tools: Per-tool enable/disable and config source
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any, NamedTuple, get_args

from loguru import logger
from pydantic import BaseModel

from lintro.config.deps_config import DepsConfig
from lintro.config.lintro_config import (
    EnforceConfig,
    ExecutionConfig,
    LintroConfig,
    LintroToolConfig,
    OutputConfig,
)
from lintro.config.review_config import (
    ReviewChecklistConfig,
    ReviewChecklistItemConfig,
    ReviewConfig,
)
from lintro.config.watch_config import WatchConfig
from lintro.enums.config_key import ConfigKey
from lintro.exceptions.errors import ConfigurationError
from lintro.utils.config import _find_pyproject
from lintro.utils.path_utils import find_file_upward
from lintro.utils.plugin_tool_names import known_plugin_tool_names
from lintro.utils.run_options import RETIRED_TOOL_KEYS

try:
    import yaml

    from lintro.utils.yaml_loader import safe_load
except ImportError:
    yaml = None  # type: ignore[assignment]

# Default config file name
LINTRO_CONFIG_FILENAME = ".lintro-config.yaml"
LINTRO_CONFIG_FILENAMES = [
    ".lintro-config.yaml",
    ".lintro-config.yml",
    "lintro-config.yaml",
    "lintro-config.yml",
]

# Sections that must be mappings in each source, before any tier is merged.
MAPPING_SECTIONS: tuple[str, ...] = (
    "enforce",
    "execution",
    "defaults",
    "tools",
    "ai",
    "review",
    "output",
    "watch",
    "deps",
)

# Config sections that are valid in both ``.lintro-config.yaml`` and
# ``[tool.lintro]`` but are parsed by other loaders: ``module_size`` by
# ``lintro.utils.config``, ``licenses`` by ``lintro.config.licenses_config``,
# and ``plugins`` by ``lintro.plugins.discovery``. They are part of the
# schema even though
# ``LintroConfig`` does not model them, so consumers that build an allowlist
# of known top-level keys must include them.
EXTERNALLY_HANDLED_SECTIONS: frozenset[str] = frozenset(
    {
        "licenses",
        "module_size",
        "plugins",
    },
)

# User-level global config file in the home directory. This is the primary
# global location and takes precedence over the XDG fallback below when both
# exist. See ``_find_global_config_file`` for the full resolution order.
GLOBAL_CONFIG_FILENAME = ".lintro-config.yaml"

# XDG base directory fallback: ``$XDG_CONFIG_HOME/lintro/config.yaml`` (with
# ``$XDG_CONFIG_HOME`` defaulting to ``~/.config``). Only consulted when the
# home-directory dotfile above is absent.
XDG_GLOBAL_CONFIG_RELPATH = Path("lintro") / "config.yaml"

# Values of ``LINTRO_GLOBAL_CONFIG`` that disable the global tier instead of
# naming a file. Mirrors the truthy set used for other Lintro env flags
# (``1``/``true``/``yes``/``on``), so ``false``/``no`` work as expected.
GLOBAL_CONFIG_DISABLE_VALUES = frozenset({"", "0", "false", "no", "none", "off"})


def _find_global_config_file() -> Path | None:
    """Resolve the user-level global config file path, if present.

    Resolution order (first existing file wins):

    1. ``LINTRO_GLOBAL_CONFIG`` environment variable — an explicit file path,
       or any value in ``GLOBAL_CONFIG_DISABLE_VALUES`` (``off``, ``0``,
       ``false``, ``no``, ``none`` or empty) to disable the global tier
       entirely (used by hermetic environments such as test suites and CI)
    2. ``~/.lintro-config.yaml`` (home-directory dotfile, the primary location)
    3. ``$XDG_CONFIG_HOME/lintro/config.yaml`` (XDG fallback; ``$XDG_CONFIG_HOME``
       defaults to ``~/.config`` when unset)

    The home-directory dotfile deliberately takes precedence over the XDG
    fallback so a single documented path (``~/.lintro-config.yaml``) is always
    authoritative when it exists.

    Returns:
        Path | None: Path to the global config file, or None if disabled or
            no location exists.

    Raises:
        FileNotFoundError: If ``LINTRO_GLOBAL_CONFIG`` names a path that is not
            an existing file. An explicit path is a deliberate instruction, so
            a typo must fail loudly instead of silently running without the
            intended defaults.
    """
    env_value = os.environ.get("LINTRO_GLOBAL_CONFIG")
    if env_value is not None:
        if env_value.strip().lower() in GLOBAL_CONFIG_DISABLE_VALUES:
            return None
        env_path = Path(env_value).expanduser()
        if not env_path.is_file():
            msg = (
                f"LINTRO_GLOBAL_CONFIG points at {env_path}, which is not an "
                "existing file. Fix the path, or set LINTRO_GLOBAL_CONFIG=off "
                "to disable the user-level global config tier."
            )
            raise FileNotFoundError(msg)
        return env_path

    home_config = Path.home() / GLOBAL_CONFIG_FILENAME
    if home_config.is_file():
        return home_config

    xdg_config_home = os.environ.get("XDG_CONFIG_HOME")
    xdg_base = Path(xdg_config_home) if xdg_config_home else Path.home() / ".config"
    xdg_config = xdg_base / XDG_GLOBAL_CONFIG_RELPATH
    if xdg_config.is_file():
        return xdg_config

    return None


def _home_global_config_paths() -> frozenset[Path]:
    """Return resolved paths for every global-tier filename under ``$HOME``.

    The upward project search uses :data:`LINTRO_CONFIG_FILENAMES`, so a cwd
    nested under the home directory can discover any of those names at the
    home root. Each must be treated as global-tier-only, not only the primary
    ``~/.lintro-config.yaml`` dotfile.

    Returns:
        frozenset[Path]: Resolved home-directory global config paths, or empty
            when ``$HOME`` cannot be resolved.
    """
    try:
        home = Path.home().resolve()
    except (OSError, RuntimeError):  # pragma: no cover - no resolvable home
        return frozenset()

    paths: set[Path] = set()
    for filename in LINTRO_CONFIG_FILENAMES:
        try:
            paths.add((home / filename).resolve())
        except OSError:  # pragma: no cover - defensive
            continue
    return frozenset(paths)


def _is_global_tier_only(
    candidate: Path,
    global_file: Path | None,
) -> bool:
    """Report whether a discovered file belongs to the global tier only.

    Every filename in :data:`LINTRO_CONFIG_FILENAMES` at the home-directory
    root is user-level global config. The upward project search reaches those
    files whenever the cwd sits under ``$HOME`` with no nearer config, but
    they must never be adopted as a project config: doing so reports one file
    as two tiers, empties ``global_contributed_keys``, and — when the global
    tier is disabled — would resurrect files ``LINTRO_GLOBAL_CONFIG=off`` exists
    to exclude. The currently selected global file (which ``LINTRO_GLOBAL_CONFIG``
    may point elsewhere) is excluded on the same grounds.

    Args:
        candidate: Config file returned by the upward project search.
        global_file: Global config file in force, if any.

    Returns:
        bool: True when the candidate must not be used as a project config.
    """
    try:
        resolved = candidate.resolve()
    except OSError:  # pragma: no cover - defensive, resolve() is strict=False
        return False

    if global_file is not None and resolved == global_file.resolve():
        return True

    return resolved in _home_global_config_paths()


def _exclude_global_file_when_tier_disabled(candidate: Path) -> bool:
    """Return True when ``candidate`` belongs to the global tier only.

    Shared by :func:`load_config` (via :func:`_is_global_tier_only`),
    :func:`lintro.plugins.discovery._load_plugins_config`, and
    :func:`lintro.config.licenses_config._load_yaml_section` so all three
    loaders agree on which upward-search hits are global-tier-only. Plugin
    and license loaders call this helper directly because they resolve
    sections independently of the main tiered config parse.

    Every home-root name in :data:`LINTRO_CONFIG_FILENAMES` and the active
    global file (an explicit ``LINTRO_GLOBAL_CONFIG`` path or the XDG
    fallback) must never be adopted as a project config. That remains true
    when the global tier is off, so ``LINTRO_GLOBAL_CONFIG=off`` cannot
    demote ``~/.lintro-config.yaml`` (or sibling home filenames) into a
    project file.

    Args:
        candidate: Config file found by an upward search.

    Returns:
        bool: True when the caller must ignore this file as a project
            config.
    """
    return _is_global_tier_only(
        candidate=candidate,
        global_file=_find_global_config_file(),
    )


def _deep_merge(
    base: dict[str, Any],
    override: dict[str, Any],
) -> dict[str, Any]:
    """Recursively merge ``override`` onto ``base``, returning a new dict.

    Nested mappings are merged key-by-key; any non-mapping value in
    ``override`` (including lists) replaces the corresponding value in
    ``base`` wholesale. Neither input is mutated.

    Args:
        base: Base mapping providing fallback values (e.g. global config).
        override: Mapping whose values take precedence (e.g. project config).

    Returns:
        dict[str, Any]: The deep-merged mapping.
    """
    result: dict[str, Any] = dict(base)
    for key, value in override.items():
        existing = result.get(key)
        if isinstance(existing, dict) and isinstance(value, dict):
            result[key] = _deep_merge(existing, value)
        else:
            result[key] = value
    return result


def _global_contributed_paths(
    global_data: dict[str, Any],
    project_data: dict[str, Any],
    prefix: str = "",
) -> list[str]:
    """Compute dotted key paths whose effective value comes from global config.

    A leaf value is "contributed" by the global config when the global config
    supplies it and the project config does not override that exact key path.

    Args:
        global_data: Raw global config mapping.
        project_data: Raw project config mapping (overrides global).
        prefix: Internal dotted-path prefix used during recursion.

    Returns:
        list[str]: Sorted dotted key paths contributed by the global config.
    """
    paths: list[str] = []
    for key, value in global_data.items():
        path = f"{prefix}{key}"
        project_has = isinstance(project_data, dict) and key in project_data
        project_value = project_data.get(key) if project_has else None
        if isinstance(value, dict):
            # Scalar project override (e.g. tools.ruff: false) replaces the
            # whole tool mapping — do not report global child keys as active.
            if project_has and not isinstance(project_value, dict):
                continue
            sub_project = project_value if isinstance(project_value, dict) else {}
            paths.extend(
                _global_contributed_paths(
                    global_data=value,
                    project_data=sub_project,
                    prefix=f"{path}.",
                ),
            )
        elif not project_has:
            paths.append(path)
    return sorted(paths)


# Top-level config sections that ``load_config`` actually applies, mapped to
# the model whose fields are retained by the corresponding section parser.
# ``ai`` and ``defaults`` are stored verbatim and ``tools`` keys are arbitrary
# tool names, so they carry no leaf-key schema here.
_SECTION_FIELD_OWNERS: dict[str, type[BaseModel]] = {
    "enforce": EnforceConfig,
    "execution": ExecutionConfig,
    "output": OutputConfig,
    "review": ReviewConfig,
}
_SCHEMALESS_SECTIONS = frozenset({"ai", "defaults", "tools"})
# Top-level scalar keys that load_config reads directly.
_TOP_LEVEL_SCALARS = frozenset({"baseline"})


def _with_normalized_tool_keys(data: dict[str, Any]) -> dict[str, Any]:
    """Lowercase the ``tools`` and ``defaults`` keys of a raw config mapping.

    ``_parse_tools_config`` and ``_parse_defaults`` lowercase tool names, so a
    global ``tools: {Ruff: false}`` / ``defaults: {Prettier: {...}}`` and a
    project ``tools: {ruff: {...}}`` / ``defaults: {prettier: {...}}`` would
    otherwise survive the merge as two entries. The later parsed alias then
    overwrites the whole map. Normalizing before the merge (and before
    contribution tracking) makes both tiers agree on one key per tool.

    Args:
        data: Raw config mapping for one tier.

    Returns:
        dict[str, Any]: A shallow copy whose ``tools`` and ``defaults`` keys
            are lowercased, or the input unchanged when neither mapping is
            present.
    """
    tools = data.get("tools")
    defaults = data.get("defaults")
    if not isinstance(tools, dict) and not isinstance(defaults, dict):
        return data
    normalized = dict(data)
    if isinstance(tools, dict):
        # Keep non-string keys intact so ``_parse_tools_config`` still
        # fail-closes instead of silently stringifying YAML floats.
        normalized["tools"] = {
            (name.lower() if isinstance(name, str) else name): value
            for name, value in tools.items()
        }
    if isinstance(defaults, dict):
        normalized["defaults"] = {
            (name.lower() if isinstance(name, str) else name): value
            for name, value in defaults.items()
        }
    return normalized


def _merge_tools_section(
    global_tools: dict[str, Any],
    project_tools: dict[str, Any],
) -> dict[str, Any]:
    """Merge the ``tools`` section, preserving a global scalar enable flag.

    A scalar tool entry (``ruff: false``) is a complete statement about the
    tool, so a scalar in the project config replaces the global mapping
    wholesale. A project *mapping* that never mentions ``enabled`` is only a
    partial statement, so the global scalar still supplies ``enabled``;
    otherwise ``_parse_tool_config`` would silently default it back to True and
    a globally disabled tool would run.

    Args:
        global_tools: Raw ``tools`` mapping from the global config.
        project_tools: Raw ``tools`` mapping from the project config.

    Returns:
        dict[str, Any]: The merged ``tools`` mapping.
    """
    merged = _deep_merge(base=global_tools, override=project_tools)
    for name, project_value in project_tools.items():
        global_value = global_tools.get(name)
        if isinstance(project_value, dict) and isinstance(global_value, bool):
            entry = dict(merged.get(name) or {})
            entry.setdefault("enabled", global_value)
            merged[name] = entry
    return merged


def _global_tool_enable_contributions(
    global_tools: dict[str, Any],
    project_tools: dict[str, Any],
) -> list[str]:
    """Report ``tools.<name>.enabled`` keys supplied by a global scalar entry.

    Complements ``_global_contributed_paths``, which sees the global scalar as
    overridden by the project mapping and therefore skips it even though
    ``_merge_tools_section`` keeps it in force.

    Args:
        global_tools: Raw ``tools`` mapping from the global config.
        project_tools: Raw ``tools`` mapping from the project config.

    Returns:
        list[str]: Dotted paths for enable flags still coming from global.
    """
    paths: list[str] = []
    for name, project_value in project_tools.items():
        global_value = global_tools.get(name)
        if (
            isinstance(project_value, dict)
            and isinstance(global_value, bool)
            and "enabled" not in project_value
        ):
            paths.append(f"tools.{name}.enabled")
    return paths


def _nested_model(owner: type[BaseModel], field: str) -> type[BaseModel] | None:
    """Return the model a field is parsed into, when it is itself a model.

    Optional annotations are unwrapped so ``ReviewConfig.checklist`` typed as
    ``ReviewChecklistConfig | None`` still resolves to the nested model.

    Args:
        owner: Model that declares the field.
        field: Field name to resolve.

    Returns:
        type[BaseModel] | None: The nested model, or None when the field is not
            a model (a scalar, list or free-form mapping).
    """
    info = owner.model_fields.get(field)
    if info is None:
        return None
    candidates = [info.annotation, *get_args(info.annotation)]
    for candidate in candidates:
        if isinstance(candidate, type) and issubclass(candidate, BaseModel):
            return candidate
    return None


def _is_effective_contributed_path(path: str) -> bool:
    """Report whether a dotted global key survives section parsing.

    ``_global_contributed_paths`` works on raw YAML, so it happily reports keys
    the section parsers drop (an unknown ``output.typo`` or
    ``review.checklist.typo``, a section ``load_config`` does not read at all).
    Reporting those in ``lintro config`` would advertise values that never take
    effect. Every segment backed by a model is checked, not just the first, so
    nested sections are filtered as strictly as flat ones.

    Args:
        path: Dotted key path contributed by the global config.

    Returns:
        bool: True when the key is retained by the parser for its section.
    """
    parts = path.split(".")
    section = parts[0]
    if section in _TOP_LEVEL_SCALARS:
        return len(parts) == 1
    if section in _SCHEMALESS_SECTIONS:
        # tools.<name>.<field> is the only schema-bearing depth here.
        if section == "tools" and len(parts) >= 3:
            return parts[2] in LintroToolConfig.model_fields
        return True
    owner: type[BaseModel] | None = _SECTION_FIELD_OWNERS.get(section)
    if owner is None:
        # Not a section load_config reads (e.g. licenses, plugins), or a bare
        # scalar where a mapping is expected.
        return False
    for index, part in enumerate(parts[1:], start=1):
        if part not in owner.model_fields:
            return False
        nested = _nested_model(owner=owner, field=part)
        if nested is None:
            # Free-form or scalar field: anything below it is opaque to us.
            return True
        if index == len(parts) - 1:
            return True
        owner = nested
    # ``path`` was the bare section name, i.e. a scalar where a mapping belongs.
    return False


def _find_config_file(start_dir: Path | None = None) -> Path | None:
    """Find .lintro-config.yaml by searching upward from start_dir.

    Args:
        start_dir: Directory to start searching from. Defaults to cwd.

    Returns:
        Path | None: Path to config file if found.
    """
    current = Path(start_dir) if start_dir else Path.cwd()
    current = current.resolve()
    return find_file_upward(current, LINTRO_CONFIG_FILENAMES)


def _load_yaml_file(path: Path) -> dict[str, Any]:
    """Load a YAML file.

    Args:
        path: Path to YAML file.

    Returns:
        dict[str, Any]: Parsed YAML content.

    Raises:
        ImportError: If PyYAML is not installed.
        ValueError: If the document is not a mapping.
    """
    if yaml is None:
        raise ImportError(
            "PyYAML is required to load .lintro-config.yaml. "
            "Install it with: pip install pyyaml",
        )

    with path.open(encoding="utf-8") as f:
        content = safe_load(f)

    if not isinstance(content, dict):
        actual = "null" if content is None else type(content).__name__
        raise ValueError(f"Config document {path} must be a mapping, got {actual}")
    return content


def _load_pyproject_fallback() -> tuple[dict[str, Any], Path | None]:
    """Load [tool.lintro] from pyproject.toml as fallback.

    Searches upward from current directory for pyproject.toml, consistent
    with _find_config_file's search behavior.

    Returns:
        tuple[dict[str, Any], Path | None]: Tuple of (config data, path to
            pyproject.toml). Path is None if no pyproject.toml was found.
    """
    current = Path.cwd().resolve()

    while True:
        pyproject_path = current / "pyproject.toml"
        if pyproject_path.exists():
            try:
                with pyproject_path.open("rb") as f:
                    data = tomllib.load(f)
                tool = data.get("tool", {})
                if not isinstance(tool, dict):
                    logger.warning(
                        f"'tool' in {pyproject_path} is not a table; "
                        "ignoring pyproject fallback.",
                    )
                    return {}, None
                lintro = tool.get("lintro", {})
                if not isinstance(lintro, dict):
                    logger.warning(
                        f"'tool.lintro' in {pyproject_path} is not a table; "
                        "ignoring pyproject fallback.",
                    )
                    return {}, None
                return lintro, pyproject_path
            except tomllib.TOMLDecodeError as e:
                logger.warning(
                    f"Failed to parse pyproject.toml at {pyproject_path}: {e}",
                )
                return {}, None
            except OSError as e:
                logger.debug(f"Could not read pyproject.toml at {pyproject_path}: {e}")
                return {}, None

        # Move up one directory
        parent = current.parent
        if parent == current:
            # Reached filesystem root
            break
        current = parent

    return {}, None


def _parse_enforce_config(data: dict[str, Any]) -> EnforceConfig:
    """Parse enforce configuration section.

    Args:
        data: Raw 'enforce' or 'global' section from config.

    Returns:
        EnforceConfig: Parsed enforce configuration.
    """
    return EnforceConfig(
        line_length=data.get("line_length"),
        target_python=data.get("target_python"),
    )


def normalize_enabled_tools(raw: Any) -> Any:
    """Normalize a raw ``execution.enabled_tools`` value.

    A string becomes a one-element list. Blank strings (including blank list
    entries) are dropped, and a value left with no entries is the deprecated
    spelling of "unset" and becomes ``None``. Other types pass through so the
    model reports them.

    Args:
        raw: The raw configuration value.

    Returns:
        Any: ``None`` when unset or blank, otherwise the cleaned list (or the
        unchanged non-string, non-list value).
    """
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return raw
    cleaned = [
        entry.strip() if isinstance(entry, str) else entry
        for entry in raw
        if not (isinstance(entry, str) and not entry.strip())
    ]
    return cleaned or None


def _parse_execution_config(data: dict[str, Any]) -> ExecutionConfig:
    """Parse execution configuration section.

    Args:
        data: Raw 'execution' section from config.

    Returns:
        ExecutionConfig: Parsed execution configuration.

    Raises:
        ValueError: If max_fix_retries is not a valid positive integer.
    """
    enabled_tools = normalize_enabled_tools(data.get("enabled_tools"))

    # Validate max_fix_retries
    raw_retries = data.get("max_fix_retries")
    if raw_retries is None:
        max_fix_retries = 3
    elif isinstance(raw_retries, bool):
        raise ValueError(
            "execution.max_fix_retries must be an integer, got bool",
        )
    elif isinstance(raw_retries, int):
        max_fix_retries = raw_retries
    elif isinstance(raw_retries, str):
        try:
            max_fix_retries = int(raw_retries.strip())
        except ValueError:
            raise ValueError(
                f"execution.max_fix_retries must be an integer, "
                f"got {type(raw_retries).__name__}: {raw_retries!r}",
            ) from None
    else:
        raise ValueError(
            f"execution.max_fix_retries must be an integer, "
            f"got {type(raw_retries).__name__}: {raw_retries!r}",
        )
    if not 1 <= max_fix_retries <= 10:
        raise ValueError(
            f"execution.max_fix_retries must be between 1 and 10, "
            f"got {max_fix_retries}",
        )

    # max_workers, artifacts, and snapshot settings are optional; when
    # absent, ExecutionConfig applies its own defaults. Only forward them
    # when present so the model defaults still win on omission.
    optional_fields: dict[str, Any] = {}
    if "max_workers" in data:
        optional_fields["max_workers"] = data["max_workers"]
    if "artifacts" in data:
        optional_fields["artifacts"] = data["artifacts"]
    if "precedence" in data:
        optional_fields["precedence"] = _parse_precedence(data["precedence"])
    if "tool_snapshot_ttl" in data:
        optional_fields["tool_snapshot_ttl"] = data["tool_snapshot_ttl"]
    if "strict_missing_tools" in data:
        optional_fields["strict_missing_tools"] = data["strict_missing_tools"]
    if "exit_code_detail" in data:
        optional_fields["exit_code_detail"] = data["exit_code_detail"]
    if "fail_if_no_tool_could_run" in data:
        optional_fields["fail_if_no_tool_could_run"] = data["fail_if_no_tool_could_run"]
    if "version_check_timeout" in data:
        optional_fields["version_check_timeout"] = data["version_check_timeout"]
    if "profile" in data:
        optional_fields["profile"] = data["profile"]

    return ExecutionConfig(
        enabled_tools=enabled_tools,
        fail_fast=data.get("fail_fast", False),
        parallel=data.get("parallel", True),
        auto_install_deps=data.get("auto_install_deps"),
        max_fix_retries=max_fix_retries,
        **optional_fields,
    )


def _parse_precedence(raw: Any) -> list[tuple[str, str]]:
    """Parse ``execution.precedence`` into ``(winner, loser)`` pairs.

    Args:
        raw: The value as YAML/TOML produced it.

    Returns:
        Lowercased pairs, in the order given.

    Raises:
        ValueError: If the value is not a list of two-element tool-name pairs,
            or a pair names the same tool twice.
    """
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise ValueError(
            "execution.precedence must be a list of [winner, loser] pairs, "
            f"got {type(raw).__name__}",
        )
    pairs: list[tuple[str, str]] = []
    for entry in raw:
        if (
            not isinstance(entry, (list, tuple))
            or len(entry) != 2
            or not all(isinstance(part, str) for part in entry)
        ):
            # A non-string part must be rejected rather than coerced: YAML
            # spells a missing value as ``null``, and ``str(None)`` is the
            # name "none", which would sail past the empty-name check below
            # and become an inert override nobody can see is wrong.
            raise ValueError(
                "execution.precedence entries must be [winner, loser] pairs "
                f"of tool names, got {entry!r}",
            )
        winner, loser = (part.strip().lower() for part in entry)
        if not winner or not loser:
            raise ValueError(
                f"execution.precedence tool names must be non-empty, got {entry!r}",
            )
        if winner == loser:
            raise ValueError(
                f"execution.precedence pair names one tool twice: {entry!r}",
            )
        pairs.append((winner, loser))
    return pairs


def _parse_tool_config(tool_name: str, data: dict[str, Any]) -> LintroToolConfig:
    """Parse a single tool configuration.

    Tools control enablement, auto-install and optional packaged rules.
    Retired keys such as ``config_source`` are recorded for a warning and
    kept out of the plugin options, so they never reach a tool.

    Args:
        tool_name: Name of the tool being parsed (used in error messages).
        data: Raw tool configuration dict.

    Returns:
        LintroToolConfig: Parsed tool configuration.

    Raises:
        ValueError: If auto_install is not a boolean.
    """
    enabled = data.get("enabled", True)
    auto_install_raw = data.get("auto_install")
    auto_install: bool | None = None
    if isinstance(auto_install_raw, bool):
        auto_install = auto_install_raw
    elif auto_install_raw is not None:
        type_name = type(auto_install_raw).__name__
        raise ValueError(
            f"tools.{tool_name}.auto_install must be a boolean, got {type_name}",
        )

    config = LintroToolConfig(
        enabled=enabled,
        auto_install=auto_install,
        rule_packs=data.get("rule_packs", []),
    )
    config._plugin_options = _plugin_keys(data)
    config._retired_keys = {key for key in data if key in RETIRED_TOOL_KEYS}
    config._explicit_keys = {
        key for key in data if key in LintroToolConfig.model_fields
    }
    return config


def _plugin_keys(block: object) -> dict[str, object]:
    """Extract candidates without treating structural fields as plugin input.

    Args:
        block: One tool's raw options from a single tier.

    Returns:
        Non-structural keys, empty for scalar declarations.
    """
    if not isinstance(block, dict):
        return {}
    return {
        str(key): value
        for key, value in block.items()
        if key not in LintroToolConfig.model_fields and key not in RETIRED_TOOL_KEYS
    }


def _parse_tools_config(data: dict[str, Any]) -> dict[str, LintroToolConfig]:
    """Parse all tool configurations.

    Each ``tools.<name>`` value must be a mapping (including ``{}``) or a
    boolean. A bare YAML entry such as ``tools.ruff:`` is null and is
    rejected.

    Args:
        data: Raw 'tools' section from config.

    Returns:
        dict[str, LintroToolConfig]: Tool configurations keyed by tool name.

    Raises:
        ValueError: If a tool name is not a string, or a tool entry is
            neither a mapping nor a boolean.
    """
    tools: dict[str, LintroToolConfig] = {}

    for tool_name, tool_data in data.items():
        if not isinstance(tool_name, str):
            raise ValueError(
                f"tool name must be a string, got {type(tool_name).__name__}.",
            )
        name = tool_name.lower()
        if isinstance(tool_data, dict):
            tools[name] = _parse_tool_config(
                name,
                tool_data,
            )
        elif isinstance(tool_data, bool):
            # Simple enabled/disabled flag. It sets ``enabled`` as explicitly
            # as ``enabled: true`` does, which is what opts in a tool that is
            # off by default (``ToolDefinition.default_enabled``).
            tools[name] = LintroToolConfig(enabled=tool_data)
            tools[name]._explicit_keys = {"enabled"}
        else:
            actual = "null" if tool_data is None else type(tool_data).__name__
            raise ValueError(
                f"tools.{name} must be a mapping or boolean, got {actual}.",
            )

    return tools


def _parse_defaults(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Parse defaults configuration section.

    Args:
        data: Raw 'defaults' section from config.

    Returns:
        dict[str, dict[str, Any]]: Defaults configurations keyed by tool name.
    """
    defaults: dict[str, dict[str, Any]] = {}

    for tool_name, tool_defaults in data.items():
        if isinstance(tool_defaults, dict):
            defaults[tool_name.lower()] = tool_defaults

    return defaults


def _parse_review_checklist_item_config(data: Any) -> dict[str, Any]:
    """Filter unknown keys from a single custom checklist item mapping.

    Args:
        data: Raw checklist item mapping from config.

    Returns:
        Mapping containing only recognized checklist item fields.

    Raises:
        ValueError: When the checklist item entry is not a mapping.
    """
    if not isinstance(data, dict):
        msg = "review.checklist.items entries must be mappings"
        raise ValueError(msg)

    known_fields = set(ReviewChecklistItemConfig.model_fields)
    unknown = set(data) - known_fields
    if unknown:
        msg = f"Unknown review.checklist.items keys: {', '.join(sorted(unknown))}"
        raise ValueError(msg)
    return dict(data)


def _parse_review_checklist_config(data: Any) -> dict[str, Any]:
    """Filter unknown keys from the review checklist section.

    Args:
        data: Raw ``review.checklist`` mapping from config.

    Returns:
        Mapping containing only recognized checklist fields.

    Raises:
        ValueError: When the checklist section is not a mapping.
    """
    if not isinstance(data, dict):
        msg = "review.checklist config must be a mapping"
        raise ValueError(msg)

    known_fields = set(ReviewChecklistConfig.model_fields)
    unknown = set(data) - known_fields
    if unknown:
        msg = f"Unknown review.checklist keys: {', '.join(sorted(unknown))}"
        raise ValueError(msg)
    filtered = dict(data)
    items_data = filtered.get("items")
    if isinstance(items_data, list):
        parsed_items: list[dict[str, Any]] = []
        for item in items_data:
            if not isinstance(item, dict):
                msg = "review.checklist.items entries must be mappings"
                raise ValueError(msg)
            parsed_items.append(_parse_review_checklist_item_config(item))
        filtered["items"] = parsed_items
    return filtered


def _parse_review_config(data: dict[str, Any]) -> ReviewConfig:
    """Parse review configuration section.

    Raises ``ValueError`` when the review section is not a mapping.

    Args:
        data: Raw ``review`` mapping from config.

    Returns:
        ReviewConfig: Parsed review configuration.
    """
    data = _require_mapping_value(data, label="review config")
    if not data:
        return ReviewConfig()

    known_fields = set(ReviewConfig.model_fields)
    unknown = set(data) - known_fields
    if unknown:
        logger.warning(
            "Unknown review config keys ignored: {}",
            ", ".join(sorted(unknown)),
        )
    filtered = {key: value for key, value in data.items() if key in known_fields}
    checklist_data = filtered.get("checklist")
    if checklist_data is not None:
        filtered["checklist"] = _parse_review_checklist_config(checklist_data)
    return ReviewConfig(**filtered)


def _parse_output_config(data: dict[str, Any]) -> OutputConfig:
    """Parse the console output configuration section.

    Args:
        data: Raw ``output`` mapping from config.

    Returns:
        OutputConfig: Parsed output configuration.

    Raises:
        ValueError: When the output section is not a mapping or ``art`` is not
            a boolean.
    """
    data = _require_mapping_value(data, label="output config")
    if not data:
        return OutputConfig()

    known_fields = set(OutputConfig.model_fields)
    unknown = set(data) - known_fields
    if unknown:
        logger.warning(
            "Unknown output config keys ignored: {}",
            ", ".join(sorted(unknown)),
        )
    filtered = {key: value for key, value in data.items() if key in known_fields}

    art = filtered.get("art")
    if art is not None and not isinstance(art, bool):
        msg = f"output.art must be a boolean, got {type(art).__name__}"
        raise ValueError(msg)

    return OutputConfig(**filtered)


def _parse_deps_config(data: dict[str, Any]) -> DepsConfig:
    """Parse the ``deps`` configuration section.

    Args:
        data: Raw ``deps`` mapping from config.

    Returns:
        DepsConfig: Parsed dependency policy configuration.

    Raises:
        ValueError: When the deps section is not a mapping, or contains an
            unknown key. Because ``deps`` gates dependency-spec enforcement, a
            misspelled key (for example ``pollicy`` for ``policy``) must fail
            loudly rather than silently fall back to the default policy and let
            specs that should fail pass in CI.
    """
    data = _require_mapping_value(data, label="deps config")
    if not data:
        return DepsConfig()

    known_fields = set(DepsConfig.model_fields)
    unknown = set(data) - known_fields
    if unknown:
        known = ", ".join(sorted(known_fields))
        msg = (
            f"Unknown deps config key(s): {', '.join(sorted(unknown))}. "
            f"Valid keys are: {known}"
        )
        raise ValueError(msg)
    return DepsConfig(**data)


def _parse_watch_config(data: dict[str, Any]) -> WatchConfig:
    """Parse the ``watch`` configuration section.

    Raises ``ValueError`` when the watch section is not a mapping.

    Args:
        data: Raw ``watch`` mapping from config.

    Returns:
        WatchConfig: Parsed watch configuration.
    """
    data = _require_mapping_value(data, label="watch config")
    if not data:
        return WatchConfig()

    known_fields = set(WatchConfig.model_fields)
    unknown = set(data) - known_fields
    if unknown:
        logger.warning(
            "Unknown watch config keys ignored: {}",
            ", ".join(sorted(unknown)),
        )
    filtered = {key: value for key, value in data.items() if key in known_fields}
    if isinstance(filtered.get("tools"), str):
        filtered["tools"] = [filtered["tools"]]
    return WatchConfig(**filtered)


class _PyprojectLintroCatalog(NamedTuple):
    """Name catalog shared by the pyproject converter and validator.

    Attributes:
        known_tools: Tool names including hyphen/underscore aliases.
        tool_aliases: Alias-to-canonical tool name map.
        reserved_keys: Non-tool keys reserved under ``[tool.lintro]``.
        execution_keys: ``ExecutionConfig`` field names.
        enforce_keys: ``EnforceConfig`` field names.
    """

    known_tools: set[str]
    tool_aliases: dict[str, str]
    reserved_keys: set[str]
    execution_keys: frozenset[str]
    enforce_keys: frozenset[str]


def _pyproject_lintro_catalog() -> _PyprojectLintroCatalog:
    """Return known tools, aliases, and reserved keys for ``[tool.lintro]``.

    Shared by the pyproject converter and the config validator so YAML
    ``tools:`` entries and TOML tool tables accept the same name set
    (``ToolName``, legacy aliases, and installed plugins). Plugin names come
    from :func:`~lintro.utils.plugin_tool_names.known_plugin_tool_names`, which
    reads entry-point metadata and does not trigger a discovery pass. Execution
    and enforce key sets come from the Pydantic models so the converter and
    validator cannot drift.

    Returns:
        _PyprojectLintroCatalog: Known tool names (including aliases),
            alias-to-canonical map, reserved non-tool keys, and the
            execution/enforce field sets.
    """
    # Inline imports: ToolName is a static StrEnum that does not trigger
    # the plugin registry; `lintro.utils.config` is imported here to avoid a
    # circular dependency between config_loader and the tool subsystem.
    from lintro.enums.tool_name import ToolName
    from lintro.utils.config import LEGACY_TOOL_SECTION_ALIASES

    known_tools = {t.value for t in ToolName} | {
        t.value.replace("_", "-") for t in ToolName
    }
    tool_aliases = dict(LEGACY_TOOL_SECTION_ALIASES)

    execution_keys = frozenset(ExecutionConfig.model_fields)
    enforce_keys = frozenset(EnforceConfig.model_fields)
    externally_handled_sections = set(EXTERNALLY_HANDLED_SECTIONS)
    reserved_keys = (
        set(execution_keys)
        | set(enforce_keys)
        | externally_handled_sections
        | {
            "ai",
            "baseline",
            "defaults",
            "deps",
            "output",
            "review",
            "tool",
            "tools",
            "watch",
            ConfigKey.VERSIONS.value.lower(),
        }
    )
    reserved_keys |= {name.replace("_", "-") for name in reserved_keys}

    # ToolName never sees entry-point-discovered tools, so config for an
    # externally installed plugin used to be dropped on the floor (#1757).
    for plugin_name in known_plugin_tool_names():
        variants = {
            plugin_name,
            plugin_name.replace("_", "-"),
            plugin_name.replace("-", "_"),
        }
        for variant in variants:
            if variant not in known_tools and variant not in reserved_keys:
                tool_aliases.setdefault(variant, plugin_name)

    known_tools.update(tool_aliases.keys())
    return _PyprojectLintroCatalog(
        known_tools=known_tools,
        tool_aliases=tool_aliases,
        reserved_keys=reserved_keys,
        execution_keys=execution_keys,
        enforce_keys=enforce_keys,
    )


def known_config_tool_names() -> frozenset[str]:
    """Return tool names the loader accepts in configuration.

    Includes ``ToolName`` values (underscore and hyphen forms), legacy
    section aliases such as ``markdownlint-cli2``, and installed plugin
    names. Does not trigger plugin discovery.

    Returns:
        frozenset[str]: Recognized tool identifiers.
    """
    catalog = _pyproject_lintro_catalog()
    return frozenset(catalog.known_tools)


def _convert_pyproject_to_config(data: dict[str, Any]) -> dict[str, Any]:
    """Convert pyproject.toml [tool.lintro] format to .lintro-config.yaml format.

    The pyproject format uses flat tool sections like [tool.lintro.ruff],
    while .lintro-config.yaml uses nested tools: section.

    Nested ``execution``, ``enforce`` and tool tables must be mappings.
    Raises ``ValueError`` when one of these tables is not a mapping.
    Other section values are passed through so :func:`build_config_from_dict`
    can validate their types.

    Args:
        data: Raw [tool.lintro] section from pyproject.toml.

    Returns:
        dict[str, Any]: Converted configuration in .lintro-config.yaml format.
    """
    result: dict[str, Any] = {
        "enforce": {},
        "execution": {},
        "defaults": {},
        "tools": {},
        "ai": {},
        "review": {},
        "output": {},
        "watch": {},
        "deps": {},
    }

    catalog = _pyproject_lintro_catalog()
    known_tools = catalog.known_tools
    tool_aliases = catalog.tool_aliases
    execution_keys = catalog.execution_keys
    enforce_keys = catalog.enforce_keys

    # Keys and sections that are valid under [tool.lintro] but are parsed by
    # other loaders, not by this converter. Listing them keeps the unknown-key
    # warning below from crying wolf about legitimate config.
    externally_handled_sections = set(EXTERNALLY_HANDLED_SECTIONS)

    unknown_keys: list[str] = []

    for key, value in data.items():
        key_lower = key.lower()

        if key_lower in known_tools:
            # Tool-specific config - normalize aliases to canonical names
            canonical_name = tool_aliases.get(key_lower, key_lower)
            result["tools"][canonical_name] = value
        elif key_lower in ("tool", "tools"):
            # Nested per-tool table, mirroring the ``tools:`` section of
            # .lintro-config.yaml: ``[tool.lintro.tool.trufflehog]`` /
            # ``[tool.lintro.tools.trufflehog]``. Without this the whole table
            # was dropped, so ``enabled = false`` silently did nothing and the
            # tool kept running (#1716).
            table_path = f"tool.lintro.{key_lower}"
            nested_tools = _require_mapping_value(
                value,
                label=table_path,
            )
            for nested_key, nested_value in nested_tools.items():
                nested_lower = str(nested_key).lower()
                if nested_lower not in known_tools:
                    unknown_keys.append(f"{key_lower}.{nested_key}")
                    continue
                nested_canonical = tool_aliases.get(nested_lower, nested_lower)
                result["tools"].setdefault(nested_canonical, nested_value)
        elif key_lower in ("execution", "enforce"):
            # Nested tables are the structured form of the same keys
            # accepted flat under ``[tool.lintro]``.
            table_path = f"tool.lintro.{key_lower}"
            section_data = _require_mapping_value(
                value,
                label=table_path,
            )
            result[key_lower].update(
                {
                    nested_key.replace("-", "_"): nested_value
                    for nested_key, nested_value in section_data.items()
                },
            )
        elif key in execution_keys or key.replace("-", "_") in execution_keys:
            # Execution config
            result["execution"][key.replace("-", "_")] = value
        elif key in enforce_keys or key.replace("-", "_") in enforce_keys:
            # Enforce config
            result["enforce"][key.replace("-", "_")] = value
        elif key_lower == ConfigKey.VERSIONS.value.lower():
            # Skip versions (handled separately)
            pass
        elif key_lower == "baseline":
            result["baseline"] = value
        elif key_lower in ("defaults", "ai", "review", "output", "watch", "deps"):
            # Preserve invalid values for the shared section mapping check.
            result[key_lower] = value
        elif key_lower in externally_handled_sections:
            # Parsed elsewhere; nothing to convert here.
            pass
        else:
            unknown_keys.append(key)

    if unknown_keys:
        # Silent discard is what kept this bug and #1716 invisible.
        logger.warning(
            "Ignoring unrecognized [tool.lintro] config key(s): {}. They match "
            "no known tool, execution setting, or config section.",
            ", ".join(sorted(unknown_keys)),
        )

    return result


def _structural_pyproject_config(data: dict[str, Any]) -> dict[str, Any]:
    """Convert TOML settings, leaving plugin options to the unified manager.

    Args:
        data: Raw [tool.lintro] section.

    Returns:
        Configuration containing only structural per-tool fields.
    """
    result = _convert_pyproject_to_config(data)
    for name, block in result["tools"].items():
        if isinstance(block, dict):
            result["tools"][name] = {
                key: value
                for key, value in block.items()
                if key in LintroToolConfig.model_fields
            }
    return result


def load_config(
    config_path: Path | str | None = None,
    allow_pyproject_fallback: bool = True,
    *,
    validate_source_tools: bool = True,
) -> LintroConfig:
    """Load Lintro configuration.

    Precedence (lowest to highest, later tiers override earlier ones
    key-by-key via deep merge):

    1. Built-in defaults (empty configuration)
    2. User-level global config (``~/.lintro-config.yaml`` or the XDG fallback)
    3. Project config (explicit ``config_path``, an upward-searched
       ``.lintro-config.yaml`` variant, or ``[tool.lintro]`` in
       ``pyproject.toml``)

    The global config supplies base values; the project config overrides them
    key-by-key, including nested ``ai:`` and ``tools:`` sections. A missing
    global file or an empty mapping is not an error, but an explicit
    ``LINTRO_GLOBAL_CONFIG`` path that does not exist is: that raises
    ``FileNotFoundError`` from ``_find_global_config_file``.

    ``global_contributed_keys`` lists only keys that survive section parsing,
    so it never advertises a global value that has no effect.

    In the ``tools`` section a scalar entry (``ruff: false``) is a complete
    statement: a project scalar replaces the global mapping wholesale. A
    project mapping that omits ``enabled`` is a partial statement, so a global
    scalar still supplies the enable flag.

    Args:
        config_path: Explicit path to config file. If None, searches for
            .lintro-config.yaml.
        allow_pyproject_fallback: Whether to fall back to pyproject.toml
            if no .lintro-config.yaml is found.
        validate_source_tools: Check structural tool fields before merging tiers.
            Validation callers may disable this after collecting source errors.

    Returns:
        LintroConfig: Loaded configuration.

    Raises:
        ConfigurationError: When a document or an explicitly provided section
            is not a mapping, or a parsed config value is invalid.
    """
    project_data: dict[str, Any] = {}
    toml_options: dict[str, Any] | None = None
    discovered_toml_options: dict[str, Any] | None = None
    resolved_path: str | None = None

    try:
        # Load the user-level global config first (base tier). A missing file
        # or an empty mapping is not an error.
        global_data: dict[str, Any] = {}
        global_config_path: str | None = None
        global_file = _find_global_config_file()
        if global_file is not None:
            global_data = _load_yaml_file(global_file)
            global_config_path = str(global_file.resolve())
            logger.debug(f"Loaded global config from: {global_config_path}")

        global_only = bool(
            config_path
            and global_file
            and Path(config_path).resolve() == global_file.resolve(),
        )

        if global_only:
            toml_options = {}

        # Try explicit path first
        if config_path and not global_only:
            path = Path(config_path)
            if path.exists():
                if path.suffix == ".toml":
                    with path.open("rb") as stream:
                        tool = _require_mapping_value(
                            tomllib.load(stream).get("tool", {}),
                            "tool",
                        )
                    lintro_section = _require_mapping_value(
                        tool.get("lintro", {}),
                        "tool.lintro",
                    )
                    toml_options = lintro_section
                    project_data = _structural_pyproject_config(lintro_section)
                else:
                    project_data = _load_yaml_file(path)
                resolved_path = str(path.resolve())
                logger.debug(f"Loaded config from explicit path: {resolved_path}")
            else:
                logger.warning(f"Config file not found: {config_path}")

        # Try searching for .lintro-config.yaml
        if not project_data and not global_only:
            found_path = _find_config_file()
            if found_path is not None and _is_global_tier_only(
                candidate=found_path,
                global_file=global_file,
            ):
                # A project directory nested under the home directory makes the
                # upward search reach the user-level global file itself. That file
                # is the global tier, not a project config: adopting it as both
                # would report it twice and silently empty
                # ``global_contributed_keys`` (every global leaf would look
                # "overridden" by itself). It stays global-tier-only even when the
                # global tier is disabled, so LINTRO_GLOBAL_CONFIG=off really is
                # hermetic instead of demoting the file to a project config.
                logger.debug(
                    f"Upward search resolved to the global config file "
                    f"({found_path}); it is never used as a project config.",
                )
                found_path = None
            if found_path:
                project_data = _load_yaml_file(found_path)
                resolved_path = str(found_path.resolve())
                logger.debug(f"Loaded config from: {resolved_path}")

        # Fall back to pyproject.toml
        if not project_data and allow_pyproject_fallback and not global_only:
            pyproject_data, pyproject_path = _load_pyproject_fallback()
            discovered_toml_options = pyproject_data
            if pyproject_data:
                project_data = _structural_pyproject_config(pyproject_data)
                resolved_path = (
                    str(pyproject_path.resolve()) if pyproject_path else None
                )
                logger.debug(
                    "Using [tool.lintro] from pyproject.toml. "
                    "Consider migrating to .lintro-config.yaml",
                )

        # Validate each source before merging: a project mapping must not hide
        # an invalid global section by replacing it.
        for source_data in (global_data, project_data):
            for section in MAPPING_SECTIONS:
                _require_mapping_section(data=source_data, section=section)

        if validate_source_tools:
            for source_data, source_path in (
                (global_data, global_config_path),
                (project_data, resolved_path),
            ):
                try:
                    _parse_tools_config(source_data.get("tools", {}))
                except ValueError as exc:
                    raise ConfigurationError(f"{exc} ({source_path})") from exc

        # Tool names are case-insensitive, so both tiers must agree on one key per
        # tool before merging or tracking contributions.
        global_data = _with_normalized_tool_keys(global_data)
        project_data = _with_normalized_tool_keys(project_data)

        # Deep-merge: global config is the base, project config overrides per key.
        data = _deep_merge(base=global_data, override=project_data)
        # Keep omitted ``tools`` distinct from an explicitly empty mapping for
        # tool enablement and contribution tracking.
        global_tools = global_data.get("tools")
        project_tools = project_data.get("tools")
        if isinstance(global_tools, dict) and isinstance(project_tools, dict):
            data["tools"] = _merge_tools_section(
                global_tools=global_tools,
                project_tools=project_tools,
            )
            tool_enable_paths = _global_tool_enable_contributions(
                global_tools=global_tools,
                project_tools=project_tools,
            )
        else:
            tool_enable_paths = []
        config = build_config_from_dict(data, resolved_path=resolved_path)
        config._toml_options = toml_options
        config._discovered_toml_options = discovered_toml_options
        for source, source_path in (
            (global_data, global_config_path),
            (project_data, resolved_path),
        ):
            if source_path:
                for name in source.get("tools", {}):
                    paths = config._tool_sources.setdefault(name, [])
                    if source_path not in paths:
                        paths.append(source_path)
        anchor = Path.cwd() if config_path is None else None
        _load_companion_options(config, validate_source_tools, anchor)
        config._native_line_length = bool(
            resolved_path
            and Path(resolved_path).suffix != ".toml"
            and (
                anchor is not None
                or Path(resolved_path).parent == Path.cwd().resolve()
                or (config._toml_path and Path(config._toml_path) == _find_pyproject())
            ),
        )
        # Keep both values even when a project key shadows a global key.
        # Plugin validation can reject the higher tier after discovery.
        if isinstance(global_tools, dict):
            for name, block in config.tools.items():
                project = (project_tools or {}).get(name, {})
                if isinstance(project, dict):
                    block._global_options = _plugin_keys(global_tools.get(name))
                    block._plugin_options = _plugin_keys(project)
        generated = project_data.get("generated")
        if isinstance(generated, dict):
            config._generated = generated
        config.global_config_path = global_config_path
        config.global_contributed_keys = sorted(
            [
                path
                for path in _global_contributed_paths(
                    global_data=global_data,
                    project_data=project_data,
                )
                if _is_effective_contributed_path(path)
            ]
            + tool_enable_paths,
        )
        return config
    except ValueError as exc:
        raise ConfigurationError(str(exc)) from exc


def _load_companion_options(
    config: LintroConfig,
    strict: bool,
    anchor: Path | None = None,
) -> None:
    """Snapshot the resolved YAML project's companion for every consumer.

    Args:
        config: Loaded project configuration.
        strict: Raise source errors during execution; validation reports them.
        anchor: Invocation directory for automatically discovered YAML.

    Raises:
        ConfigurationError: If a companion cannot be read or has invalid tables.
    """
    if config.config_path is None:
        return
    project = Path(config.config_path)
    if project.suffix == ".toml":
        config._toml_path = str(project)
        return
    companion = _find_pyproject(anchor if anchor is not None else project.parent)
    config._toml_options = {}
    if companion is None:
        return
    config._toml_path = str(companion)
    location = str(companion)
    code = "parse_error"
    try:
        document = tomllib.loads(companion.read_text(encoding="utf-8"))
        code = "invalid_type"
        location = "tool"
        tool = _require_mapping_value(document.get("tool", {}), location)
        location = "tool.lintro"
        config._toml_options = _require_mapping_value(tool.get("lintro", {}), location)
    except (ValueError, OSError) as exc:
        message = f"{exc} ({companion})"
        config._toml_error = (code, location, message)
        if strict:
            raise ConfigurationError(message) from exc


def _require_mapping_value(value: Any, label: str) -> dict[str, Any]:
    """Validate an already-present value as a mapping.

    Args:
        value: Raw value that must be a dict, including an empty dict.
        label: Error label identifying the section or table being validated.

    Returns:
        dict[str, Any]: The validated mapping.

    Raises:
        ValueError: When the value is null or is not a dict.
    """
    if isinstance(value, dict):
        return value
    actual = "null" if value is None else type(value).__name__
    raise ValueError(f"{label} must be a mapping, got {actual}")


def _require_mapping_section(
    data: dict[str, Any],
    section: str,
) -> dict[str, Any]:
    """Return ``section`` as a mapping, or ``{}`` when the key is absent.

    YAML spells a bare section as ``enforce:`` which deserializes to ``None``.
    Only omission supplies defaults; explicit nulls and other non-mappings
    must fail before section parsing. Raises ``ValueError`` when a present
    section is not a mapping.

    Args:
        data: Normalized configuration mapping.
        section: Top-level key that must be a mapping when present.

    Returns:
        dict[str, Any]: The section mapping, or an empty mapping when
            the key is omitted.
    """
    if section not in data:
        return {}
    return _require_mapping_value(data[section], label=section)


def _baseline_value(data: dict[str, Any]) -> str | None:
    """Validate the top-level ``baseline`` path with a one-line error.

    Args:
        data: Normalized configuration mapping.

    Returns:
        The configured path, or None when the key is absent or null. YAML spells
        an empty ``baseline:`` as null, which has always meant no baseline.

    Raises:
        ValueError: When a present value is not a non-empty string.
    """
    value = data.get("baseline")
    if value is None:
        return None
    if isinstance(value, str) and value:
        return value
    actual = "an empty string" if isinstance(value, str) else type(value).__name__
    raise ValueError(f"baseline must be a non-empty file path string, got {actual}")


def build_config_from_dict(
    data: dict[str, Any],
    resolved_path: str | None = None,
) -> LintroConfig:
    """Build a ``LintroConfig`` from an already-parsed configuration mapping.

    This runs the typed section parsers (which raise ``ValueError`` on invalid
    values) against a normalized config dict. It is shared by ``load_config``
    and by the config validator so that pyproject-derived data can be checked
    with the same typed logic without round-tripping through the YAML loader.

    Args:
        data: Normalized configuration mapping (post pyproject conversion).
        resolved_path: Resolved path recorded on the returned config, if any.

    Returns:
        LintroConfig: The fully parsed configuration.
    """
    enforce_config = _parse_enforce_config(
        _require_mapping_section(data=data, section="enforce"),
    )
    execution_config = _parse_execution_config(
        _require_mapping_section(data=data, section="execution"),
    )
    defaults = _parse_defaults(
        _require_mapping_section(data=data, section="defaults"),
    )
    tools_config = _parse_tools_config(
        _require_mapping_section(data=data, section="tools"),
    )
    # Stored verbatim: parsing belongs to the AI layer (issue #724).
    ai_config = _require_mapping_section(data=data, section="ai")
    review_config = _parse_review_config(
        _require_mapping_section(data=data, section="review"),
    )
    output_config = _parse_output_config(
        _require_mapping_section(data=data, section="output"),
    )
    watch_config = _parse_watch_config(
        _require_mapping_section(data=data, section="watch"),
    )
    deps_config = _parse_deps_config(
        _require_mapping_section(data=data, section="deps"),
    )

    return LintroConfig(
        execution=execution_config,
        enforce=enforce_config,
        defaults=defaults,
        tools=tools_config,
        ai=ai_config,
        review=review_config,
        output=output_config,
        watch=watch_config,
        deps=deps_config,
        baseline=_baseline_value(data),
        config_path=resolved_path,
    )


def get_default_config() -> LintroConfig:
    """Get a default configuration with sensible defaults.

    Returns:
        LintroConfig: Default configuration.
    """
    return LintroConfig(
        enforce=EnforceConfig(
            line_length=88,
            target_python=None,
        ),
        execution=ExecutionConfig(),
    )


# Global singleton for loaded config
_loaded_config: LintroConfig | None = None


def get_config(reload: bool = False) -> LintroConfig:
    """Get the loaded configuration singleton.

    Args:
        reload: Force reload from disk.

    Returns:
        LintroConfig: Loaded configuration.
    """
    global _loaded_config

    if _loaded_config is None or reload:
        _loaded_config = load_config()

    return _loaded_config


def clear_config_cache() -> None:
    """Clear the configuration cache.

    Useful for testing or when config file has changed.
    """
    global _loaded_config
    _loaded_config = None
