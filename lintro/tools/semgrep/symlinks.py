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
location outside the scan, and scanning it would override that choice.

A link is never dropped silently. After the scan, each dropped link is sorted
by what happened to its target, using only the ``paths.scanned`` that clean
Semgrep invocations reported: scanned, handed to Semgrep but not confirmed
scanned (Semgrep had no rule for its language, or its batch failed or never
ran), or not part of the scan at all. The result's note names the links in
each group.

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
    "LinkCoverage",
    "SymlinkFilter",
    "classify_links",
    "drop_symlinked_files",
    "only_links_reason",
    "symlink_note",
]

#: Links named in a list before the rest are counted as ``and N more``.
MAX_NOTE_LINKS: int = 5

_REFUSAL = "semgrep refuses a symbolic link as a scan target"


@dataclass(frozen=True)
class SymlinkFilter:
    """Semgrep's target list with file symlinks taken out.

    Attributes:
        files: Absolute paths of the files Semgrep is handed.
        rel_files: The same files relative to Semgrep's working directory.
        links: Each dropped link as its relative path and its fully resolved
            target, in discovery order.
    """

    files: list[str]
    rel_files: list[str]
    links: list[tuple[str, str]]

    @property
    def dropped(self) -> list[str]:
        """Return the dropped links' relative paths.

        Returns:
            The links, in discovery order.
        """
        return [link for link, _ in self.links]


@dataclass(frozen=True)
class LinkCoverage:
    """What the scan did with each dropped link's target.

    Attributes:
        dropped: Every dropped link, in discovery order.
        scanned: Links whose target a clean invocation reported scanning.
        unconfirmed: Links whose target was handed to Semgrep without a
            clean report of scanning it.
        uncovered: Links whose target was not handed to Semgrep at all.
    """

    dropped: list[str]
    scanned: list[str]
    unconfirmed: list[str]
    uncovered: list[str]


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
        The kept files and the dropped links.

    Raises:
        ValueError: If the two lists differ in length.
    """
    if len(files) != len(rel_files):
        raise ValueError("files and rel_files must pair up index for index")
    kept: list[tuple[str, str]] = []
    links: list[tuple[str, str]] = []
    for absolute, relative in zip(files, rel_files, strict=True):
        if os.path.islink(absolute):
            links.append((relative, os.path.realpath(absolute)))
        else:
            kept.append((absolute, relative))
    return SymlinkFilter(
        files=[absolute for absolute, _ in kept],
        rel_files=[relative for _, relative in kept],
        links=links,
    )


def classify_links(
    filtered: SymlinkFilter,
    *,
    cwd: str,
    scanned: Sequence[str] | None,
) -> LinkCoverage:
    """Sort the dropped links by what the finished scan did with their targets.

    Args:
        filtered: The filtered target list the scan was given.
        cwd: Directory Semgrep ran from; reported paths are relative to it.
        scanned: ``paths.scanned`` from the clean invocations only, or None
            when no clean report says what was scanned. None confirms nothing.

    Returns:
        The links grouped by their target's coverage.
    """
    handed = {os.path.realpath(path) for path in filtered.files}
    confirmed = {os.path.realpath(os.path.join(cwd, path)) for path in scanned or ()}
    return LinkCoverage(
        dropped=filtered.dropped,
        scanned=[link for link, target in filtered.links if target in confirmed],
        unconfirmed=[
            link
            for link, target in filtered.links
            if target not in confirmed and target in handed
        ],
        uncovered=[
            link
            for link, target in filtered.links
            if target not in confirmed and target not in handed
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


def _summary(coverage: LinkCoverage) -> str:
    """Build the summary-table text: the capped links and the gaps.

    Args:
        coverage: The classified links; at least one was dropped.

    Returns:
        The dropped links, then those whose target was not scanned and
        those whose scan is unconfirmed.
    """
    parts = [f"symlinks not passed to semgrep: {_named(coverage.dropped)}"]
    if coverage.uncovered:
        parts.append(f"target not scanned: {_named(coverage.uncovered)}")
    if coverage.unconfirmed:
        parts.append(f"target scan unconfirmed: {_named(coverage.unconfirmed)}")
    return "; ".join(parts)


def symlink_note(coverage: LinkCoverage) -> ToolNote | None:
    """Describe the symlinked files Semgrep was not handed.

    Args:
        coverage: The links, classified after the scan.

    Returns:
        A note for the result, or None when no link was dropped.
    """
    if not coverage.dropped:
        return None
    sentences = [
        f"{len(coverage.dropped)} symlinked file(s) not passed to semgrep, "
        f"because {_REFUSAL}: {_named(coverage.dropped)}.",
    ]
    if coverage.scanned:
        sentences.append(
            f"Target scanned under its own path ({len(coverage.scanned)}): "
            f"{_named(coverage.scanned)}.",
        )
    if coverage.unconfirmed:
        sentences.append(
            "Target handed to semgrep, but no clean semgrep report lists it as "
            "scanned (no rule for its language, or its batch failed or did not "
            f"run) ({len(coverage.unconfirmed)}): {_named(coverage.unconfirmed)}.",
        )
    if coverage.uncovered:
        sentences.append(
            "Not checked anywhere in this run, because the target is not part "
            f"of the scan ({len(coverage.uncovered)}): "
            f"{_named(coverage.uncovered)}.",
        )
    return ToolNote(summary=_summary(coverage), message=" ".join(sentences))


def only_links_reason(filtered: SymlinkFilter) -> str:
    """Explain a skipped run whose every discovered file is a symlink.

    Args:
        filtered: The filtered target list; it holds no files.

    Returns:
        The skip reason, naming the links.
    """
    return (
        f"every discovered file is a symlink and {_REFUSAL}; not scanned: "
        f"{_named(filtered.dropped)}"
    )
