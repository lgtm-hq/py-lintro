"""Apply ``max_target_bytes`` to the files lintro hands Semgrep (#3650).

Semgrep's ``--max-target-bytes`` skips large files only while it discovers
targets in a directory. Lintro names every file on the command line, and
Semgrep 1.189.0 takes an explicitly named file as a target without checking
its size (``target_manager.py``, the fast path for a file scanning root), so
the flag did nothing under lintro.

Lintro therefore applies the limit itself, before the command is built, with
Semgrep's own rules as the pinned release implements them:

- the size grammar the ``semgrep`` executable accepts: whole bytes, or a
  number followed by ``B``, ``KB``/``MB``/``GB``/``TB`` (powers of 1000) or
  ``KiB``/``MiB``/``GiB``/``TiB`` (powers of 1024), case-insensitive, with
  the product truncated to whole bytes (``bytesize.py``);
- a value the executable rejects fails the run, as it did when semgrep was
  handed it, rather than being read some other way;
- a file is skipped when it is larger than the limit; a file of exactly the
  limit is scanned;
- a zero or negative limit disables the filter.

Unset, the option filters nothing. Semgrep's own 1 MB default never reached
an explicitly named file, so lintro does not start applying it.

A skipped file is never dropped silently: the result carries a note naming it.
"""

from __future__ import annotations

import math
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass

from lintro.utils.tool_metadata import ToolNote

__all__ = [
    "MAX_NOTE_FILES",
    "MAX_SIZE_BYTES",
    "SizeFilter",
    "drop_oversized_files",
    "only_oversized_reason",
    "parse_size",
    "size_note",
]

#: Files named in a note before the rest are counted as ``and N more``.
MAX_NOTE_FILES: int = 5

# Semgrep 1.189.0, semgrep/bytesize.py UNITS.
_UNITS: dict[str, int] = {
    "B": 1,
    "KIB": 2**10,
    "MIB": 2**20,
    "GIB": 2**30,
    "TIB": 2**40,
    "KB": 10**3,
    "MB": 10**6,
    "GB": 10**9,
    "TB": 10**12,
}
# The semgrep executable parses the value twice, first in its OCaml command
# line (osemgrep) and then in bytesize.py, and accepts only what passes both.
# These patterns are that intersection, measured against the pinned release:
# a value without a unit is a whole number ('1.5' and '1e6' are rejected);
# with a unit the number may have a fraction and an exponent; '_' may only
# separate digits; spaces (not tabs) may sit between number and unit.
_DIGITS = r"[0-9](?:_?[0-9])*"
_WHOLE = re.compile(rf"[+-]?{_DIGITS}")
_WITH_UNIT = re.compile(
    rf"(?P<number>[+-]?(?:{_DIGITS}(?:\.(?:{_DIGITS})?)?|\.{_DIGITS})"
    rf"(?:[eE][+-]?{_DIGITS})?) *(?P<unit>B|[KMGT]I?B)",
    re.ASCII | re.IGNORECASE,
)
# Larger limits make semgrep-core fail with 'Failed to obtain target files':
# the value travels as a JSON number and rounds past OCaml's max_int above this.
MAX_SIZE_BYTES: int = 2**62 - 257


def _invalid(value: object) -> str:
    """Describe a size Semgrep would not accept.

    Args:
        value: The rejected option value.

    Returns:
        The error message.
    """
    return (
        f"max_target_bytes {value!r} is not a size Semgrep accepts: use whole "
        "bytes, or a number with B, KB, MB, GB, TB, KiB, MiB, GiB or TiB, such "
        "as '1.5MB' or '512KiB'"
    )


