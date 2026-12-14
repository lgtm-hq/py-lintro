"""Keep symlinked files out of Semgrep's target list (#3654).

Lintro names every discovered file on Semgrep's command line. Semgrep 1.189.0
rejects a symbolic link named that way as a scanning root::

    Invalid scanning root: src/link_to_app.py is a symbolic link.
      Semgrep skips symbolic links to avoid scanning the same file twice.

It then exits 2 with an empty ``results`` list, so one link stops the scan of
every other file in its invocation. Run on a directory, Semgrep skips the same
link without a word.

Lintro therefore drops a file symlink before the command is built, which is
what Semgrep does natively, rather than scanning the link's target in its
place: a link inside the project normally points at a file discovery already
lists, so the target is scanned once under its own path; a target discovery
left out was left out by an exclude, the file patterns, ``--diff`` or a
location outside the scan, and scanning it would override that choice. A link
is never dropped silently: the result carries a note naming the dropped links
and, separately, those whose target this run does not scan.

Only the last path component matters. Semgrep accepts a file reached through
a symlinked directory (``linkdir/app.py``), and discovery already leaves out
dangling links and never descends into directory links.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass

from lintro.utils.tool_metadata import ToolNote

__all__ = [
    "MAX_NOTE_LINKS",
    "SYMLINK_NOTE_SUMMARY",
    "SymlinkFilter",
    "drop_symlinked_files",
    "symlink_note",
]

#: Links named in the note before the rest are counted as ``and N more``.
MAX_NOTE_LINKS: int = 5

#: The note's summary-table text.
SYMLINK_NOTE_SUMMARY: str = "symlinked files not passed to semgrep"


@dataclass(frozen=True)
class SymlinkFilter:
    """Semgrep's target list with file symlinks taken out.

    Attributes:
        files: Absolute paths of the files Semgrep is handed.
        rel_files: The same files relative to Semgrep's working directory.
        dropped: Dropped links, as relative paths, in discovery order.
        unscanned: The dropped links whose target is not one of ``files``,
            so this run checks their content nowhere.
    """

    files: list[str]
    rel_files: list[str]
    dropped: list[str]
    unscanned: list[str]


def drop_symlinked_files(
    files: Sequence[str],
    rel_files: Sequence[str],
) -> SymlinkFilter:
    """Take every symbolic link out of a discovered file list.

    Args:
        files: Absolute paths of the discovered files.
        rel_files: The same files relative to Semgrep's working directory,
            index for index.

    Returns:
        The kept files and the dropped links. A link counts as scanned
        elsewhere when, fully resolved, it is the same file as a kept entry.

    Raises:
        ValueError: If the two lists differ in length.
    """
    if len(files) != len(rel_files):
        raise ValueError("files and rel_files must pair up index for index")
    kept: list[tuple[str, str]] = []
    links: list[tuple[str, str]] = []
    for absolute, relative in zip(files, rel_files, strict=True):
        (links if os.path.islink(absolute) else kept).append((absolute, relative))
    scanned = {os.path.realpath(absolute) for absolute, _ in kept}
    return SymlinkFilter(
        files=[absolute for absolute, _ in kept],
        rel_files=[relative for _, relative in kept],
        dropped=[relative for _, relative in links],
        unscanned=[
            relative
            for absolute, relative in links
            if os.path.realpath(absolute) not in scanned
        ],
    )


def _named(paths: Sequence[str]) -> str:
    """Name up to :data:`MAX_NOTE_LINKS` paths and count the rest.

    Args:
        paths: Paths to name; at least one.

    Returns:
        The paths joined by commas, with ``and N more`` when capped.
    """
    shown = ", ".join(paths[:MAX_NOTE_LINKS])
    rest = len(paths) - MAX_NOTE_LINKS
    return f"{shown} and {rest} more" if rest > 0 else shown


def symlink_note(dropped: SymlinkFilter) -> ToolNote | None:
    """Describe the symlinked files Semgrep was not handed.

    Args:
        dropped: The filtered target list.

    Returns:
        A note for the result, or None when no link was dropped.
    """
    if not dropped.dropped:
        return None
    message = (
        f"{len(dropped.dropped)} symlinked file(s) not passed to semgrep, which "
        f"refuses a symbolic link as a scan target: {_named(dropped.dropped)}."
    )
    if dropped.unscanned:
        message += (
            " Not checked anywhere in this run, because the target is not "
            f"scanned ({len(dropped.unscanned)}): {_named(dropped.unscanned)}."
        )
    else:
        message += " Each one's target is scanned under its own path."
    return ToolNote(summary=SYMLINK_NOTE_SUMMARY, message=message)
