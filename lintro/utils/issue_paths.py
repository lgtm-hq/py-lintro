"""Preserve native input names, compare files by destination across tool roots."""

from __future__ import annotations

import copy
import os
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Protocol, TypeVar


class _Located(Protocol):
    """A diagnostic carrying a file name."""

    file: str


FindingT = TypeVar("FindingT", bound=_Located)

_REMEMBERED: ContextVar[dict[str, str] | None] = ContextVar(
    "remembered_real_paths",
    default=None,
)


@contextmanager
def remembering_real_paths() -> Iterator[None]:
    """Resolve each path once inside the block, where no link may change.

    Yields:
        None: Context in which :func:`file_identity` reuses its answers.
    """
    token = _REMEMBERED.set({})
    try:
        yield
    finally:
        _REMEMBERED.reset(token)


def selected_path(file: str, cwd: str | os.PathLike[str] | None) -> str:
    """Anchor a tool input without following aliases used for exclusions."""
    if not file:
        return ""
    path = os.path.join(cwd or "", file)
    if not os.path.isabs(path):
        path = os.path.join(os.getcwd(), path)
    # A parent step traverses the symlink target. Resolve only that prefix.
    prefix, step, suffix = path.rpartition(f"{os.sep}..{os.sep}")
    if step:
        path = os.path.join(os.path.realpath(prefix + step), suffix)
    return os.path.normpath(path)


def file_identity(file: str, cwd: str | os.PathLike[str] | None = None) -> str:
    """Identify a file in its producer's directory, preserving absent names."""
    if not file:
        return ""
    path = os.path.join(cwd or os.getcwd(), file)
    remembered = _REMEMBERED.get()
    if remembered is None:
        return os.path.realpath(path)
    if path not in remembered:
        remembered[path] = os.path.realpath(path)
    return remembered[path]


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
    places = [
        (file_identity(issue.file, source), selected_path(issue.file, source))
        for issue in findings
    ]
    for key, path in places:
        reported[key].add(path)

    result: list[FindingT] = []
    for issue, (key, path) in zip(findings, places, strict=True):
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
