"""Read an npm tool's version from its own ``package.json`` (#3758).

Some npm tools print another package's version from ``--version``:
``vue-tsc --version`` delegates to TypeScript and prints TypeScript's
release, so a vue-tsc below lintro's minimum reads as healthy. A manifest
entry with ``"version_source": "npm-package-json"`` is therefore never asked
for its version. Every version check reads the ``package.json`` of the
package the resolved executable belongs to instead, through
:func:`resolve_npm_package_version`.

The resolver never runs the executable or a shim. An executable that is a
symlink, or a text shim (pnpm shell scripts, Windows ``.cmd``/``.ps1``) whose
active lines name an entry point, is followed to that entry point strictly:
the package that owns it must be the expected one, or no version is read.
Only an opaque launcher (Bun's compiled ``.exe``), which names no entry point
this module can read, falls back to the sibling layouts package managers
leave beside it. A ``package.json`` counts only when its ``name`` is the
expected package and its ``version`` is a complete npm semver; anything else
returns None, which callers report as an unreadable version, never as a pass.

This module imports only the standard library: ``scripts/ci/
verify-manifest-tools.py`` loads it by file path inside images whose own
lintro predates it.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Protocol

#: ``version_source`` value naming this resolver in ``manifest.src.json``.
NPM_PACKAGE_JSON_SOURCE = "npm-package-json"

#: Every ``version_source`` value lintro understands.
VERSION_SOURCES = frozenset({NPM_PACKAGE_JSON_SOURCE})

#: Registry runners fetch a package rather than run an installed one; their
#: presence says nothing about an install, so no version is read for them.
_REGISTRY_RUNNERS = frozenset({"bunx", "npx", "bunx.exe", "npx.cmd"})

#: Directories climbed from an entry point before giving up. A package's
#: executable sits a few levels below its root (``bin/x.js``,
#: ``dist/cli/x.js``); the climb also stops at the enclosing
#: ``node_modules`` directory.
_MAX_ANCESTOR_STEPS = 8

#: Largest shim read for an entry point. Package-manager shims are a few
#: hundred bytes; a larger file is a compiled launcher or the entry itself.
_MAX_SHIM_BYTES = 64 * 1024

#: A quoted script path in a shim, e.g. ``"$basedir/../vue-tsc/bin/x.js"``
#: (pnpm, npm ``.ps1``) or ``"%dp0%\\..\\vue-tsc\\bin\\x.js"`` (npm ``.cmd``).
_QUOTED_SCRIPT = re.compile(r"""["']([^"'\r\n]+?\.[cm]?js)["']""")

#: Spellings shims use for their own directory.
_SHIM_DIR_TOKENS = ("${basedir}", "$basedir", "%~dp0", "%dp0%")

#: A shim line that is a comment in sh/PowerShell (``#``) or cmd (``REM``,
#: ``::``); a path quoted there is never launched.
_SHIM_COMMENT = re.compile(r"^\s*(?:#|::|@?rem(?:\s|$))", re.IGNORECASE)

#: A complete npm semver (semver 2.0.0): ``MAJOR.MINOR.PATCH`` with optional
#: pre-release and build identifiers. ``999``, ``3.4.1+`` and ``v3.4.1`` are
#: not versions npm publishes, so they are not read as one.
_SEMVER = re.compile(
    r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
    r"(?:-(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?",
)


class _ManifestEntry(Protocol):
    """The manifest fields :func:`package_json_source` reads."""

    @property
    def name(self) -> str:
        """Canonical tool name."""

    @property
    def install_package(self) -> str | None:
        """Npm package name."""

    @property
    def version_source(self) -> str | None:
        """Declared version source, if any."""


def package_json_source(tool: _ManifestEntry) -> str | None:
    """Name the package whose ``package.json`` holds a tool's version.

    Args:
        tool: Manifest entry.

    Returns:
        The npm package name when the entry declares
        ``"version_source": "npm-package-json"``, otherwise None (the tool's
        version comes from its ``version_command`` output).
    """
    if tool.version_source != NPM_PACKAGE_JSON_SOURCE:
        return None
    return tool.install_package or tool.name


def locate_executable(
    command: Sequence[str],
    *,
    which: Callable[[str], str | None] = shutil.which,
) -> str | None:
    """Find the executable a resolved command names, without running it.

    Args:
        command: Resolved command argv; only ``argv[0]`` is used.
        which: PATH lookup for a bare command name.

    Returns:
        The executable's path, or None for an empty command, a registry
        runner (``bunx``/``npx``), or a name that is not installed.
    """
    if not command:
        return None
    argv0 = command[0]
    if Path(argv0).name.lower() in _REGISTRY_RUNNERS:
        return None
    if any(sep and sep in argv0 for sep in (os.sep, os.altsep, "/")):
        return argv0 if Path(argv0).exists() else None
    return which(argv0)


def package_json_version(
    tool: _ManifestEntry,
    command: Sequence[str],
    *,
    which: Callable[[str], str | None] = shutil.which,
) -> str | None:
    """Read a ``npm-package-json`` tool's version for a resolved command.

    Args:
        tool: Manifest entry declaring ``"version_source": "npm-package-json"``.
        command: Resolved command argv; only ``argv[0]`` is located.
        which: PATH lookup for a bare command name.

    Returns:
        The version, or None when the entry declares no package source, the
        executable is not installed, or its metadata cannot be read.
    """
    package = package_json_source(tool)
    if package is None:
        return None
    executable = locate_executable(command, which=which)
    if executable is None:
        return None
    return resolve_npm_package_version(executable, package)


def resolve_npm_package_json(
    executable: str | os.PathLike[str],
    package_name: str,
) -> Path | None:
    """Find the ``package.json`` of the package an executable belongs to.

    Args:
        executable: Path to the installed executable, symlink or shim.
        package_name: npm package the executable must belong to.

    Returns:
        The package's ``package.json``, or None when it cannot be found, the
        executable belongs to another package, or the file is unreadable.
    """
    launcher = Path(executable).absolute()
    try:
        target = launcher.resolve(strict=True)
        unlinked = launcher.parent.resolve(strict=True) / launcher.name
    except (OSError, RuntimeError):
        return None
    if target != unlinked:
        # A symlink names its entry point: only the package owning it counts.
        return _owning_manifest(target.parent, package_name)
    entry = _shim_entry_point(target)
    if entry is not None:
        # A text shim names its entry point the same way; a sibling install
        # is never borrowed when that package's metadata is gone, and a shim
        # whose entry point is gone cannot run at all.
        try:
            launched = entry.resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        return _owning_manifest(launched.parent, package_name)
    found, foreign = _climb(target.parent, package_name)
    if found is not None or foreign:
        return found
    # An opaque launcher (Bun's .exe) names no entry point lintro can read.
    for candidate in _sibling_layouts(launcher, target, package_name):
        if _manifest_name(candidate) == package_name:
            return candidate
    return None


def resolve_npm_package_version(
    executable: str | os.PathLike[str],
    package_name: str = "vue-tsc",
) -> str | None:
    """Read an npm tool's version from its own ``package.json``.

    Args:
        executable: Path to the installed executable, symlink or shim.
        package_name: npm package the executable must belong to.

    Returns:
        The package's ``version``, or None when no matching ``package.json``
        is found or its ``version`` is not a complete npm semver.
    """
    manifest = resolve_npm_package_json(executable, package_name)
    if manifest is None:
        return None
    version = _read_manifest(manifest).get("version")
    if not isinstance(version, str) or not _SEMVER.fullmatch(version):
        return None
    return version


def package_json_stamp(
    executable: str | os.PathLike[str],
    package_name: str,
) -> str:
    """Fingerprint the ``package.json`` a version is read from.

    The snapshot cache keys on the executable's path and mtime, which an
    in-place upgrade behind a shim or a symlink can leave unchanged, so a
    cached version is also tied to this fingerprint.

    Args:
        executable: Path to the installed executable.
        package_name: npm package the executable must belong to.

    Returns:
        ``path|inode|size|mtime_ns|ctime_ns`` of the resolved
        ``package.json``, or an empty string when none is found.
    """
    manifest = resolve_npm_package_json(executable, package_name)
    if manifest is None:
        return ""
    try:
        stat = manifest.stat()
    except OSError:
        return ""
    return "|".join(
        str(part)
        for part in (
            manifest,
            stat.st_ino,
            stat.st_size,
            stat.st_mtime_ns,
            stat.st_ctime_ns,
        )
    )


def _climb(start: Path, package_name: str) -> tuple[Path | None, bool]:
    """Walk up from *start* to the first ``package.json`` that names a package.

    Args:
        start: Directory holding the entry point.
        package_name: Expected package name.

    Returns:
        ``(manifest, False)`` when the owning package is *package_name*;
        ``(None, True)`` when it is another installed package (one under a
        ``node_modules`` directory), so the executable is not the expected
        tool; ``(None, False)`` when no owner is found before
        ``node_modules``, the filesystem root or the step limit, or the
        nearest ``package.json`` is a project's own, which says nothing
        about a launcher that merely sits inside that project.
    """
    directory = start
    for _ in range(_MAX_ANCESTOR_STEPS):
        if directory.name == "node_modules":
            break
        name = _manifest_name(directory / "package.json")
        if name == package_name:
            return directory / "package.json", False
        if name is not None:
            return None, "node_modules" in directory.parts
        if directory.parent == directory:
            break
        directory = directory.parent
    return None, False


def _owning_manifest(start: Path, package_name: str) -> Path | None:
    """Return the ``package.json`` of the package owning an entry point.

    Args:
        start: Directory holding the entry point.
        package_name: Expected package name.

    Returns:
        The manifest when the nearest named ``package.json`` at or above
        *start*, before ``node_modules``, is *package_name*'s; None when it
        names another package or there is none.
    """
    directory = start
    for _ in range(_MAX_ANCESTOR_STEPS):
        if directory.name == "node_modules":
            return None
        name = _manifest_name(directory / "package.json")
        if name is not None:
            return directory / "package.json" if name == package_name else None
        if directory.parent == directory:
            return None
        directory = directory.parent
    return None


def _manifest_name(path: Path) -> str | None:
    """Return the ``name`` a ``package.json`` declares.

    Args:
        path: Candidate ``package.json``.

    Returns:
        The name, or None when the file is missing, unreadable or nameless
        (a nested ``{"type": "module"}`` marker has no name).
    """
    name = _read_manifest(path).get("name")
    return name if isinstance(name, str) and name else None


def _read_manifest(path: Path) -> dict[str, object]:
    """Parse a ``package.json`` file.

    Args:
        path: File to read.

    Returns:
        Its top-level object, or an empty dict when it cannot be read.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _shim_entry_point(shim: Path) -> Path | None:
    """Return the script a text shim launches, without running it.

    Args:
        shim: Resolved executable.

    Returns:
        The first absolute entry-point path an active (non-comment) line of
        the shim names, or None for a binary or unreadable file, or a shim
        naming no entry point lintro can place.
    """
    try:
        with shim.open("rb") as handle:
            raw = handle.read(_MAX_SHIM_BYTES + 1)
    except OSError:
        return None
    if len(raw) > _MAX_SHIM_BYTES or b"\0" in raw:
        return None
    for line in raw.decode("utf-8", errors="replace").splitlines():
        if _SHIM_COMMENT.match(line):
            continue
        for match in _QUOTED_SCRIPT.finditer(line):
            entry = _expand_shim_path(match.group(1), shim.parent)
            if entry is not None:
                return entry
    return None


