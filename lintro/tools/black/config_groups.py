"""Group files by the configuration Black itself discovers for them (#3079).

Black reads one configuration file per invocation. It takes the common parent
of the files it is given, walks up to the first directory holding ``.git``,
``.hg`` or a ``pyproject.toml`` with a ``[tool.black]`` table (or one it cannot
parse), and reads the ``pyproject.toml`` there; with none, it reads the
user-level file. So a nested project's ``[tool.black] line-length`` only takes
effect when the project's files are the whole invocation.

Lintro runs Black, and the E501 supplement that checks the lines Black cannot
wrap, once per distinct configuration, so both measure the same length. An
explicit length (``enforce.line_length`` or the ``line_length`` option) is
passed to Black on the command line, overrides every file, and needs no
discovery.
"""

from __future__ import annotations

import os
import sys
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class BlackConfigError(ValueError):
    """A configuration Black would read cannot be used.

    Attributes:
        config: The file that could not be read or holds an unusable value.
        reason: What is wrong with it.
        sample: One input file Black reads that configuration for.
    """

    config: Path
    reason: str
    sample: str

    def __init__(self, config: Path, reason: str, sample: str) -> None:
        """Record which file is unusable and why.

        Args:
            config: The configuration file.
            reason: What is wrong with it.
            sample: One input file Black reads ``config`` for.
        """
        super().__init__(f"{config}: {reason}")
        self.config = config
        self.reason = reason
        self.sample = sample

    def message(self) -> str:
        """Describe the failure for a tool result.

        Returns:
            A sentence naming the file, the problem and an input it affects.
        """
        return (
            f"Black configuration {self.config} cannot be used: {self.reason}. "
            f"Black reads it for {self.sample}; fix it, or set line_length "
            "explicitly (enforce.line_length or --tool-options "
            "black:line_length=N) so Black ignores its value."
        )


@dataclass(frozen=True)
class BlackConfigGroup:
    """Files that Black reads one configuration for.

    Attributes:
        config: The file Black reads for these files, or None when it finds
            none. Informational: Black rediscovers it from the files.
        line_length: The length Black formats these files at and the E501
            supplement must use, or None when the configuration sets none and
            the supplement reads its own.
        files: Absolute paths of the files.
        rel_files: The same files as passed to Black, relative to its cwd.
        drop_length_flag: Whether Black must not be given an inherited
            ``--line-length``, so it reads this nested project's own value.
    """

    config: Path | None
    line_length: int | None
    files: list[str]
    rel_files: list[str]
    drop_length_flag: bool = False


def _user_config() -> Path | None:
    """Return the user-level Black file, as Black looks it up.

    Returns:
        The file when it exists and is accessible, else None.
    """
    try:
        if sys.platform == "win32":
            path = Path.home() / ".black"
        else:
            root = os.environ.get("XDG_CONFIG_HOME", "~/.config")
            path = Path(root).expanduser() / "black"
        path = path.resolve()
        return path if path.is_file() else None
    except (PermissionError, RuntimeError, OSError):
        return None


def _marks_black_root(directory: Path) -> bool:
    """Tell whether Black stops its upward search at ``directory``.

    Args:
        directory: Directory to test.

    Returns:
        True for a ``.git`` entry, a ``.hg`` directory, or a ``pyproject.toml``
        that has a ``[tool.black]`` table or cannot be parsed.
    """
    if (directory / ".git").exists() or (directory / ".hg").is_dir():
        return True
    pyproject = directory / "pyproject.toml"
    if not pyproject.is_file():
        return False
    try:
        with pyproject.open("rb") as handle:
            tool = tomllib.load(handle).get("tool", {})
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return True
    return isinstance(tool, dict) and "black" in tool


def _config_for_directory(
    directory: Path,
    cache: dict[Path, tuple[Path, Path | None]],
) -> tuple[Path, Path | None]:
    """Return the project root and configuration Black uses for a directory.

    Args:
        directory: Resolved directory of a file.
        cache: Answers already found, keyed by directory; extended here.

    Returns:
        The directory where Black's upward search stops, and the project's
        ``pyproject.toml`` there, else the user-level file, else None.
    """
    walked: list[Path] = []
    found: tuple[Path, Path | None] = (directory, None)
    for candidate in (directory, *directory.parents):
        if candidate in cache:
            found = cache[candidate]
            break
        walked.append(candidate)
        if _marks_black_root(candidate) or candidate == candidate.parent:
            pyproject = candidate / "pyproject.toml"
            found = (candidate, pyproject if pyproject.is_file() else _user_config())
            break
    for visited in walked:
        cache[visited] = found
    return found


