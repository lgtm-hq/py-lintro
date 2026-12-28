#!/usr/bin/env python3
"""Sync npm package versions with the project version.

The npm distribution ships a meta-package (``npm/lintro``) plus three
platform packages (``npm/<platform>``). Every ``package.json`` carries a
``"version"`` field, and the meta-package additionally pins each
``@lgtm-hq/lintro-<platform>`` optional dependency to the same version. This script
keeps all of them in lock-step with the canonical project version declared
in ``lintro/__init__.py``.

The meta-package manifest also carries the oldest glibc the Linux binaries run
on (``lintro.minGlibcVersion``), which the launcher enforces. Its source in both
modes is ``GLIBC_FLOOR`` in ``scripts/build/glibc_floor.py``, the floor the
binaries are gated at (#3908).

Two modes are supported:

* Write mode (default): rewrite every manifest so its version matches the
  requested version. Used at publish time to inject the release tag.
* Check mode (``--check``): verify every manifest already matches, exiting
  non-zero on drift. Used by CI to catch un-synced manifests.

Usage:
    python scripts/ci/npm/sync_npm_version.py --version 1.2.3
    python scripts/ci/npm/sync_npm_version.py --check
"""

from __future__ import annotations

import argparse
import json
import re
import runpy
import sys
from dataclasses import dataclass
from pathlib import Path

# Repo root: this file lives at scripts/ci/npm/sync_npm_version.py.
PROJECT_ROOT = Path(__file__).resolve().parents[3]
NPM_DIR = PROJECT_ROOT / "npm"
META_PACKAGE = "lintro"
PLATFORM_PACKAGES = (
    "darwin-arm64",
    "linux-arm64",
    "linux-x64",
)

_VERSION_RE = re.compile(r'^__version__\s*=\s*["\']([^"\']+)["\']', re.MULTILINE)

GLIBC_FLOOR_SOURCE = PROJECT_ROOT / "scripts" / "build" / "glibc_floor.py"


@dataclass(frozen=True)
class VersionMismatch:
    """A manifest field that differs from its expected value.

    Attributes:
        manifest: Path to the offending ``package.json`` (repo-relative).
        field: Human-readable field name (e.g. ``"version"``).
        found: The value currently in the manifest.
        expected: The value it should hold.
    """

    manifest: str
    field: str
    found: str
    expected: str


def read_project_version() -> str:
    """Read the canonical project version from ``lintro/__init__.py``.

    Returns:
        The version string (without a leading ``v``).

    Raises:
        ValueError: If the ``__version__`` assignment cannot be found.
    """
    init_path = PROJECT_ROOT / "lintro" / "__init__.py"
    text = init_path.read_text(encoding="utf-8")
    match = _VERSION_RE.search(text)
    if match is None:
        msg = f"Could not find __version__ in {init_path}"
        raise ValueError(msg)
    return match.group(1)


def read_glibc_floor(source: Path = GLIBC_FLOOR_SOURCE) -> str:
    """Read the glibc floor the Linux binaries are built and gated at.

    Args:
        source: Path to ``glibc_floor.py``.

    Returns:
        The floor, e.g. ``"2.28"``.

    Raises:
        ValueError: If the build script has no valid ``GLIBC_FLOOR``.
    """
    floor = runpy.run_path(str(source)).get("GLIBC_FLOOR")
    if not isinstance(floor, str) or not re.fullmatch(r"[0-9]+\.[0-9]+", floor):
        msg = f"Missing or invalid GLIBC_FLOOR in {source}"
        raise ValueError(msg)
    return floor


def read_meta_version(npm_dir: Path = NPM_DIR) -> str:
    """Read the version declared by the meta-package manifest.

    Used as the source of truth for internal-consistency checks where the
    in-repo manifests carry a placeholder (``0.0.0-dev``) rather than the
    real release version.

    Args:
        npm_dir: Root ``npm/`` directory.

    Returns:
        The meta-package's ``version`` string.
    """
    data = json.loads(meta_manifest_path(npm_dir).read_text(encoding="utf-8"))
    return str(data.get("version", ""))


def meta_manifest_path(npm_dir: Path = NPM_DIR) -> Path:
    """Return the path to the meta-package manifest.

    Args:
        npm_dir: Root ``npm/`` directory.

    Returns:
        Path to ``npm/lintro/package.json``.
    """
    return npm_dir / META_PACKAGE / "package.json"


def platform_manifest_paths(npm_dir: Path = NPM_DIR) -> list[Path]:
    """Return the paths to every platform-package manifest.

    Args:
        npm_dir: Root ``npm/`` directory.

    Returns:
        A list of ``npm/<platform>/package.json`` paths.
    """
    return [npm_dir / name / "package.json" for name in PLATFORM_PACKAGES]


