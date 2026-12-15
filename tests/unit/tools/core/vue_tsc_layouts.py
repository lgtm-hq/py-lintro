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
import shutil
from pathlib import Path

#: The vue-tsc release the layouts install.
VUE_TSC_VERSION = "3.3.14"

#: Verbatim npm/pnpm generator output (see its README).
GENERATED_SHIMS = (
    Path(__file__).resolve().parents[4] / "test_samples" / "fixtures" / "npm_shims"
)

#: Where pnpm stores the fixture's vue-tsc, relative to the project root.
PNPM_STORE_PACKAGE = Path(
    "node_modules/.pnpm/vue-tsc@3.3.14_typescript@6.0.3/node_modules/vue-tsc",
)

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


def generated_shim(generated: str, name: str, destination: Path) -> Path:
    """Copy one verbatim generated shim from ``test_samples``.

    Args:
        generated: Fixture set under ``test_samples/fixtures/npm_shims``.
        name: Shim file in that set (``vue-tsc``, ``vue-tsc.cmd``, ...).
        destination: Directory to place it in.

    Returns:
        The placed, executable shim.
    """
    destination.mkdir(parents=True, exist_ok=True)
    shim = Path(shutil.copy(GENERATED_SHIMS / generated / name, destination / name))
    shim.chmod(0o755)
    return shim


def pnpm_shim(root: Path) -> Path:
    """Lay out a pnpm 10 project: its real shell shim and the store.

    Args:
        root: Project root.

    Returns:
        ``node_modules/.bin/vue-tsc``, the shim pnpm 10.34.10 wrote.
    """
    write_package(root / PNPM_STORE_PACKAGE)
    return generated_shim(
        "pnpm-10.34.10-install",
        "vue-tsc",
        root / "node_modules" / ".bin",
    )


def windows_cmd_shim(root: Path) -> Path:
    r"""Lay out npm's ``.cmd`` shim for a global install on Windows.

    Args:
        root: npm prefix (``%APPDATA%\npm``).

    Returns:
        ``vue-tsc.cmd``, as npm's cmd-shim 9.0.2 writes it.
    """
    write_package(root / "node_modules" / "vue-tsc")
    return generated_shim("npm-cmd-shim-9.0.2-global", "vue-tsc.cmd", root)


def windows_ps1_shim(root: Path) -> Path:
    """Lay out npm's ``.ps1`` shim for a project-local install on Windows.

    Args:
        root: Project root.

    Returns:
        ``node_modules/.bin/vue-tsc.ps1``, as npm's cmd-shim 9.0.2 writes it.
    """
    write_package(root / "node_modules" / "vue-tsc")
    return generated_shim(
        "npm-cmd-shim-9.0.2-local",
        "vue-tsc.ps1",
        root / "node_modules" / ".bin",
    )
