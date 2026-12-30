"""Preserve native input names, compare files by destination across tool roots."""

from __future__ import annotations

import copy
import os
from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import Protocol, TypeVar


class _Located(Protocol):
    """A diagnostic carrying a file name."""

    file: str


FindingT = TypeVar("FindingT", bound=_Located)


def selected_path(file: str, cwd: str | os.PathLike[str] | None) -> str:
    """Anchor a tool input without following aliases used for exclusions."""
    if not file:
        return ""
    path = os.path.join(os.getcwd(), cwd or "", file)
    # A parent step traverses the symlink target. Resolve only that prefix.
    prefix, step, suffix = path.rpartition(f"{os.sep}..{os.sep}")
    if step:
        path = os.path.join(os.path.realpath(prefix + step), suffix)
    return os.path.normpath(path)


def file_identity(file: str, cwd: str | os.PathLike[str] | None = None) -> str:
    """Identify a file in its producer's directory, preserving absent names."""
    return os.path.realpath(os.path.join(cwd or os.getcwd(), file)) if file else ""


def unmeasured_pairs(
    pairs: Iterable[tuple[str, str]],
    cwd: str | os.PathLike[str] | None,
) -> set[tuple[str, str]]:
    """Index the producer's skipped file/rule pairs once per check."""
    return {(file_identity(file, cwd), code) for file, code in pairs}


def respell_findings(
    findings: Sequence[FindingT],
    *,
    cwd: str | None,
    known: Iterable[_Located],
    known_cwd: str | None,
) -> list[FindingT]:
    """Publish findings under the original report's directory and names.

    A unique selection can be recovered even when a nested check emitted
    the target's real path. If multiple aliases occur in either report, keep
    their individual names so the JSON issue union cannot collapse them.
    """
    source = cwd or known_cwd
    moved = file_identity(".", source) != file_identity(".", known_cwd)
    names: dict[str, dict[str, str]] = defaultdict(dict)
    for issue in known:
        names[file_identity(issue.file, known_cwd)][
            selected_path(issue.file, known_cwd)
        ] = issue.file
    reported: dict[str, set[str]] = defaultdict(set)
    for issue in findings:
        reported[file_identity(issue.file, source)].add(
            selected_path(issue.file, source),
        )

    result: list[FindingT] = []
    for issue in findings:
        key = file_identity(issue.file, source)
        path = selected_path(issue.file, source)
        choices = names[key]
        if len(choices) == len(reported[key]) == 1:
            name = next(iter(choices.values()))
        else:
            name = choices.get(path, path if moved else issue.file)
        if name != issue.file:
            issue = copy.copy(issue)
            issue.file = name
        result.append(issue)
    return result
