"""Validate the ``version_source`` field in ``manifest.src.json`` (#3758).

A tool whose ``--version`` prints another package's version (``vue-tsc``
prints TypeScript's) declares ``"version_source": "npm-package-json"``, and
lintro reads the version from the tool's own ``package.json`` instead. The
runtime refuses an unknown value (``lintro.tools.core.tool_registry``); the
generator rejects it first, together with a declaration that could never
apply: a non-npm install, or a ``version_command`` that still asks the tool
for ``--version``. The generator is stdlib-only, so the accepted values are
repeated here and a unit test keeps them equal to the runtime's.
"""

from __future__ import annotations

from .errors import GenerationError

#: ``version_source`` values the runtime understands
#: (``lintro.tools.core.npm_package_version.VERSION_SOURCES``).
VERSION_SOURCES = frozenset({"npm-package-json"})


def _problem(tool: dict[str, object]) -> str | None:
    """Describe what is wrong with one tool's ``version_source``.

    Args:
        tool: One ``tools`` entry that declares ``version_source``.

    Returns:
        The problem, or None when the declaration is valid.
    """
    source = tool["version_source"]
    # A JSON list or object is unhashable; test the type before membership.
    if not isinstance(source, str) or source not in VERSION_SOURCES:
        return f"must be one of {sorted(VERSION_SOURCES)}, got {source!r}"
    install = tool.get("install")
    if not isinstance(install, dict) or install.get("type") != "npm":
        return "npm-package-json needs an npm install"
    command = tool.get("version_command")
    if not isinstance(command, list) or len(command) != 1:
        return (
            "version_command must name only the executable, which is located "
            "but never run"
        )
    return None


def validate_version_sources(manifest_data: object) -> None:
    """Reject a ``version_source`` the runtime could not apply.

    Args:
        manifest_data: Parsed ``manifest.src.json``; anything but an object
            with a ``tools`` list is left to the other checks.

    Raises:
        GenerationError: Naming the tool and the problem.
    """
    tools = manifest_data.get("tools") if isinstance(manifest_data, dict) else None
    for tool in tools if isinstance(tools, list) else []:
        if not isinstance(tool, dict) or "version_source" not in tool:
            continue
        problem = _problem(tool)
        if problem is not None:
            name = tool.get("name", "<unnamed>")
            raise GenerationError(
                f"manifest.src.json tool {name!r}: invalid version_source: "
                f"{problem}",
            )
