"""The config file mypy picks when lintro passes it none (#3830).

Mypy reads one config file. Without ``--config-file`` it takes the first
candidate it can use: ``mypy.ini``, ``.mypy.ini``, ``pyproject.toml`` and
``setup.cfg`` in the working directory, then in each parent up to the
repository root, then the per-user files. A ``pyproject.toml`` or
``setup.cfg`` without mypy settings is skipped, and so is a candidate that
does not parse.
"""

from __future__ import annotations

import configparser
import os
import tomllib
from collections.abc import Iterator, Mapping
from pathlib import Path

#: Names mypy reads whatever they hold, in its own order.
_OWN_NAMES: tuple[str, ...] = ("mypy.ini", ".mypy.ini")

#: Names mypy reads only when they carry mypy settings.
_SHARED_NAMES: tuple[str, ...] = ("pyproject.toml", "setup.cfg")

#: Directory entries that mark the repository root, where mypy stops climbing.
_REPOSITORY_MARKERS: tuple[str, ...] = (".git", ".hg")


def _candidates(start: Path) -> Iterator[Path]:
    """List the files mypy tries, in the order it tries them.

    Args:
        start: Directory mypy runs in.

    Yields:
        Path: Each candidate, existing or not.
    """
    directory = Path(os.path.abspath(start))
    for current in (directory, *directory.parents):
        for name in (*_OWN_NAMES, *_SHARED_NAMES):
            yield current / name
        if any(os.path.lexists(current / marker) for marker in _REPOSITORY_MARKERS):
            break
    config_home = os.environ.get("XDG_CONFIG_HOME")
    if config_home:
        yield Path(config_home) / "mypy" / "config"
    yield Path(os.path.expanduser("~/.config/mypy/config"))
    yield Path(os.path.expanduser("~/.mypy.ini"))


def _mypy_settings(path: Path) -> Mapping[str, object] | None:
    """Read the global mypy settings of one candidate.

    A file that cannot be read fails with ``OSError`` and one that is not
    UTF-8 with ``UnicodeDecodeError``. Neither is caught here: whether such a
    file names a cache directory is unknown.

    Args:
        path: An existing candidate file.

    Returns:
        The ``[mypy]`` section or ``[tool.mypy]`` table, empty for a
        ``mypy.ini`` without one. ``None`` when mypy skips the file: it does
        not parse, or it is a shared file without mypy settings.
    """
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".toml":
        try:
            tools = tomllib.loads(text).get("tool")
        except tomllib.TOMLDecodeError:
            return None
        table = tools.get("mypy") if isinstance(tools, dict) else None
        return table if isinstance(table, dict) else None
    parser = configparser.RawConfigParser()
    try:
        parser.read_string(text)
    except configparser.Error:
        return None
    if parser.has_section("mypy"):
        return dict(parser["mypy"])
    return None if path.name in _SHARED_NAMES else {}


def find_mypy_config(start: Path) -> tuple[Path, Mapping[str, object]] | None:
    """Find the config file mypy reads when it is given none.

    Only the candidates up to the one mypy picks are opened, so a file mypy
    never reaches is not read here either. A candidate mypy would open that
    cannot be read fails the search with ``OSError``, and one that is not
    UTF-8 with ``UnicodeDecodeError``; the caller decides what that means.

    Args:
        start: Directory mypy runs in.

    Returns:
        The file and its global mypy settings, or ``None`` when mypy finds
        no config.
    """
    for candidate in _candidates(start):
        if not os.path.exists(candidate):
            continue
        settings = _mypy_settings(candidate)
        if settings is not None:
            return candidate, settings
    return None
