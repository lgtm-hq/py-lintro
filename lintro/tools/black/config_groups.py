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
    """

    config: Path | None
    line_length: int | None
    files: list[str]
    rel_files: list[str]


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
    cache: dict[Path, Path | None],
) -> Path | None:
    """Return the configuration Black reads for files directly in a directory.

    Args:
        directory: Resolved directory of a file.
        cache: Answers already found, keyed by directory; extended here.

    Returns:
        The project's ``pyproject.toml`` or the user-level file, else None.
    """
    walked: list[Path] = []
    answer: Path | None = None
    for candidate in (directory, *directory.parents):
        if candidate in cache:
            answer = cache[candidate]
            break
        walked.append(candidate)
        if _marks_black_root(candidate) or candidate == candidate.parent:
            pyproject = candidate / "pyproject.toml"
            answer = pyproject if pyproject.is_file() else _user_config()
            break
    for visited in walked:
        cache[visited] = answer
    return answer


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
    if isinstance(value, str) and value.strip().isdecimal():
        return int(value)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    raise BlackConfigError(
        config,
        f"line-length must be an integer, not {value!r}",
        sample,
    )


def group_by_black_config(
    files: Sequence[str],
    rel_files: Sequence[str],
    *,
    explicit_length: int | None,
) -> list[BlackConfigGroup]:
    """Split a run's files by the configuration Black reads for each.

    Args:
        files: Absolute paths of the files to run Black on.
        rel_files: The same files relative to Black's cwd, in the same order.
        explicit_length: The length ``enforce`` or the ``line_length`` option
            gives Black on its command line, or None. It overrides every
            configuration, so the files stay one group and none is read.

    Returns:
        One group per distinct configuration, in first-seen order. A single
        group when ``explicit_length`` is set or every file shares a config.
        A configuration Black would read that is unusable raises
        :class:`BlackConfigError` from :func:`read_line_length`.
    """
    if explicit_length is not None:
        return [BlackConfigGroup(None, explicit_length, list(files), list(rel_files))]

    cache: dict[Path, Path | None] = {}
    members: dict[Path | None, tuple[list[str], list[str]]] = {}
    for file, rel in zip(files, rel_files, strict=True):
        config = _config_for_directory(Path(file).resolve().parent, cache)
        bucket = members.setdefault(config, ([], []))
        bucket[0].append(file)
        bucket[1].append(rel)
    return [
        BlackConfigGroup(
            config,
            None if config is None else read_line_length(config, group_files[0]),
            group_files,
            group_rel,
        )
        for config, (group_files, group_rel) in members.items()
    ]
