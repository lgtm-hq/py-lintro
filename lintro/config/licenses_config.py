"""Configuration models for dependency license compliance checking.

The configuration is intentionally self-contained (loaded independently from
``.lintro-config.yaml`` or ``[tool.lintro.licenses]`` in ``pyproject.toml``)
so the licenses feature does not couple to the main tiered config while other
work is in flight. A future change can fold this into a shared deps-policy
module (see issue #481).
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from lintro.exceptions.errors import ConfigurationError
from lintro.utils.path_utils import find_file_upward

_YAML_FILENAMES = [
    ".lintro-config.yaml",
    ".lintro-config.yml",
    "lintro-config.yaml",
    "lintro-config.yml",
]

PolicyPreset = Literal["permissive", "copyleft-ok", "strict", "custom"]
UnknownPolicy = Literal["allow", "warn", "deny"]


class PackageException(BaseModel):
    """Per-package override for the license policy.

    Attributes:
        model_config: Pydantic model configuration.
        package: Distribution/package name the exception applies to.
        reason: Justification recorded for the audit trail.
        allowed: Force the package to be allowed regardless of its license.
        treat_as: Treat the package as if it declared this SPDX identifier.
    """

    model_config = ConfigDict(extra="forbid")

    package: str
    reason: str = ""
    allowed: bool = True
    treat_as: str | None = None


class LicensesConfig(BaseModel):
    """Policy configuration for dependency license compliance.

    Attributes:
        model_config: Pydantic model configuration.
        policy: Named preset controlling default allow/deny behavior.
        allowed: Additional SPDX identifiers to explicitly allow.
        denied: Additional SPDX identifiers to explicitly deny.
        unknown_policy: How to treat packages with an undeterminable license.
        exceptions: Per-package overrides.
        ignore_dev_dependencies: Skip development/test-only dependencies.
    """

    model_config = ConfigDict(extra="forbid")

    policy: PolicyPreset = "permissive"
    allowed: list[str] = Field(default_factory=list)
    denied: list[str] = Field(default_factory=list)
    unknown_policy: UnknownPolicy = "warn"
    exceptions: list[PackageException] = Field(default_factory=list)
    ignore_dev_dependencies: bool = True

    def exception_for(self, package_name: str) -> PackageException | None:
        """Return the exception matching a package name, if any.

        Matching is case-insensitive and normalizes underscores/hyphens so
        ``some_pkg`` and ``some-pkg`` are treated as equal.

        Args:
            package_name: Name of the package to look up.

        Returns:
            PackageException | None: The matching exception, or None.
        """
        key = _canonical_name(package_name)
        for exc in self.exceptions:
            if _canonical_name(exc.package) == key:
                return exc
        return None


def _canonical_name(name: str) -> str:
    """Normalize a package name for comparison.

    Args:
        name: Raw package name.

    Returns:
        str: Lower-cased name with underscores normalized to hyphens.
    """
    return name.strip().lower().replace("_", "-")


def _load_named_yaml_section(
    path: Path,
    section_name: str,
) -> dict[str, Any] | None:
    """Load a named top-level mapping from a YAML config file.

    Args:
        path: YAML file to read.
        section_name: Top-level key to return.

    Returns:
        dict[str, Any] | None: The named section, or None if PyYAML is
            missing or the key is absent.

    Raises:
        ConfigurationError: If the file cannot be read or parsed, or the document
            or a present section is not a mapping. Parsing includes constructor
            failures and excessive nesting.
    """
    try:
        import yaml

        from lintro.utils.yaml_loader import safe_load
    except ImportError:
        return None

    try:
        data = safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError) as exc:
        raise ConfigurationError(
            f"Failed to read YAML config at {path}: {exc}",
        ) from exc
    except (yaml.YAMLError, ValueError, RecursionError) as exc:
        raise ConfigurationError(
            f"Failed to parse YAML config at {path}: {exc}",
        ) from exc
    if not isinstance(data, dict):
        actual = "null" if data is None else type(data).__name__
        raise ConfigurationError(
            f"Config document {path} must be a mapping, got {actual}",
        )
    if section_name not in data:
        return None
    section = data[section_name]
    if not isinstance(section, dict):
        actual = "null" if section is None else type(section).__name__
        raise ConfigurationError(
            f"{section_name} in {path} must be a mapping, got {actual}",
        )
    return section


def _load_yaml_section(start_dir: Path) -> dict[str, Any] | None:
    """Load the ``licenses`` section from a project ``.lintro-config.yaml``.

    The home dotfile and the active global file are never treated as a
    project config; :func:`load_licenses_config` loads those as the base
    tier separately.

    Helper readers propagate ``ConfigurationError`` for unreadable, malformed,
    excessively nested or non-mapping YAML, and ``FileNotFoundError`` for an
    invalid explicit global config path.

    Args:
        start_dir: Directory to begin the upward search from.

    Returns:
        dict[str, Any] | None: The raw licenses section, or None if absent.
    """
    config_path = find_file_upward(start_dir.resolve(), _YAML_FILENAMES)
    if config_path is None:
        return None

    from lintro.config.config_loader import _exclude_global_file_when_tier_disabled

    if _exclude_global_file_when_tier_disabled(candidate=config_path):
        return None

    return _load_named_yaml_section(path=config_path, section_name="licenses")


def _load_pyproject_section(start_dir: Path) -> dict[str, Any] | None:
    """Load ``[tool.lintro.licenses]`` from ``pyproject.toml``.

    File I/O errors propagate to the caller. Parsing failures (including excessive
    nesting) and decoding errors become path-attributed ``ConfigurationError``
    exceptions with the original cause.

    Args:
        start_dir: Directory to begin the upward search from.

    Returns:
        dict[str, Any] | None: The raw licenses section, or None if absent.

    Raises:
        ConfigurationError: If the file cannot be decoded or parsed (including
            excessive nesting), or a present table on the license path is not a
            mapping.
    """
    pyproject = find_file_upward(start_dir.resolve(), ["pyproject.toml"])
    if pyproject is None:
        return None

    try:
        section = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except UnicodeError as exc:
        raise ConfigurationError(
            f"Failed to read TOML config at {pyproject}: {exc}",
        ) from exc
    except (tomllib.TOMLDecodeError, RecursionError) as exc:
        raise ConfigurationError(
            f"Failed to parse TOML config at {pyproject}: {exc}",
        ) from exc
    table_path: list[str] = []
    for key in ("tool", "lintro", "licenses"):
        table_path.append(key)
        if key not in section:
            return None
        value = section[key]
        if not isinstance(value, dict):
            raise ConfigurationError(
                f"{'.'.join(table_path)} in {pyproject} must be a mapping, "
                f"got {type(value).__name__}",
            )
        section = value
    return section


def load_licenses_config(start_dir: Path | None = None) -> LicensesConfig:
    """Load the license policy configuration.

    Resolution matches :func:`lintro.config.config_loader.load_config`: the
    user-level global file is the base tier, then a non-global project
    ``.lintro-config.yaml`` ``licenses:`` section overlays it. When project
    YAML supplies no license settings, ``[tool.lintro.licenses]`` in
    ``pyproject.toml`` is the project overlay. Falls back to permissive defaults
    when neither tier supplies a section.

    YAML read/parse failures (including constructor errors and excessive nesting),
    TOML parse/decode failures, non-mapping documents, and present non-mapping
    license sections propagate as ``ConfigurationError`` before merging.
    Invalid explicit global paths propagate ``FileNotFoundError``; TOML I/O
    errors propagate ``OSError``. Invalid policy fields propagate Pydantic
    ``ValidationError`` (a ``ValueError``). The CLI renders these failures on
    stderr and exits with status 1.

    Args:
        start_dir: Directory to search from. Defaults to the current directory.

    Returns:
        LicensesConfig: The resolved configuration.
    """
    from lintro.config.config_loader import (
        _deep_merge,
        _find_global_config_file,
    )

    base = Path(start_dir) if start_dir else Path.cwd()
    global_section: dict[str, Any] = {}
    global_file = _find_global_config_file()
    if global_file is not None:
        loaded = _load_named_yaml_section(
            path=global_file,
            section_name="licenses",
        )
        if loaded is not None:
            global_section = loaded

    project_section = _load_yaml_section(base) or _load_pyproject_section(base) or {}
    if not global_section and not project_section:
        return LicensesConfig()
    merged = _deep_merge(base=global_section, override=project_section)
    return LicensesConfig.model_validate(merged)