def parse_size(value: int | str) -> int:
    """Read a ``max_target_bytes`` value as the semgrep executable does.

    Args:
        value: Bytes as an integer, or a size string such as ``1.5MB``.
            Surrounding whitespace is ignored, as lintro always stripped it
            before passing the value on.

    Returns:
        The limit in bytes; zero or negative means no limit.

    Raises:
        ValueError: If the value is not a size the semgrep executable accepts.
    """
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise ValueError(_invalid(value))
    if isinstance(value, int):
        size = value
    elif _WHOLE.fullmatch(text := value.strip()):
        size = int(text)
    elif match := _WITH_UNIT.fullmatch(text):
        amount = float(match["number"]) * _UNITS[match["unit"].upper()]
        if not math.isfinite(amount):
            raise ValueError(_invalid(value))
        size = int(amount)
    else:
        raise ValueError(_invalid(value))
    if abs(size) > MAX_SIZE_BYTES:
        raise ValueError(_invalid(value))
    return size


@dataclass(frozen=True)
class SizeFilter:
    """Semgrep's target list with files over the size limit taken out.

    Attributes:
        files: Absolute paths of the files Semgrep is handed.
        rel_files: The same files relative to Semgrep's working directory.
        oversized: Each skipped file's relative path, in discovery order.
        limit: The limit in bytes the files were measured against.
    """

    files: list[str]
    rel_files: list[str]
    oversized: list[str]
    limit: int


def drop_oversized_files(
    files: Sequence[str],
    rel_files: Sequence[str],
    limit: int | str | None,
) -> SizeFilter:
    """Take every file larger than ``limit`` out of the target list.

    Args:
        files: Absolute paths of the files to scan.
        rel_files: The same files relative to Semgrep's working directory,
            index for index.
        limit: The ``max_target_bytes`` option, or None when unset.

    Returns:
        The kept files and the skipped ones.

    Raises:
        ValueError: If the two lists differ in length.
    """
    if len(files) != len(rel_files):
        raise ValueError("files and rel_files must pair up index for index")
    size_limit = parse_size(limit) if limit is not None else 0
    kept: list[tuple[str, str]] = []
    oversized: list[str] = []
    for absolute, relative in zip(files, rel_files, strict=True):
        if size_limit > 0 and _size(absolute) > size_limit:
            oversized.append(relative)
        else:
            kept.append((absolute, relative))
    return SizeFilter(
        files=[absolute for absolute, _ in kept],
        rel_files=[relative for _, relative in kept],
        oversized=oversized,
        limit=size_limit,
    )


def _size(path: str) -> int:
    """Return a file's size, or 0 when it cannot be read.

    Args:
        path: File to measure.

    Returns:
        Its size in bytes. A file that cannot be measured is kept, so Semgrep
        reports whatever is wrong with it.
    """
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _named(paths: Sequence[str]) -> str:
    """Name up to :data:`MAX_NOTE_FILES` paths and count the rest.

    Args:
        paths: Paths to name; at least one.

    Returns:
        The paths joined by commas, with ``and N more`` when capped.
    """
    shown = ", ".join(paths[:MAX_NOTE_FILES])
    rest = len(paths) - MAX_NOTE_FILES
    return f"{shown} and {rest} more" if rest > 0 else shown


def size_note(filtered: SizeFilter) -> ToolNote | None:
    """Describe the files skipped for size.

    Args:
        filtered: The filtered target list.

    Returns:
        A note for the result, or None when no file was skipped.
    """
    if not filtered.oversized:
        return None
    return ToolNote(
        summary=(
            f"skipped for size (over {filtered.limit} bytes): "
            f"{_named(filtered.oversized)}"
        ),
        message=(
            f"{len(filtered.oversized)} file(s) larger than max_target_bytes "
            f"({filtered.limit} bytes) not passed to semgrep: "
            f"{_named(filtered.oversized)}. Raise max_target_bytes, or set it "
            "to 0 to scan every file."
        ),
    )


def only_oversized_reason(filtered: SizeFilter) -> str:
    """Explain a skipped run whose every remaining file is over the limit.

    Args:
        filtered: The filtered target list; it holds no files.

    Returns:
        The skip reason, naming the files.
    """
    return (
        f"every file to scan is larger than max_target_bytes "
        f"({filtered.limit} bytes); not scanned: {_named(filtered.oversized)}"
    )