def _expand_shim_path(spelled: str, shim_dir: Path) -> Path | None:
    """Turn a path written in a shim into an absolute path.

    Args:
        spelled: Path as the shim writes it.
        shim_dir: Directory holding the shim.

    Returns:
        The absolute path, or None when it depends on a variable other than
        the shim's own directory.
    """
    for token in _SHIM_DIR_TOKENS:
        if spelled.startswith(token):
            rest = spelled[len(token) :].lstrip("/\\")
            parts = [part for part in re.split(r"[/\\]", rest) if part]
            return Path(os.path.normpath(shim_dir.joinpath(*parts)))
    if "$" in spelled or "%" in spelled:
        return None
    path = Path(spelled)
    return path if path.is_absolute() else None


def _sibling_layouts(
    executable: Path,
    target: Path,
    package_name: str,
) -> Iterator[Path]:
    """Yield ``package.json`` paths package managers place beside a launcher.

    Used only for an opaque launcher: a compiled one (Bun's ``.exe``) names
    its package in a form this module does not parse, so the known install
    layouts are checked instead. A symlink or text shim is never matched
    this way.

    Args:
        executable: The executable as found, before symlinks are followed.
        target: The executable with symlinks followed.
        package_name: Package whose ``package.json`` is wanted.

    Yields:
        Path: Each candidate ``package.json`` path, nearest first.
    """
    package = Path(*package_name.split("/"))
    for launcher_dir in dict.fromkeys((executable.absolute().parent, target.parent)):
        # npm global on Windows: <prefix>/vue-tsc.cmd + <prefix>/node_modules.
        yield launcher_dir / "node_modules" / package / "package.json"
        if launcher_dir.name == ".bin" and launcher_dir.parent.name == "node_modules":
            # Project-local shim: node_modules/.bin -> node_modules/<pkg>.
            yield launcher_dir.parent / package / "package.json"
        if launcher_dir.name == "bin":
            # Bun global: $BUN_INSTALL/bin -> install/global/node_modules.
            yield (
                launcher_dir.parent
                / "install"
                / "global"
                / "node_modules"
                / package
                / "package.json"
            )
