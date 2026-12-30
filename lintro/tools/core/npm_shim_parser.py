"""Read the script a package-manager shim launches, without running it (#3758).

A shim is recognised only when the whole file matches a template of what
npm's ``cmd-shim`` (2.1.0 to 9.0.2) or pnpm's ``@zkochan/cmd-shim`` (4.3.0 to
9.0.8) generates, as a POSIX shell script, a Windows ``.cmd`` or a
PowerShell ``.ps1``. The templates live in ``lintro/tools/
npm_shim_templates.json``, derived from the verbatim generator output in
``test_samples/fixtures/npm_shims``. Their only placeholders are the launched
script's path relative to the shim's directory, ``NODE_PATH`` path lists
(which pnpm writes with the project's absolute paths) and pnpm's
generation-time target note. The shell scripts of pnpm 11 and
12 have templates too. Line endings are the only thing
normalised (CRLF to LF). Any other file, including a generated shim with a
line added, removed or changed, gives None, so an unrecognised shim never
reads as some other installation.

Bun writes no text shim: on POSIX its bin entry is a symlink to the package
script, and on Windows it is a compiled ``.exe``, which :func:`classify`
reports as compiled.

Standard library only: ``scripts/ci/manifest_package_version.py`` loads this
module by file path, next to ``npm_package_version.py``.
"""

from __future__ import annotations

import json
import os
import re
from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

#: Largest launcher read. Generated shims are a few kilobytes.
MAX_SHIM_BYTES = 64 * 1024

#: Suffixes of the JavaScript entry point a shim hands to Node.
SCRIPT_SUFFIXES = (".js", ".cjs", ".mjs")

#: Leading bytes of compiled executables (ELF, Mach-O, fat Mach-O, PE).
_BINARY_MAGIC = (
    b"\x7fELF",
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
    b"MZ",
)

#: The generated-shim templates, beside the tool manifest.
TEMPLATES_PATH = Path(__file__).resolve().parent.parent / "npm_shim_templates.json"

#: One path of a pnpm 11 or 12 ``NODE_PATH`` list.
_QUOTED_PATH = r"""(?:"\$basedir_abs"/)?'[^'\n]+'"""

#: Regex for each template placeholder. The script path is captured once and
#: must repeat verbatim; the others match any text of their line.
_PLACEHOLDERS = {
    "{{SCRIPT}}": '(?P<script>[^"\\n]+)',
    "{{NODE_PATH}}": '[^"\\n$%`]+',
    # pnpm 11 and 12 quote in single quotes, where the shell expands nothing
    # and a backslash is part of a name, not a separator.
    "{{QUOTED_SCRIPT}}": r"(?P<script>[^'\\\n]+)",
    "{{QUOTED_PATHS}}": f"{_QUOTED_PATH}(?::{_QUOTED_PATH})*",
    # cmd-shim 4.3.0's unquoted ``@SET NODE_PATH=...``: path text only, so no
    # command separator, pipe, redirection or expansion can follow.
    "{{BATCH_PATH}}": '[^"\\n%&|<>^`]+',
    "{{TARGET}}": "[^\\n]*",
}

#: Characters that would let the shell or cmd expand the script path.
_EXPANSIONS = ("$", "%", "`")


class _Template(NamedTuple):
    """One generated shim shape, compiled."""

    pattern: re.Pattern[str]
    resolves_symlinks: bool


class LauncherKind(Enum):
    """What a resolved executable is, judged from its first bytes."""

    ENTRY_POINT = "entry-point"
    TEXT_SHIM = "text-shim"
    COMPILED = "compiled"
    UNREADABLE = "unreadable"


def read_head(path: Path) -> bytes | None:
    """Read the start of an executable without running it.

    Args:
        path: Resolved executable.

    Returns:
        Up to :data:`MAX_SHIM_BYTES` + 1 bytes, or None when unreadable.
    """
    try:
        with path.open("rb") as handle:
            return handle.read(MAX_SHIM_BYTES + 1)
    except OSError:
        return None


