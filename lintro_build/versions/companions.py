"""Resolve and render npm companion pins for ``manifest.json`` (#3621).

A tool entry in ``manifest.src.json`` may name npm packages that ``lintro
install`` adds together with the tool::

    "install": {
      "type": "npm",
      "package": "@commitlint/cli",
      "companions": ["@commitlint/config-conventional"]
    }

The source lists package names only. Versions come from ``package.json``,
the same place every other npm pin comes from, so Renovate's npm manager
updates them and no second copy of a version is maintained by hand. The
rendered ``manifest.json`` carries each companion as an object with its
pinned version::

    "companions": [{"package": "@commitlint/config-conventional",
                    "version": "21.3.0"}]
"""

from __future__ import annotations

import json
import re
from typing import Any

from .errors import GenerationError

#: A ``"companions": [...]`` array in the source text, with any whitespace
#: around the colon. The body holds JSON strings only, so it contains no
#: brackets; it may span lines when a formatter wraps a long list. A list
#: this pattern misses is caught by the count check in
#: :func:`render_companions`, never left as bare names.
_COMPANIONS_ARRAY = re.compile(r'"companions"\s*:\s*\[(?P<body>[^\[\]]*)\]')


def build_companion_versions(
    manifest_data: dict[str, Any],
    npm_versions: dict[str, str],
) -> dict[str, str]:
    """Resolve the pinned version of every companion the manifest names.

    Args:
        manifest_data: Parsed ``manifest.src.json`` content.
        npm_versions: Package -> version for the npm seed packages, read from
            ``package.json``.

    Returns:
        Mapping of companion package name -> pinned version.

    Raises:
        GenerationError: If a ``companions`` value is not a list of package
            names, sits on a tool that is not installed from npm, or names a
            package that is not an npm seed pinned in ``package.json``.
    """
    versions: dict[str, str] = {}
    for entry in manifest_data.get("tools", []):
        if not isinstance(entry, dict):
            continue
        install = entry.get("install")
        if not isinstance(install, dict) or "companions" not in install:
            continue
        name = entry.get("name", "<unnamed>")
        if install.get("type") != "npm":
            raise GenerationError(
                f"manifest.src.json tool {name!r} declares companions but is "
                f"not installed from npm; companions are npm-only.",
            )
        companions = install["companions"]
        if not isinstance(companions, list) or not all(
            isinstance(package, str) and package for package in companions
        ):
            raise GenerationError(
                f"manifest.src.json tool {name!r}: companions must be a list "
                f"of npm package names. The generator owns their versions; "
                f"pin each one in package.json instead.",
            )
        for package in companions:
            if package not in npm_versions:
                raise GenerationError(
                    f"manifest.src.json tool {name!r} names companion "
                    f"{package!r}, which is not an npm seed. Add it to "
                    f"lintro/_tool_packages.py (as None) and pin it in "
                    f"package.json.",
                )
            versions[package] = npm_versions[package]
    return versions


def count_companion_lists(manifest_data: dict[str, Any]) -> int:
    """Count the tools whose install block declares ``companions``.

    Args:
        manifest_data: Parsed ``manifest.src.json`` content.

    Returns:
        The number of tools with an ``install.companions`` key.
    """
    return sum(
        1
        for entry in manifest_data.get("tools", [])
        if isinstance(entry, dict)
        and isinstance(entry.get("install"), dict)
        and "companions" in entry["install"]
    )


def render_companions(
    text: str,
    companion_versions: dict[str, str],
    *,
    expected_lists: int,
) -> str:
    """Replace each source ``companions`` list with pinned objects.

    Every other byte of the text is preserved, as in
    :func:`lintro_build.versions.outputs.render_manifest`. The text is
    matched, not re-serialised, so a list written in a shape the pattern
    does not match would otherwise stay as bare names and fail only when
    lintro loads the manifest; the count check stops the build instead.

    Args:
        text: Manifest text whose ``companions`` arrays hold package names.
        companion_versions: Result of :func:`build_companion_versions`.
        expected_lists: Number of tools that declare companions (see
            :func:`count_companion_lists`).

    Returns:
        The text with every ``companions`` array rendered inline as
        ``[{"package": ..., "version": ...}, ...]``.

    Raises:
        GenerationError: If an array in the text cannot be read as a list of
            package names, names a package with no resolved version, or the
            number of arrays rendered differs from *expected_lists*.
    """
    parts: list[str] = []
    end = 0
    rendered = 0
    for match in _COMPANIONS_ARRAY.finditer(text):
        rendered += 1
        try:
            packages = json.loads(f"[{match.group('body')}]")
        except json.JSONDecodeError as exc:
            raise GenerationError(
                f"manifest.src.json companions list {match.group(0)!r} is not "
                f"a JSON list of package names: {exc}",
            ) from exc
        missing = [
            p for p in packages if not isinstance(p, str) or p not in companion_versions
        ]
        if missing:
            raise GenerationError(
                f"manifest.src.json companions {missing} have no resolved "
                f"version; keep companions as a list of package names under "
                f"an npm tool's install block.",
            )
        pinned = [{"package": p, "version": companion_versions[p]} for p in packages]
        parts.extend([text[end : match.start()], f'"companions": {json.dumps(pinned)}'])
        end = match.end()
    if rendered != expected_lists:
        raise GenerationError(
            f"manifest.src.json: rendered {rendered} companions list(s) but "
            f"{expected_lists} tool(s) declare companions; write each as "
            f'"companions": ["<package>", ...] on the tool\'s install block.',
        )
    parts.append(text[end:])
    result = "".join(parts)
    _check_rendered(result)
    return result


def _check_rendered(text: str) -> None:
    """Fail unless every rendered companion is a ``{package, version}`` object.

    Args:
        text: Rendered manifest text.

    Raises:
        GenerationError: If the text is not JSON, or any tool's
            ``install.companions`` holds anything but objects with exactly
            non-empty string ``package`` and ``version`` keys.
    """
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise GenerationError(f"rendered manifest is not valid JSON: {exc}") from exc
    for entry in data.get("tools", []) if isinstance(data, dict) else []:
        install = entry.get("install") if isinstance(entry, dict) else None
        if not isinstance(install, dict) or "companions" not in install:
            continue
        companions = install["companions"]
        valid = isinstance(companions, list) and all(
            isinstance(item, dict)
            and set(item) == {"package", "version"}
            and all(isinstance(value, str) and value for value in item.values())
            for item in companions
        )
        if not valid:
            raise GenerationError(
                f"rendered manifest tool {entry.get('name')!r}: companions "
                f"{companions!r} are not all {{package, version}} objects.",
            )