def _black_table(config: Path, sample: str) -> dict[str, Any]:
    """Read the ``[tool.black]`` table the way Black does.

    Args:
        config: Configuration file Black reads.
        sample: An input file Black reads it for.

    Returns:
        The table with ``-`` in keys normalised to ``_``, empty when absent.

    Raises:
        BlackConfigError: If the file cannot be parsed or the table is not one.
    """
    try:
        with config.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise BlackConfigError(config, f"cannot be parsed ({error})", sample) from error
    tool = data.get("tool", {})
    table = tool.get("black", {}) if isinstance(tool, dict) else {}
    if not isinstance(table, dict):
        raise BlackConfigError(config, "[tool.black] is not a table", sample)
    return {key.replace("--", "").replace("-", "_"): v for key, v in table.items()}


def read_line_length(config: Path, sample: str) -> int | None:
    """Read the ``line-length`` Black takes from a configuration file.

    Args:
        config: Configuration file Black reads.
        sample: An input file Black reads it for.

    Returns:
        The configured length, or None when the file sets none.

    Raises:
        BlackConfigError: If the file or its ``line-length`` is unusable.
    """
    value = _black_table(config, sample).get("line_length")
    if value is None:
        return None
    if isinstance(value, str):
        # Black hands the string to Click, which calls ``int()``: "+100" works.
        try:
            return int(value)
        except ValueError:
            pass
    elif isinstance(value, int) and not isinstance(value, bool):
        return value
    raise BlackConfigError(
        config,
        f"line-length must be an integer, not {value!r}",
        sample,
    )


def _same_file(first: Path | None, second: Path | None) -> bool:
    """Tell whether two paths name one existing file.

    Args:
        first: A path, or None.
        second: A path, or None.

    Returns:
        True when both are set and resolve to the same location.
    """
    if first is None or second is None:
        return False
    try:
        return first.resolve() == second.resolve()
    except OSError:
        return False


def group_by_black_config(
    files: Sequence[str],
    rel_files: Sequence[str],
    *,
    explicit_length: int | None,
    inherited_length: int | None = None,
    loaded_pyproject: Path | None = None,
) -> list[BlackConfigGroup]:
    """Split a run's files by the configuration Black reads for each.

    Black formats at the length of the configuration it reads. The E501
    supplement takes that length only for a nested project's configuration,
    which lintro never loads. The ``pyproject.toml`` lintro loaded for the run
    and the user-level file keep their long-standing behaviour: the supplement
    reads Ruff's own configuration unless an option carries the length, and an
    inherited option length still applies to them.

    Files whose configuration is a fallback (no project ``pyproject.toml``, so
    none or the user-level file) are also split by the project root Black
    stops at: Black reads each root's own, absent, configuration for them
    alone, but a parent's table once they share an invocation.

    Args:
        files: Absolute paths of the files to run Black on.
        rel_files: The same files relative to Black's cwd, in the same order.
        explicit_length: The length ``enforce`` or the ``line_length`` option
            gives Black on its command line, or None. It overrides every
            configuration, so the files stay one group and none is read.
        inherited_length: A length config loading took from the loaded
            ``[tool.black]``, which nobody asked lintro for. It still applies
            to files outside a nested project, as before, and gives way to a
            nested project's own configuration.
        loaded_pyproject: The ``pyproject.toml`` lintro loaded for the run.

    Returns:
        One group per distinct configuration, in first-seen order. A single
        group when ``explicit_length`` is set or every file shares a config.
        A configuration Black would read that is unusable raises
        :class:`BlackConfigError` from :func:`read_line_length`.
    """
    if explicit_length is not None:
        return [BlackConfigGroup(None, explicit_length, list(files), list(rel_files))]

    cache: dict[Path, tuple[Path, Path | None]] = {}
    members: dict[tuple[Path | None, Path | None], tuple[list[str], list[str]]] = {}
    for file, rel in zip(files, rel_files, strict=True):
        root, config = _config_for_directory(Path(file).resolve().parent, cache)
        project = config is not None and config.parent == root
        bucket = members.setdefault((config, None if project else root), ([], []))
        bucket[0].append(file)
        bucket[1].append(rel)
    groups: list[BlackConfigGroup] = []
    for (config, _root), (group_files, group_rel) in members.items():
        length = inherited_length
        nested = False
        if config is not None:
            read = read_line_length(config, group_files[0])
            nested = config.name == "pyproject.toml" and not _same_file(
                config,
                loaded_pyproject,
            )
            if nested:
                length = read
        groups.append(
            BlackConfigGroup(
                config,
                length,
                group_files,
                group_rel,
                drop_length_flag=nested and inherited_length is not None,
            ),
        )
    return groups