def classify(path: Path, head: bytes) -> LauncherKind:
    """Classify a resolved executable from its name and bounded prefix.

    Args:
        path: Resolved executable.
        head: Its first bytes, from :func:`read_head`.

    Returns:
        ``ENTRY_POINT`` for a ``.js``/``.cjs``/``.mjs`` file or a ``node``
        shebang; ``COMPILED`` for executable magic, a NUL byte or bytes that
        are not UTF-8; ``TEXT_SHIM`` for UTF-8 text within the size cap;
        ``UNREADABLE`` for UTF-8 text longer than the cap, which no
        generator writes and which is never taken for a compiled launcher.
    """
    if path.suffix.lower() in SCRIPT_SUFFIXES:
        return LauncherKind.ENTRY_POINT
    prefix = head[:MAX_SHIM_BYTES]
    if prefix.startswith(_BINARY_MAGIC) or b"\0" in prefix:
        return LauncherKind.COMPILED
    if not _is_utf8(prefix, truncated=len(head) > MAX_SHIM_BYTES):
        return LauncherKind.COMPILED
    first_line = prefix.split(b"\n", 1)[0]
    if first_line.startswith(b"#!") and b"node" in first_line:
        return LauncherKind.ENTRY_POINT
    if len(head) > MAX_SHIM_BYTES:
        return LauncherKind.UNREADABLE
    return LauncherKind.TEXT_SHIM


def _is_utf8(prefix: bytes, *, truncated: bool) -> bool:
    """Return whether a bounded prefix is UTF-8 text.

    Args:
        prefix: The bytes read.
        truncated: Whether the file continues past *prefix*, so a multi-byte
            character may be cut at its end.

    Returns:
        True when *prefix* decodes, allowing a cut final character.
    """
    for cut in range(4 if truncated else 1):
        try:
            prefix[: len(prefix) - cut].decode("utf-8")
        except UnicodeDecodeError:
            continue
        return True
    return False


def shim_entry_point(
    shim: Path,
    head: bytes,
    *,
    spelled_dir: Path,
) -> Path | None:
    """Return the script a generated shim launches.

    Args:
        shim: Resolved shim.
        head: Its contents (a ``TEXT_SHIM`` from :func:`classify`).
        spelled_dir: Directory the shim was invoked from, which ``$0``,
            ``%~dp0`` and ``$MyInvocation`` name even through a symlink.

    Returns:
        The absolute script path when the whole file matches a generated
        template and its script path is a literal relative path; else None.
    """
    suffix = shim.suffix.lower()
    dialect = {".cmd": "cmd", ".bat": "cmd", ".ps1": "ps1"}.get(suffix, "sh")
    text = head.decode("utf-8").replace("\r\n", "\n")
    for template in _templates().get(dialect, ()):
        match = template.pattern.fullmatch(text)
        if match is None:
            continue
        # pnpm's current shim resolves $0 through symlinks first.
        base = shim.parent if template.resolves_symlinks else spelled_dir
        return _place(match.group("script"), base)
    return None


@lru_cache(maxsize=1)
def _templates() -> dict[str, tuple[_Template, ...]]:
    """Load and compile the generated-shim templates.

    Returns:
        Compiled templates per dialect (``sh``, ``cmd``, ``ps1``); empty when
        the data file cannot be read, so no shim is recognised.
    """
    try:
        data = json.loads(TEMPLATES_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {
        dialect: tuple(
            _Template(_compile(entry["text"]), bool(entry["resolves_symlinks"]))
            for entry in entries
        )
        for dialect, entries in data["templates"].items()
    }


def _compile(text: str) -> re.Pattern[str]:
    """Turn one template into a whole-file pattern.

    Args:
        text: Template text with ``{{...}}`` placeholders.

    Returns:
        A pattern matching the template literally except at placeholders,
        where the script path must repeat its first capture.
    """
    pattern = re.escape(text)
    for placeholder, regex in _PLACEHOLDERS.items():
        escaped = re.escape(placeholder)
        if "(?P<script>" in regex:
            pattern = pattern.replace(escaped, regex, 1)
            regex = "(?P=script)"
        pattern = pattern.replace(escaped, regex)
    return re.compile(pattern)


def _place(script: str, base: Path) -> Path | None:
    """Place a template's captured script path.

    Args:
        script: Path after the shim's directory token and separator.
        base: The shim's directory.

    Returns:
        The absolute script path, or None when the path is not a script or
        holds anything the shell or cmd would expand. Checked before any
        ``..`` is resolved, so an expansion can never be cancelled out.
    """
    if any(token in script for token in _EXPANSIONS):
        return None
    if not script.lower().endswith(SCRIPT_SUFFIXES):
        return None
    parts = [part for part in re.split(r"[/\\]", script) if part]
    return Path(os.path.normpath(base.joinpath(*parts)))