def all_manifest_paths(npm_dir: Path = NPM_DIR) -> list[Path]:
    """Return every npm manifest path (meta + platforms).

    Args:
        npm_dir: Root ``npm/`` directory.

    Returns:
        A list of all ``package.json`` paths.
    """
    return [meta_manifest_path(npm_dir), *platform_manifest_paths(npm_dir)]


def check_versions(version: str, *, npm_dir: Path = NPM_DIR) -> list[VersionMismatch]:
    """Check package versions and the launcher's minimum glibc version.

    Args:
        version: The expected version string.
        npm_dir: Root ``npm/`` directory.

    Returns:
        A list of mismatches; empty when every manifest is in sync.
    """
    mismatches: list[VersionMismatch] = []
    for path in all_manifest_paths(npm_dir):
        data = json.loads(path.read_text(encoding="utf-8"))
        rel = str(path.relative_to(npm_dir.parent))
        found = data.get("version", "")
        if found != version:
            mismatches.append(
                VersionMismatch(
                    manifest=rel,
                    field="version",
                    found=found,
                    expected=version,
                ),
            )
        if path == meta_manifest_path(npm_dir):
            floor = read_glibc_floor()
            current = data.get("lintro", {}).get("minGlibcVersion", "")
            if current != floor:
                mismatches.append(
                    VersionMismatch(
                        manifest=rel,
                        field="lintro.minGlibcVersion",
                        found=current,
                        expected=floor,
                    ),
                )
        opt_deps = data.get("optionalDependencies", {})
        for dep_name, dep_version in opt_deps.items():
            if dep_name.startswith("@lgtm-hq/lintro-") and dep_version != version:
                mismatches.append(
                    VersionMismatch(
                        manifest=rel,
                        field=f"optionalDependencies.{dep_name}",
                        found=dep_version,
                        expected=version,
                    ),
                )
    return mismatches


def sync_versions(version: str, *, npm_dir: Path = NPM_DIR) -> list[Path]:
    """Rewrite every manifest so its version fields equal ``version``.

    Both top-level ``version`` fields and the meta-package's
    ``@lgtm-hq/lintro-*`` optional-dependency pins are updated. Files are written
    only when their content actually changes. The meta-package also gets the
    minimum glibc version from the binary build script.

    Args:
        version: The version string to write.
        npm_dir: Root ``npm/`` directory.

    Returns:
        The list of manifest paths that were modified.
    """
    changed: list[Path] = []
    for path in all_manifest_paths(npm_dir):
        original = path.read_text(encoding="utf-8")
        data = json.loads(original)
        data["version"] = version
        if path == meta_manifest_path(npm_dir):
            data.setdefault("lintro", {})["minGlibcVersion"] = read_glibc_floor()
        opt_deps = data.get("optionalDependencies")
        if isinstance(opt_deps, dict):
            for dep_name in opt_deps:
                if dep_name.startswith("@lgtm-hq/lintro-"):
                    opt_deps[dep_name] = version
        updated = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        if updated != original:
            path.write_text(updated, encoding="utf-8")
            changed.append(path)
    return changed


# PEP 440 prerelease kind -> the SemVer prerelease identifier npm accepts. The
# project versions in PEP 440 (``0.160.3rc1``), but ``package.json`` requires
# SemVer, where a prerelease needs a hyphen and a dotted identifier
# (``0.160.3-rc.1``); npm rejects the bare form outright. The version is
# parsed with ``packaging`` so every valid PEP 440 spelling (``1.2.3RC1``,
# ``1.2.3-rc1``, ``1.2.3.RC1``, ...) maps like its canonical form instead of
# leaking into a manifest as an npm-invalid string.
_PEP440_TO_SEMVER = {"a": "alpha", "b": "beta", "rc": "rc"}

# The PEP 440 grammar (appendix B of the spec, as vendored by ``packaging``),
# inlined so this script stays stdlib-only: the publish-npm stage job runs it
# on a bare ``setup-python`` interpreter with no dependency installation.
_PEP440_VERSION = re.compile(
    r"""
    ^\s*
    v?
    (?:
        (?:(?P<epoch>[0-9]+)!)?                           # epoch
        (?P<release>[0-9]+(?:\.[0-9]+)*)                  # release segment
        (?P<pre>                                          # pre-release
            [-_\.]?
            (?P<pre_l>alpha|a|beta|b|preview|pre|c|rc)
            [-_\.]?
            (?P<pre_n>[0-9]+)?
        )?
        (?P<post>                                         # post release
            (?:-(?P<post_n1>[0-9]+))
            |
            (?:
                [-_\.]?
                (?P<post_l>post|rev|r)
                [-_\.]?
                (?P<post_n2>[0-9]+)?
            )
        )?
        (?P<dev>                                          # dev release
            [-_\.]?
            (?P<dev_l>dev)
            [-_\.]?
            (?P<dev_n>[0-9]+)?
        )?
    )
    (?:\+(?P<local>[a-z0-9]+(?:[-_\.][a-z0-9]+)*))?       # local version
    \s*$
    """,
    # ASCII: PEP 440 is ASCII-only, and Unicode case folding would let a
    # confusable such as a dotless i slip past the spelling table.
    re.VERBOSE | re.IGNORECASE | re.ASCII,
)
_PRE_SPELLINGS = {
    "a": "a",
    "alpha": "a",
    "b": "b",
    "beta": "b",
    "c": "rc",
    "rc": "rc",
    "pre": "rc",
    "preview": "rc",
}


