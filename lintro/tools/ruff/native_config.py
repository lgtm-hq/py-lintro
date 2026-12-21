"""The Ruff config files one run reads, for the unified cache root (#3830).

Ruff reads a config per file, not per run: the closest directory above the
file that holds one. A file with none above it falls back to the config
closest to the directory Ruff runs in, then to the one per-user config. Each
config can pull in others through ``extend``.

``RUFF_CACHE_DIR`` overrides a ``cache-dir`` in every one of them, so lintro
has to know all of them before it sets the variable.
"""

from __future__ import annotations

import os
import sys
import tomllib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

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
            version from, one entry per config whose target no
            ``target-version`` settles. The entry is empty where Ruff finds
            nothing to infer from.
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

    def own_requires_python(self, config: Path) -> str | None:
        """Read the ``requires-python`` a config file carries itself.

        Args:
            config: A Ruff config file.

        Returns:
            ``[project].requires-python`` of a ``pyproject.toml``, or
            ``None`` when it has none. Always ``None`` for any other file.
        """
        if config.name != _PYPROJECT:
            return None
        project = self.document(config).get("project")
        requires = project.get("requires-python") if isinstance(project, dict) else None
        return requires if isinstance(requires, str) else None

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
            requires = self.own_requires_python(directory / _PYPROJECT)
            if requires is not None:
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


def _user_config() -> Path | None:
    """Pick the per-user config Ruff reads when no project config applies.

    Ruff looks in one directory: ``ruff`` under ``%APPDATA%`` on Windows,
    elsewhere under ``$XDG_CONFIG_HOME`` when that variable holds an absolute
    path and under ``~/.config`` otherwise. It takes the first of its config
    names there, and a ``pyproject.toml`` needs no ``[tool.ruff]`` table to
    count.

    Returns:
        The one file Ruff reads, or ``None``. A file another name shadows,
        and a file in any other directory, is never returned.
    """
    if sys.platform == "win32":
        home = os.environ.get("APPDATA") or "~/AppData/Roaming"
    else:
        home = os.environ.get("XDG_CONFIG_HOME", "")
        if not os.path.isabs(home):
            home = "~/.config"
    directory = Path(os.path.expanduser(home)) / "ruff"
    for name in RUFF_CONFIG_NAMES:
        candidate = directory / name
        if candidate.is_file():
            return candidate
    return None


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


def _chain_target(
    chain: Sequence[Path],
    documents: _Documents,
) -> tuple[str, ...] | None:
    """Find what settles the target version within one ``extend`` chain.

    Ruff settles each config on its own before it merges them: a
    ``pyproject.toml`` that names no ``target-version`` infers one from its
    own ``[project].requires-python``. The nearest config with a target then
    wins, so a base config's ``target-version`` does not reach past a
    ``requires-python`` in a file that extends it.

    Args:
        chain: A config and the files it inherits from, nearest first.
        documents: Documents read so far.

    Returns:
        Empty when a ``target-version`` settles it, which the hashed config
        already carries. The ``requires-python`` the target is inferred from
        otherwise. ``None`` when no config in the chain settles it.
    """
    for config in chain:
        if _names(config, "target-version", documents):
            return ()
        requires = documents.own_requires_python(config)
        if requires is not None:
            return (requires,)
    return None


def ruff_run_configs(files: Sequence[str], cwd: str) -> RuffRunConfigs:
    """Resolve the Ruff configs behind one run's files.

    A ``cache-dir`` in a config nothing in the run reads is not reported:
    neither one in a per-user config a project config shadows, nor one in a
    per-user file Ruff passes over for another.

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
        # Where no project config applies, Ruff reads the one per-user config.
        head = _user_config() if root is None else root
        chain = list(_extend_chain(head, documents)) if head is not None else []
        read.update(dict.fromkeys(chain))
        project = documents.requires_python(
            run_directory if root is None else root.parent,
        )
        if root is None and project is not None:
            # The ``requires-python`` of the project Ruff runs in wins over
            # everything the per-user config says about the target.
            targets.append(project)
            continue
        settled = _chain_target(chain, documents)
        targets.extend((project or "",) if settled is None else settled)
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
