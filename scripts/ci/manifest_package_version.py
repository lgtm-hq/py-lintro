"""Read ``version_source`` tools' versions for verify-manifest-tools.py (#3758).

A manifest entry with ``"version_source": "npm-package-json"`` (vue-tsc) is
never run: its ``--version`` prints another package's version. Its version
comes from the shared resolver in ``lintro/tools/core/npm_package_version.py``,
loaded from this checkout by file path, because the image's own lintro may
predate it. It and the shim parser it imports are stdlib-only, so both load
without lintro or its dependencies.
"""

from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

#: ``lintro/tools/core`` in this checkout.
_CORE_DIR = Path(__file__).resolve().parents[2] / "lintro" / "tools" / "core"

#: The shared package.json resolver in this checkout.
RESOLVER_PATH = _CORE_DIR / "npm_package_version.py"

#: The shim parser the resolver imports, by its dotted name.
SHIM_PARSER = ("lintro.tools.core.npm_shim_parser", _CORE_DIR / "npm_shim_parser.py")

#: Exit code :func:`read_package_version` reports for a missing executable,
#: the same one verify-manifest-tools.py's command probe uses.
MISSING_BINARY_EXIT = 127


def load_module(path: Path, name: str) -> ModuleType:
    """Load a Python file as a module by path.

    Args:
        path: File to load.
        name: Module name to register it under.

    Returns:
        The loaded module.

    Raises:
        ImportError: When the file cannot be loaded.
    """
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def read_package_version(
    tool_entry: dict[str, Any],
    cmd: list[str],
) -> tuple[int, str, bool]:
    """Read a tool's version from its own ``package.json``.

    Args:
        tool_entry: Manifest tool entry declaring ``version_source``.
        cmd: Its ``version_command``; ``cmd[0]`` is the executable.

    Returns:
        tuple[int, str, bool]: The shape of verify-manifest-tools.py's command
        probe: :data:`MISSING_BINARY_EXIT` when the executable is not on
        PATH, 1 with a diagnostic when no complete npm semver can be read,
        otherwise 0 and the version exactly as the package declares it, to
        be compared with the pin as a whole.
    """
    # Registered under its dotted name, the parser satisfies the resolver's
    # import without importing the image's own (possibly older) lintro.
    parser_name, parser_path = SHIM_PARSER
    if parser_name not in sys.modules:
        load_module(parser_path, parser_name)
    resolver = load_module(RESOLVER_PATH, "_verify_manifest_npm_package_version")
    source = tool_entry.get("version_source")
    # A JSON list or object is unhashable; test the type before membership.
    if not isinstance(source, str) or source not in resolver.VERSION_SOURCES:
        return 1, f"unknown version_source {source!r}", False
    install = tool_entry.get("install")
    package = install.get("package") if isinstance(install, dict) else None
    package = package or str(tool_entry.get("name", ""))
    executable = resolver.locate_executable(cmd, which=shutil.which)
    if executable is None:
        return MISSING_BINARY_EXIT, "", False
    version = resolver.resolve_npm_package_version(executable, package)
    if version is None:
        detail = f"no readable {package} version in the package.json of {executable}"
        return 1, detail, False
    return 0, version, False
