"""Install layouts of vue-tsc, built in a temporary directory (#3758).

Each builder lays out the files a package manager leaves on disk and returns
the executable a PATH or ``node_modules/.bin`` lookup would find. The entry
script prints ``Version 6.0.3``, as ``vue-tsc --version`` does with
TypeScript 6.0.3 installed, so any code that runs it instead of reading
``package.json`` reports the wrong version.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

#: The vue-tsc release the layouts install.
VUE_TSC_VERSION = "3.3.14"

#: What ``vue-tsc --version`` prints: the bundled TypeScript's version.
TYPESCRIPT_VERSION = "6.0.3"

_ENTRY_SCRIPT = f"#!/bin/sh\necho 'Version {TYPESCRIPT_VERSION}'\n"


def write_package(
    package_dir: Path,
    *,
    name: str = "vue-tsc",
    version: str = VUE_TSC_VERSION,
) -> Path:
    """Write a package with ``package.json`` and an executable entry script.

    Args:
        package_dir: Directory of the package.
        name: ``name`` written to ``package.json``.
        version: ``version`` written to ``package.json``.

    Returns:
        The entry script, ``bin/vue-tsc.js``.
    """
    (package_dir / "bin").mkdir(parents=True, exist_ok=True)
    (package_dir / "package.json").write_text(
        json.dumps({"name": name, "version": version}),
        encoding="utf-8",
    )
    entry = package_dir / "bin" / "vue-tsc.js"
    entry.write_text(_ENTRY_SCRIPT, encoding="utf-8")
    entry.chmod(0o755)
    return entry


def _link(link: Path, target: Path) -> Path:
    """Create a relative symlink, as package managers do.

    Args:
        link: Symlink to create.
        target: File it points at.

    Returns:
        The symlink.
    """
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(os.path.relpath(target, link.parent))
    return link


def local_symlink(root: Path) -> Path:
    """Lay out ``npm``/``bun`` install of vue-tsc in a project.

    Args:
        root: Project root.

    Returns:
        ``node_modules/.bin/vue-tsc``, a symlink into the package.
    """
    (root / "package.json").write_text('{"name": "app"}', encoding="utf-8")
    entry = write_package(root / "node_modules" / "vue-tsc")
    return _link(root / "node_modules" / ".bin" / "vue-tsc", entry)


def bun_global(root: Path) -> Path:
    """Lay out ``bun add -g vue-tsc`` under ``$BUN_INSTALL``.

    Args:
        root: ``$BUN_INSTALL``.

    Returns:
        ``bin/vue-tsc``, a symlink into the global package directory.
    """
    entry = write_package(root / "install" / "global" / "node_modules" / "vue-tsc")
    return _link(root / "bin" / "vue-tsc", entry)


def bun_windows_exe(root: Path) -> Path:
    """Lay out Bun's compiled Windows launcher beside its packages.

    Args:
        root: ``$BUN_INSTALL``.

    Returns:
        ``bin/vue-tsc.exe``, an opaque binary launcher.
    """
    write_package(root / "install" / "global" / "node_modules" / "vue-tsc")
    exe = root / "bin" / "vue-tsc.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"MZ\x90\x00\x03\x00\x00\x00 vue-tsc.bunx")
    return exe


def npm_global(root: Path) -> Path:
    """Lay out ``npm install -g vue-tsc`` under a POSIX prefix.

    Args:
        root: npm prefix.

    Returns:
        ``bin/vue-tsc``, a symlink into ``lib/node_modules``.
    """
    entry = write_package(root / "lib" / "node_modules" / "vue-tsc")
    return _link(root / "bin" / "vue-tsc", entry)


def pnpm_shim(root: Path) -> Path:
    """Lay out a pnpm project: a shell shim and the content-addressed store.

    Args:
        root: Project root.

    Returns:
        ``node_modules/.bin/vue-tsc``, a shell script naming the store path.
    """
    store = (
        root
        / "node_modules"
        / ".pnpm"
        / "vue-tsc@3.3.14_typescript@6.0.3"
        / "node_modules"
        / "vue-tsc"
    )
    write_package(store)
    shim = root / "node_modules" / ".bin" / "vue-tsc"
    shim.parent.mkdir(parents=True, exist_ok=True)
    shim.write_text(
        "#!/bin/sh\n"
        'basedir=$(dirname "$(echo "$0" | sed -e \'s,\\\\,/,g\')")\n'
        'export NODE_PATH="$basedir/../.pnpm/node_modules"\n'
        'if [ -x "$basedir/node" ]; then\n'
        '  exec "$basedir/node"  "$basedir/../.pnpm/vue-tsc@3.3.14_typescript@6.0.3'
        '/node_modules/vue-tsc/bin/vue-tsc.js" "$@"\n'
        "else\n"
        '  exec node  "$basedir/../.pnpm/vue-tsc@3.3.14_typescript@6.0.3'
        '/node_modules/vue-tsc/bin/vue-tsc.js" "$@"\n'
        "fi\n",
        encoding="utf-8",
    )
    shim.chmod(0o755)
    return shim


def windows_cmd_shim(root: Path) -> Path:
    r"""Lay out npm's ``.cmd`` shim for a global install on Windows.

    Args:
        root: npm prefix (``%APPDATA%\\npm``).

    Returns:
        ``vue-tsc.cmd``.
    """
    write_package(root / "node_modules" / "vue-tsc")
    shim = root / "vue-tsc.cmd"
    shim.write_text(
        "@ECHO off\r\n"
        "SETLOCAL\r\n"
        'IF EXIST "%dp0%\\node.exe" (\r\n'
        '  SET "_prog=%dp0%\\node.exe"\r\n'
        ")\r\n"
        'endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  '
        '"%dp0%\\node_modules\\vue-tsc\\bin\\vue-tsc.js" %*\r\n',
        encoding="utf-8",
    )
    return shim


def windows_ps1_shim(root: Path) -> Path:
    """Lay out npm's ``.ps1`` shim for a project-local install on Windows.

    Args:
        root: Project root.

    Returns:
        ``node_modules/.bin/vue-tsc.ps1``.
    """
    write_package(root / "node_modules" / "vue-tsc")
    shim = root / "node_modules" / ".bin" / "vue-tsc.ps1"
    shim.parent.mkdir(parents=True, exist_ok=True)
    shim.write_text(
        "#!/usr/bin/env pwsh\n"
        "$basedir=Split-Path $MyInvocation.MyCommand.Definition -Parent\n"
        'if (Test-Path "$basedir/node$exe") {\n'
        '  & "$basedir/node$exe"  "$basedir/../vue-tsc/bin/vue-tsc.js" $args\n'
        "}\n",
        encoding="utf-8",
    )
    return shim