def _normalise_version(raw: str) -> str:
    """Turn a tag-style version into the version npm manifests carry.

    Strips a leading ``v``, parses the rest as PEP 440 and rewrites a
    prerelease (``aN``/``bN``/``rcN`` in any valid spelling) to its SemVer
    form (``X.Y.Z-alpha.N`` / ``-beta.N`` / ``-rc.N``). A stable ``X.Y.Z``
    comes back canonical and unchanged.

    Args:
        raw: A version or tag (e.g. ``"v1.2.3"``, ``"v0.160.3rc1"``).

    Returns:
        The version to write into every npm manifest.

    Raises:
        ValueError: When ``raw`` is not a PEP 440 version, when its release
            segment is not exactly three parts, or when it carries a
            post-release, dev-release, local segment or epoch, none of which
            has an npm-valid form.
    """
    text = raw[1:] if raw.startswith("v") else raw
    match = _PEP440_VERSION.match(text)
    if match is None:
        msg = f"npm cannot carry a non-PEP 440 version: {raw!r}"
        raise ValueError(msg)
    if match.group("post") is not None or match.group("dev") is not None:
        msg = (
            f"npm cannot carry a PEP 440 post- or dev-release version: {raw!r}. "
            "Only stable X.Y.Z and aN/bN/rcN prereleases are publishable."
        )
        raise ValueError(msg)
    epoch = int(match.group("epoch") or 0)
    if match.group("local") is not None or epoch != 0:
        msg = (
            f"npm cannot carry a PEP 440 local version or epoch: {raw!r}. "
            "Only stable X.Y.Z and aN/bN/rcN prereleases are publishable."
        )
        raise ValueError(msg)
    release = tuple(int(part) for part in match.group("release").split("."))
    if len(release) != 3:
        msg = f"npm needs a three-part X.Y.Z release segment: {raw!r}"
        raise ValueError(msg)
    core = ".".join(str(part) for part in release)
    if match.group("pre") is None:
        return core
    kind = _PRE_SPELLINGS[match.group("pre_l").lower()]
    # PEP 440: an implicit pre-release number (``1.2.3rc``) means 0.
    number = int(match.group("pre_n") or 0)
    return f"{core}-{_PEP440_TO_SEMVER[kind]}.{number}"


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: Optional argument vector (defaults to ``sys.argv``).

    Returns:
        Process exit code (0 on success, 1 on drift/failure).
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--version",
        default=None,
        help=(
            "Version to sync to (with or without a leading 'v'). "
            "Defaults to lintro/__init__.py."
        ),
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help=(
            "Verify manifests are in sync instead of writing them. Without "
            "--version this checks internal consistency (all manifests agree "
            "with the meta-package); with --version it checks against that "
            "value (publish-time guard)."
        ),
    )
    args = parser.parse_args(argv)

    try:
        return _run(args)
    except ValueError as exc:
        print(f"sync_npm_version.py: {exc}", file=sys.stderr)
        return 1


def _run(args: argparse.Namespace) -> int:
    """Execute the parsed command.

    Args:
        args: Parsed CLI arguments.

    Returns:
        Process exit code (0 on success, 1 on drift).
    """
    if args.check:
        # In-repo manifests carry a placeholder version, so default checks use
        # the meta-package as the source of truth rather than pyproject.
        version = (
            _normalise_version(args.version) if args.version else read_meta_version()
        )
        mismatches = check_versions(version)
        if mismatches:
            print("npm manifests out of sync:")
            for mm in mismatches:
                print(
                    f"  {mm.manifest}: {mm.field} = {mm.found!r} "
                    f"(expected {mm.expected!r})",
                )
            print("Update the listed fields to their expected values.")
            return 1
        print(f"All npm manifests are in sync at version {version}.")
        return 0

    version = _normalise_version(args.version or read_project_version())
    changed = sync_versions(version)
    if changed:
        print(f"Synced {len(changed)} npm manifest(s) to version {version}:")
        for path in changed:
            print(f"  {path.relative_to(PROJECT_ROOT)}")
    else:
        print(f"npm manifests already at version {version}; nothing to do.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
