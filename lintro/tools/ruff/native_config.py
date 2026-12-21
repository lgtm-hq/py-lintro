"""The Ruff config files one run reads, for the unified cache root (#3830).

Ruff reads a config per file, not per run: the closest directory above the
file that holds one. A file with none above it falls back to the config
closest to the directory Ruff runs in, then to the per-user config. Each
config can pull in others through ``extend``.

``RUFF_CACHE_DIR`` overrides a ``cache-dir`` in every one of them, so lintro
has to know all of them before it sets the variable.
"""

from __future__ import annotations

import os
import tomllib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from lintro.utils.native_cache import user_config_files

#: Config file names in the order Ruff looks for them in one directory.
RUFF_CONFIG_NAMES: tuple[str, ...] = (".ruff.toml", "ruff.toml", "pyproject.toml")

_PYPROJECT: str = "pyproject.toml"


@dataclass(frozen=True)
class RuffRunConfigs:
    """What the Ruff configs of one run say about its cache.

    Attributes:
        files: Every config file Ruff reads for the run's files, including
            the ones reached through ``extend``, in a stable order.
        sets_cache_dir: One of them names a ``cache-dir``.
        inferred_targets: The ``requires-python`` Ruff infers its target
            version from, one entry per config that names no
            ``target-version``.
    """

    files: tuple[Path, ...]
    sets_cache_dir: bool
    inferred_targets: tuple[str, ...]


@dataclass
class _Documents:
    """TOML documents read during one resolution, each file read once.

    Attributes:
        parsed: Parsed documents by path. A file that cannot be read or
            parsed is an empty document.
    """

    parsed: dict[Path, dict[str, object]] = field(default_factory=dict)

    def document(self, path: Path) -> dict[str, object]:
        """Read a TOML file.

        Args:
            path: The file.

        Returns:
            The parsed document, empty when it cannot be read or parsed.
        """
        if path not in self.parsed:
            try:
                self.parsed[path] = tomllib.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self.parsed[path] = {}
        return self.parsed[path]

    def ruff_table(self, path: Path) -> dict[str, object] | None:
        """Read the Ruff settings of a config file.

        Args:
            path: A Ruff config file.

        Returns:
            ``[tool.ruff]`` of a ``pyproject.toml``, or ``None`` when it has
            none and Ruff therefore skips it. The whole document of any
            other file.
        """
        document = self.document(path)
        if path.name != _PYPROJECT:
            return document
        tools = document.get("tool")
        table = tools.get("ruff") if isinstance(tools, dict) else None
        return table if isinstance(table, dict) else None

    def requires_python(self, start: Path) -> str | None:
        """Find the ``requires-python`` Ruff falls back to for a directory.

        Args:
            start: Directory of the config, or the run directory when no
                project config applies.

        Returns:
            ``[project].requires-python`` of the closest ``pyproject.toml``
            that has one, in ``start`` or above it, or ``None``.
        """
        for directory in (start, *start.parents):
            project = self.document(directory / _PYPROJECT).get("project")
            requires = (
                project.get("requires-python") if isinstance(project, dict) else None
            )
            if isinstance(requires, str):
                return requires
        return None


def _directory_config(directory: Path, documents: _Documents) -> Path | None:
    """Pick the config Ruff reads from one directory.

    Args:
        directory: Directory to look in.
        documents: Documents read so far.

    Returns:
        The first of ``.ruff.toml``, ``ruff.toml`` and a ``pyproject.toml``
        with a ``[tool.ruff]`` table, or ``None``.
    """
    for name in RUFF_CONFIG_NAMES:
        candidate = directory / name
        if candidate.is_file() and documents.ruff_table(candidate) is not None:
            return candidate
    return None


def _closest_config(
    directory: Path,
    documents: _Documents,
    closest: dict[Path, Path | None],
) -> Path | None:
    """Find the config that governs the files of one directory.

    Args:
        directory: Directory holding files Ruff checks.
        documents: Documents read so far.
        closest: Answers for the directories already walked, updated here.

    Returns:
        The config in the closest directory at or above ``directory``, or
        ``None`` when none has one.
    """
    walked: list[Path] = []
    found: Path | None = None
    for current in (directory, *directory.parents):
        if current in closest:
            found = closest[current]
            break
        walked.append(current)
        found = _directory_config(current, documents)
        if found is not None:
            break
    closest.update(dict.fromkeys(walked, found))
    return found


def _extend_chain(config: Path, documents: _Documents) -> Iterator[Path]:
    """Follow a config's ``extend`` settings.

    Ruff expands ``~`` and environment variables in ``extend`` and resolves
    a relative value against the directory of the file that names it.

    Args:
        config: A Ruff config file.
        documents: Documents read so far.

    Yields:
        Path: ``config``, then each file it inherits from, nearest first.
    """
    seen: set[Path] = set()
    current: Path | None = config
    while current is not None and current not in seen:
        seen.add(current)
        yield current
        extend = (documents.ruff_table(current) or {}).get("extend")
        if not isinstance(extend, str):
            return
        target = os.path.expandvars(os.path.expanduser(extend))
        current = Path(os.path.normpath(current.parent / target))


def ruff_run_configs(files: Sequence[str], cwd: str) -> RuffRunConfigs:
    """Resolve the Ruff configs behind one run's files.

    A ``cache-dir`` in a config nothing in the run reads, for example a
    per-user config a project config shadows, is not reported.

    Args:
        files: Files Ruff is handed.
        cwd: Directory Ruff runs in.

    Returns:
        The config files, whether one of them sets the cache directory, and
        the ``requires-python`` values Ruff infers a target version from.
    """
    documents = _Documents()
    closest: dict[Path, Path | None] = {}
    run_directory = Path(os.path.abspath(cwd))
    fallback = _closest_config(run_directory, documents, closest)
    # No symlink is resolved: Ruff walks up from the path it was given.
    directories = sorted({Path(os.path.abspath(name)).parent for name in files})
    roots: dict[Path | None, None] = {}
    for directory in directories:
        roots[_closest_config(directory, documents, closest) or fallback] = None

    read: dict[Path, None] = {}
    targets: list[str] = []
    for root in sorted(roots, key=lambda config: (config is None, str(config))):
        # Where no project config applies, Ruff reads the per-user one and
        # infers its target from the directory it runs in.
        heads = (
            user_config_files("ruff", RUFF_CONFIG_NAMES) if root is None else (root,)
        )
        start = run_directory if root is None else root.parent
        chain = [member for head in heads for member in _extend_chain(head, documents)]
        read.update(dict.fromkeys(chain))
        if not any(_names(config, "target-version", documents) for config in chain):
            targets.append(documents.requires_python(start) or "")
    return RuffRunConfigs(
        files=tuple(read),
        sets_cache_dir=any(_names(config, "cache-dir", documents) for config in read),
        inferred_targets=tuple(targets),
    )


def _names(config: Path, setting: str, documents: _Documents) -> bool:
    """Tell whether a Ruff config names a setting.

    Args:
        config: A Ruff config file.
        setting: Top-level Ruff setting.
        documents: Documents read so far.

    Returns:
        True when the config's Ruff settings hold ``setting``.
    """
    return setting in (documents.ruff_table(config) or {})
