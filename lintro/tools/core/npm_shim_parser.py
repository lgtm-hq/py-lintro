"""Read the script a package-manager shim launches, without running it (#3758).

Only the shapes real generators emit are recognised: npm's ``cmd-shim`` and
pnpm's ``@zkochan/cmd-shim`` (cmd-shim 2.1 to 9, @zkochan/cmd-shim 4 to 9),
each as a POSIX shell script, a Windows ``.cmd`` and a PowerShell ``.ps1``.
Verbatim generated copies live in ``test_samples/fixtures/npm_shims``. A shim
is read only from its launch lines (``[exec] <node> <script> "$@"``,
``<node> <script> %*``, ``& <node> <script> $args``); every other line, such
as a file test or an ``export``, is ignored. No generator writes a script
operand split around a quoted variable (``"$basedir"/../x.js``), so that form
is not recognised either. Every launch line must name the same script, written
relative to the shim's own directory or as an absolute path. Anything else
(a launch line of another shape, a variable target, two targets) gives None,
so an unrecognised shim never reads as some other installation.

Bun writes no text shim: on POSIX its bin entry is a symlink to the package
script, and on Windows it is a compiled ``.exe``, which :func:`classify`
reports as compiled.

Standard library only: ``scripts/ci/manifest_package_version.py`` loads this
module by file path, next to ``npm_package_version.py``.
"""

from __future__ import annotations

import os
import re
from enum import Enum
from pathlib import Path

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

#: ``[exec] <node> <script> "$@"`` in a ``cmd-shim`` shell script (``exec``
#: since cmd-shim 4; 2 and 3 run Node, then exit with its status).
_SH_LAUNCH = re.compile(
    r'^(?:exec +)?(?:"\$PROG_EXE"|"\$basedir/node(?:\.exe)?"|node(?:\.exe)?) +'
    r'(?P<script>"[^"]+"|[^\s"\']+) +"\$@"$',
)

#: ``<node> <script> %*`` at the end of a ``cmd-shim`` ``.cmd`` line.
_CMD_LAUNCH = re.compile(
    r'(?:^|[ &])(?:"%_prog%"|"%~dp0\\node\.exe"|"%dp0%\\node\.exe"|node) +'
    r'(?P<script>"[^"]+") +%\*$',
)

#: ``& <node> <script> $args`` in a ``cmd-shim`` ``.ps1``.
_PS1_LAUNCH = re.compile(
    r'^(?:\$input \| )?& +(?:"\$basedir/node\$exe"|"node\$exe") +'
    r'(?P<script>"[^"]+") +\$args$',
)

#: A whole-line comment: ``REM``/``::`` in ``.cmd``, ``#`` in ``.ps1``.
_COMMENT = {
    "cmd": re.compile(r"^(?:::|@?rem(?:\s|$))", re.IGNORECASE),
    "ps1": re.compile(r"^#"),
    "sh": re.compile(r"^#"),
}

#: How each shim dialect spells the shim's own directory.
_DIR_TOKENS = {
    "sh": ("$basedir_win", "$basedir"),
    "cmd": ("%~dp0", "%dp0%"),
    "ps1": ("$basedir",),
}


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
    """Return the one script a generated shim launches.

    Args:
        shim: Resolved shim.
        head: Its contents (a ``TEXT_SHIM`` from :func:`classify`).
        spelled_dir: Directory the shim was invoked from, which ``$0``,
            ``%~dp0`` and ``$MyInvocation`` name even through a symlink.

    Returns:
        The absolute script path, or None when the shim is not a recognised
        generated shape or does not name exactly one placeable script.
    """
    suffix = shim.suffix.lower()
    text = head.decode("utf-8")
    if suffix in (".cmd", ".bat"):
        dialect, pattern, marker = "cmd", _CMD_LAUNCH, "%*"
    elif suffix == ".ps1":
        dialect, pattern, marker = "ps1", _PS1_LAUNCH, "$args"
    elif text.startswith("#!/bin/sh\n"):
        dialect, pattern, marker = "sh", _SH_LAUNCH, '"$@"'
    else:
        return None
    # pnpm's current shim resolves $0 through symlinks before using it.
    base = shim.parent if dialect == "sh" and "readlink" in text else spelled_dir
    scripts: set[Path] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if _COMMENT[dialect].match(line):
            continue
        if not line.endswith(marker):
            continue
        match = pattern.search(line)
        script = _expand(match.group("script"), dialect, base) if match else None
        if script is None:
            return None
        scripts.add(script)
    return scripts.pop() if len(scripts) == 1 else None


def _expand(spelled: str, dialect: str, base: Path) -> Path | None:
    """Place a launch line's script operand.

    Args:
        spelled: The operand as written, possibly quoted.
        dialect: ``sh``, ``cmd`` or ``ps1``.
        base: The shim's directory.

    Returns:
        The absolute script path, or None when the operand is not a script
        or depends on anything but the shim's directory.
    """
    operand = spelled.strip('"')
    if not operand.lower().endswith(SCRIPT_SUFFIXES):
        return None
    for token in _DIR_TOKENS[dialect]:
        if operand.startswith(token):
            rest = operand[len(token) :]
            parts = [part for part in re.split(r"[/\\]", rest) if part]
            return Path(os.path.normpath(base.joinpath(*parts)))
    if "$" in operand or "%" in operand:
        return None
    path = Path(operand)
    return path if path.is_absolute() else None
