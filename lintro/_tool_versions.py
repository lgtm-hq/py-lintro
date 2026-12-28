r"""Tool version requirements for lintro.

Version sources (in priority order):
    1. ``lintro/tools/manifest.json`` — authoritative when present.
    2. ``lintro/_generated_versions.py`` — npm and pypi tool versions,
       written by ``scripts/ci/generate-tool-versions.py`` from the canonical
       ``package.json``, ``pyproject.toml``, and ``requirements-semgrep.txt``
       sources.
    3. ``TOOL_VERSIONS`` below — tools installed as standalone executables by
       ``install-tools.sh`` (binaries, cargo, rustup, and the one pypi
       distribution that cannot share lintro's resolution, checkov), mostly
       updated by Renovate via custom regex managers. See "Adding a new tool"
       for the entries that deliberately have none.

Single-source-of-truth structure:

    package.json / pyproject.toml / requirements-semgrep.txt
                                    <- canonical (Renovate writes here)
              |
              v
    scripts/ci/generate-tool-versions.py
              |
              v
    lintro/_generated_versions.py   <- generated, committed, ships in wheel
              |
              v
    lintro/_tool_versions.py        <- this module (re-exports + helpers)

The generator is the only writer of ``_generated_versions.py``. Runtime
consumers read from it directly; there is no overlay onto ``package.json`` /
``pyproject.toml`` at runtime, so a stale generated module fails CI's
``--check`` gate the same way it would fail locally.

Adding a new tool:
    - npm or pypi: add a ToolName, edit ``lintro/_tool_packages.py``, pin in
      package.json or pyproject.toml, run the generator.
    - Other (binary/cargo/rustup): add to ``TOOL_VERSIONS`` below and add a
      Renovate ``customManager`` entry. ``binary`` here means "a self-contained
      executable that lands on PATH via ``install-tools.sh``", whatever
      ecosystem ships it — cppcheck arrives from apt and checkov from
      ``uv tool install``. What the type excludes is a package that shares
      lintro's own resolution; those are the npm/pypi seeds above. Two kinds of
      entry are deliberately unmanaged, so do not add managers for them:
        - rustfmt and clippy, bundled with ``ToolName.RUSTC`` — bump their
          records only alongside rustc (#2205).
        - cppcheck, installed from Debian's package because upstream ships no
          portable binary — its pin tracks the base image's distro release,
          and the manifest-vs-image gate requires equality, so an upstream
          tag apt cannot supply would fail CI permanently.

For shell scripts:
    python3 -c "from lintro._tool_versions import get_tool_version; \\
print(get_tool_version('toolname'))"
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path

from lintro._generated_versions import NPM_VERSIONS, PYPI_VERSIONS
from lintro._tool_packages import NPM_PACKAGE_OWNERS, PYPI_PACKAGE_OWNERS
from lintro.enums.tool_name import ToolName, normalize_tool_name

# Use stdlib logging to avoid external dependencies (this module must be
# importable in Docker build context before lintro dependencies are installed)
_logger = logging.getLogger(__name__)

# Manifest path (preferred source of truth for tool versions)
_MANIFEST_PATH = Path(__file__).parent / "tools" / "manifest.json"

# External tools installed as standalone executables by install-tools.sh —
# updated by Renovate via custom regex managers, except rustfmt/clippy which
# record what the rustc toolchain ships (bump only alongside ToolName.RUSTC;
# see #2205). Mostly non-npm/non-pypi, but checkov is here too: it is a pypi
# distribution that cannot share lintro's resolution, so it is installed into
# its own venv rather than seeded in ``_tool_packages.py``. Tools that *do*
# share the resolution live in ``_tool_packages.py`` (seeds) and
# ``_generated_versions.py`` (versions).
TOOL_VERSIONS: dict[ToolName | str, str] = {
    ToolName.ACTIONLINT: "1.7.12",
    ToolName.BUF: "1.76.0",
    ToolName.CARGO_AUDIT: "0.23.0",
    ToolName.CARGO_DENY: "0.22.3",
    # checkov is a pypi distribution but deliberately not a pypi *seed*: it
    # requires ``packaging>=23,<24`` while lintro requires ``packaging>=25``,
    # so a pyproject pin makes ``uv lock`` unsatisfiable, and a
    # requirements-file pin would publish checkov's transitive tree into this
    # repo's own osv-scanner dogfood. install-tools.sh installs this exact pin
    # with ``uv tool install`` into an isolated venv instead. Renovate tracks
    # it against the pypi datasource (see renovate.json).
    ToolName.CHECKOV: "3.4.15",
    # Bundled with the rustc toolchain — bump only alongside rustc (#2205).
    # Recorded as clippy reads itself: ``cargo clippy --version`` prints
    # ``clippy 0.1.<minor>`` with no patch level, which parses as
    # ``1.<minor>.0``. Pinning rustc's patch here (1.98.1) made the runtime
    # minimum unreachable, so clippy skipped inside the image (#3282). The
    # toolchain install takes max(rustc, clippy), so it still installs RUSTC.
    ToolName.CLIPPY: "1.100.0",
    # cppcheck ships no portable single binary, so both the tools image and the
    # app-image install-tools.sh bridge install Debian's package. This pin
    # therefore tracks the version in the python base image's Debian release
    # (trixie ships 2.17.1), not upstream's latest tag: the manifest-vs-image
    # gate requires the installed version to equal this one, so a pin apt
    # cannot supply can never pass. Bump it only when the base image moves to a
    # new Debian release. Deliberately NOT Renovate-managed (see the exclusion
    # test in tests/unit/test_workflow_wiring.py); the supported floor stays
    # the lower ``min_version`` in manifest.src.json.
    ToolName.CPPCHECK: "2.17.1",
    ToolName.DOTENV_LINTER: "4.0.0",
    ToolName.GITLEAKS: "8.30.1",
    ToolName.GOLANGCI_LINT: "2.16.0",
    ToolName.HADOLINT: "2.16.1",
    ToolName.OSV_SCANNER: "2.8.1",
    ToolName.RUSTC: "1.100.1",
    # Bundled with the rustc toolchain — bump only alongside rustc (#2205).
    ToolName.RUSTFMT: "1.11.0",
    ToolName.SHELLCHECK: "0.12.0",
    ToolName.SHFMT: "3.15.0",
    ToolName.TAPLO: "0.10.0",
    ToolName.TRIVY: "0.77.0",
    ToolName.TRUFFLEHOG: "3.100.2",
    ToolName.TYPOS: "1.53.0",
    ToolName.VALE: "3.32.0",
}

_NPM_PACKAGE_TO_TOOL: dict[str, ToolName] = {
    pkg: tool for pkg, tool in NPM_PACKAGE_OWNERS.items() if tool is not None
}

_PYPI_PACKAGE_TO_TOOL: dict[str, ToolName] = {
    pkg: tool for pkg, tool in PYPI_PACKAGE_OWNERS.items() if tool is not None
}

_TOOL_TO_NPM_PACKAGE: dict[ToolName, str] = {
    v: k for k, v in _NPM_PACKAGE_TO_TOOL.items()
}

_NPM_VERSIONS_BY_TOOL: dict[ToolName, str] = {
    tool: NPM_VERSIONS[pkg] for pkg, tool in _NPM_PACKAGE_TO_TOOL.items()
}

_PYPI_VERSIONS_BY_TOOL: dict[ToolName, str] = {
    tool: PYPI_VERSIONS[pkg] for pkg, tool in _PYPI_PACKAGE_TO_TOOL.items()
}

_COMPANION_NPM_PACKAGES: dict[str, str] = {
    pkg: NPM_VERSIONS[pkg] for pkg, tool in NPM_PACKAGE_OWNERS.items() if tool is None
}


@lru_cache(maxsize=1)
def _load_manifest_versions() -> tuple[
    dict[ToolName, str],
    dict[ToolName, str],
    dict[str, ToolName],
]:
    """Load tool versions from the manifest, if present.

    Returns:
        Tuple of:
        - versions: mapping of ToolName -> recommended version string
        - min_versions: mapping of ToolName -> minimum compatible version
        - npm_map: mapping of npm package name -> ToolName
    """
    if not _MANIFEST_PATH.exists():
        return {}, {}, {}

    try:
        data = json.loads(_MANIFEST_PATH.read_text())
    except (json.JSONDecodeError, OSError) as exc:
        _logger.debug("Failed to read manifest: %s", exc)
        return {}, {}, {}

    tools = data.get("tools", [])
    if not isinstance(tools, list):
        return {}, {}, {}

    versions: dict[ToolName, str] = {}
    min_versions: dict[ToolName, str] = {}
    npm_map: dict[str, ToolName] = {}
    for entry in tools:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        version = entry.get("version")
        if not name or not version:
            continue
        try:
            tool_name = normalize_tool_name(str(name))
        except ValueError:
            continue
        version_str = str(version)
        versions[tool_name] = version_str
        raw_min = entry.get("min_version")
        min_versions[tool_name] = str(raw_min) if raw_min else version_str
        install = entry.get("install", {})
        if isinstance(install, dict) and install.get("type") == "npm":
            package = install.get("package")
            if package:
                npm_map[str(package)] = tool_name

    return versions, min_versions, npm_map


def get_tool_version(tool_name: ToolName | str) -> str | None:
    """Get the expected version for an external tool.

    Args:
        tool_name: Name of the tool (ToolName enum or string).
            Also accepts npm package names like "typescript" for "tsc",
            or companion npm packages like "@astrojs/check".

    Returns:
        Version string if found, None otherwise.
    """
    manifest_versions, _manifest_min, manifest_npm_map = _load_manifest_versions()

    # Store original string for companion npm-package lookup
    original_name = tool_name if isinstance(tool_name, str) else None

    # Convert string to ToolName if it's a known alias
    if isinstance(tool_name, str):
        if tool_name in manifest_npm_map:
            tool_name = manifest_npm_map[tool_name]
        elif tool_name in _NPM_PACKAGE_TO_TOOL:
            tool_name = _NPM_PACKAGE_TO_TOOL[tool_name]
        elif tool_name in _PYPI_PACKAGE_TO_TOOL:
            tool_name = _PYPI_PACKAGE_TO_TOOL[tool_name]
        else:
            try:
                tool_name = normalize_tool_name(tool_name)
            except ValueError:
                # Not a known tool - try looking up as a companion npm package
                if original_name:
                    return _get_npm_package_version(original_name)
                return None

    # Manifest is authoritative when present
    if tool_name in manifest_versions:
        return manifest_versions[tool_name]

    # npm- and pypi-managed tools (generated from package.json/pyproject.toml)
    if tool_name in _NPM_VERSIONS_BY_TOOL:
        return _NPM_VERSIONS_BY_TOOL[tool_name]
    if tool_name in _PYPI_VERSIONS_BY_TOOL:
        return _PYPI_VERSIONS_BY_TOOL[tool_name]

    # Other tools (binaries, cargo, rustup)
    return TOOL_VERSIONS.get(tool_name)


def _get_npm_package_version(package_name: str) -> str | None:
    """Get the version for a raw npm package by name.

    Used for companion packages (e.g. ``@astrojs/check``) that are needed for
    installation but aren't mapped to a ToolName.

    Args:
        package_name: The npm package name (e.g. ``@astrojs/check``).

    Returns:
        Version string if the package is a known companion, else None.
    """
    return _COMPANION_NPM_PACKAGES.get(package_name)


def get_min_version(tool_name: ToolName) -> str:
    """Get the minimum compatible version for an external tool.

    Use this in tool definitions for the ``min_version`` field. Falls back to
    recommended ``version`` when ``min_version`` is not set in manifest.json.

    Args:
        tool_name: ToolName enum member.

    Returns:
        Minimum compatible version string.

    Raises:
        KeyError: If the tool is not registered.
    """
    _versions, min_versions, _ = _load_manifest_versions()
    if tool_name in min_versions:
        return min_versions[tool_name]
    version = get_tool_version(tool_name)
    if version is None:
        raise KeyError(
            f"Tool '{tool_name}' not found. "
            f"Add it to TOOL_VERSIONS, or to lintro/_tool_packages.py with a "
            f"matching pin in package.json/pyproject.toml.",
        )
    return version


def get_recommended_version(tool_name: ToolName | str) -> str | None:
    """Get the recommended/tested version for a tool (manifest ``version`` field)."""
    return get_tool_version(tool_name)


def get_all_expected_versions() -> dict[ToolName | str, str]:
    """Get all expected external tool versions.

    Combines, in priority order, ``TOOL_VERSIONS`` (binary/cargo/rustup),
    generated npm/pypi tool versions, and manifest overrides.

    Returns:
        Dictionary mapping tool names to version strings.
    """
    manifest_versions, manifest_min, _ = _load_manifest_versions()

    return {
        tool_name: version
        for source in (
            TOOL_VERSIONS,
            _NPM_VERSIONS_BY_TOOL,
            _PYPI_VERSIONS_BY_TOOL,
            manifest_versions,
        )
        for tool_name, version in source.items()
    }


def get_all_minimum_versions() -> dict[ToolName | str, str]:
    """Get minimum compatible versions for all external tools."""
    manifest_versions, manifest_min, _ = _load_manifest_versions()
    combined: dict[ToolName | str, str] = {}
    for source in (
        TOOL_VERSIONS,
        _NPM_VERSIONS_BY_TOOL,
        _PYPI_VERSIONS_BY_TOOL,
        manifest_versions,
    ):
        for tool_name, version in source.items():
            if isinstance(tool_name, ToolName):
                combined[tool_name] = manifest_min.get(tool_name, version)
            else:
                combined[tool_name] = version
    for tool_name, min_ver in manifest_min.items():
        combined[tool_name] = min_ver
    return combined


def is_npm_managed(tool_name: ToolName) -> bool:
    """Check if a tool's version is managed via npm/package.json.

    Args:
        tool_name: ToolName enum member.

    Returns:
        True if the tool version comes from package.json, False otherwise.
    """
    _, _, manifest_npm_map = _load_manifest_versions()
    if manifest_npm_map:
        return tool_name in manifest_npm_map.values()
    return tool_name in _TOOL_TO_NPM_PACKAGE
