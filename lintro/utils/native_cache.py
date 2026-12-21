"""One cache root for the native caches of the tools lintro runs (#3830).

``--cache-dir`` or ``LINTRO_CACHE_DIR`` names a root. A tool whose own cache
directory lintro can set is pointed at ``<root>/<tool>/<fingerprint>/``. The
fingerprint hashes the platform, the runtime, the tool version and the tool's
effective configuration, so runs that differ in any of them never share a
directory.

A cache only ever saves time. Lintro reads no result from one, every tool
validates its own entries, and a tool is left on its default cache whenever a
route cannot be made safely. A cache location the user gave the tool itself
(its lintro option, its config file or its environment variable) always wins.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import platform
import re
import stat
import sys
import tomllib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

# Environment variable naming the cache root. ``--cache-dir`` wins over it.
CACHE_DIR_ENV: str = "LINTRO_CACHE_DIR"

# Bumped when the layout or the fingerprint inputs change, so directories
# written under an older scheme are never reused.
LAYOUT_VERSION: int = 1

# Hex characters of the fingerprint used as the directory name.
FINGERPRINT_LENGTH: int = 16

# Tool names that are safe as one path component.
_TOOL_COMPONENT = re.compile(r"[a-z0-9][a-z0-9_-]*")


@dataclass(frozen=True)
class NativeCache:
    """How one tool's own cache is located and what its entries depend on.

    Attributes:
        env_var: Environment variable the tool reads its cache directory from.
        overridden: The user set the cache location through the tool's lintro
            option or the tool's own config file.
        config_files: Config files the tool reads for this run, nearest first.
        python_hosted: The tool runs on Python, so its cache depends on the
            interpreter's ``major.minor``.
        keyed: Further values the tool's cache entries depend on that the
            hashed part of no config file carries, in a stable order. Ruff's
            are the ``requires-python`` it infers its target version from.
    """

    env_var: str
    overridden: bool = False
    config_files: tuple[Path, ...] = ()
    python_hosted: bool = False
    keyed: tuple[str, ...] = ()


@dataclass(frozen=True)
class CacheRoute:
    """Directory under the cache root that one tool run is pointed at.

    Attributes:
        env_var: Environment variable that carries the directory to the tool.
        path: ``<root>/<tool>/<fingerprint>``.
    """

    env_var: str
    path: Path


def resolve_cache_root(value: str) -> Path:
    """Validate a cache root and return it as an absolute path.

    Args:
        value: The value of ``--cache-dir`` or ``LINTRO_CACHE_DIR``.

    Returns:
        The root with ``~`` expanded and symlinks resolved.

    Raises:
        ValueError: The value is empty, holds a null byte, starts with a
            ``~`` that cannot be expanded, is the filesystem root, names
            something that is not a directory, or cannot be looked up, for
            example below a directory the user may not search.
    """
    if not value.strip():
        raise ValueError("it is empty; name a directory or leave it unset")
    if "\0" in value:
        raise ValueError("it contains a null byte")
    expanded = os.path.expanduser(value)
    if expanded.startswith("~"):
        raise ValueError(f"cannot expand the home directory in {value!r}")
    # One ``stat`` instead of ``Path.exists()`` and ``Path.is_dir()``: on
    # Python 3.11 to 3.13 those raise for a root below a directory the user
    # may not search, and no caller expects anything but ``ValueError``.
    try:
        root = Path(os.path.realpath(expanded))
        occupied = _is_not_a_directory(root)
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        raise ValueError(f"cannot look up {value!r}: {reason}") from exc
    if root == Path(root.anchor):
        raise ValueError(f"{value!r} is the filesystem root")
    if occupied:
        raise ValueError(f"{value!r} exists and is not a directory")
    return root


def _is_not_a_directory(path: Path) -> bool:
    """Tell whether something other than a directory is at a path.

    A path that cannot be looked up, for example because a parent is not
    searchable or is not a directory, fails with the ``OSError`` of the
    lookup.

    Args:
        path: Path to look up, following symlinks.

    Returns:
        True for a file or anything else that is not a directory. False for
        a directory and for a path nothing is at yet.
    """
    try:
        return not stat.S_ISDIR(os.stat(path).st_mode)
    except FileNotFoundError:
        return False


def active_cache_root() -> Path | None:
    """Return the cache root this run uses, read from ``LINTRO_CACHE_DIR``.

    ``lintro check`` and ``lintro format`` validate the value up front and
    exit on a bad one. Every other entry point reaches this reader, which
    leaves the tools on their default caches instead of failing a run.

    Returns:
        The root, or ``None`` when the variable is unset or its value is
        refused.
    """
    value = os.environ.get(CACHE_DIR_ENV)
    if value is None:
        return None
    try:
        return resolve_cache_root(value)
    except ValueError as exc:
        logger.warning(f"Ignoring {CACHE_DIR_ENV}: {exc}")
        return None


@contextlib.contextmanager
def cache_root_override(root: Path | None) -> Iterator[None]:
    """Apply a validated cache root to one run.

    The root travels in ``LINTRO_CACHE_DIR`` so worker threads read it, and
    the previous value is restored afterwards so an in-process caller never
    inherits it.

    Args:
        root: Root from :func:`resolve_cache_root`, or ``None`` to change
            nothing.

    Yields:
        None: The run executes inside the override.
    """
    if root is None:
        yield
        return
    previous = os.environ.get(CACHE_DIR_ENV)
    os.environ[CACHE_DIR_ENV] = str(root)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(CACHE_DIR_ENV, None)
        else:
            os.environ[CACHE_DIR_ENV] = previous


def native_config_files(start: Path, names: Sequence[str]) -> tuple[Path, ...]:
    """Find a tool's config files in a directory and its ancestors.

    Args:
        start: Directory the tool runs in.
        names: Config file names the tool reads.

    Returns:
        Every match, nearest directory first.
    """
    directory = start.resolve()
    return tuple(
        candidate
        for parent in (directory, *directory.parents)
        for name in names
        if (candidate := parent / name).is_file()
    )


def user_config_files(tool: str, names: Sequence[str]) -> tuple[Path, ...]:
    """Find a tool's config files in the per-user config directories.

    Args:
        tool: Directory name the tool uses there.
        names: Config file names the tool reads.

    Returns:
        Every match under ``$XDG_CONFIG_HOME``, ``~/.config``, the macOS
        application support directory and ``%APPDATA%``.
    """
    homes = (
        os.environ.get("XDG_CONFIG_HOME"),
        "~/.config",
        "~/Library/Application Support",
        os.environ.get("APPDATA"),
    )
    return tuple(
        candidate
        for home in homes
        if home
        for name in names
        if (candidate := Path(os.path.expanduser(home)) / tool / name).is_file()
    )


def config_table(path: Path, tool: str) -> dict[str, object]:
    """Read the table of a TOML config file that belongs to one tool.

    Args:
        path: A TOML config file.
        tool: Tool name, the key under ``[tool]`` in ``pyproject.toml``.

    Returns:
        ``[tool.<tool>]`` of a ``pyproject.toml``, or the whole document of
        any other TOML file. Empty when the file cannot be read or parsed.
    """
    try:
        data: object = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if path.name == "pyproject.toml":
        tools = data.get("tool") if isinstance(data, dict) else None
        data = tools.get(tool) if isinstance(tools, dict) else None
    return data if isinstance(data, dict) else {}


def config_hash(
    *,
    tool: str,
    config_files: Sequence[Path],
    settings: Mapping[str, object],
    keyed: Sequence[str] = (),
) -> str:
    """Hash the configuration a tool's cache entries depend on.

    A TOML file contributes only the tool's own table, so an unrelated edit
    to ``pyproject.toml`` keeps the cache. Any other file contributes its
    bytes. Files are named without their directory, so the same project gives
    the same hash wherever it is checked out.

    Args:
        tool: Tool name.
        config_files: Config files the tool reads, nearest first.
        settings: Lintro's own rule options and enforced arguments.
        keyed: Values from :attr:`NativeCache.keyed`.

    Returns:
        A hex SHA-256 digest.
    """
    digest = hashlib.sha256()
    for path in config_files:
        content = b""
        if path.suffix == ".toml":
            content = _canonical(config_table(path, tool))
        else:
            with contextlib.suppress(OSError):
                content = path.read_bytes()
        digest.update(path.name.encode() + b"\0" + content + b"\0")
    digest.update(_canonical(settings))
    digest.update(_canonical(list(keyed)))
    return digest.hexdigest()


def _canonical(value: object) -> bytes:
    """Serialise a value the same way on every run.

    Args:
        value: JSON-like data; anything else is rendered with ``str``.

    Returns:
        Key-sorted JSON bytes.
    """
    return json.dumps(value, sort_keys=True, default=str).encode()


def cache_fingerprint(
    *,
    tool_version: str,
    python_hosted: bool,
    config: str,
) -> str:
    """Name the cache directory of one tool on this machine.

    Args:
        tool_version: Version of the tool.
        python_hosted: Include the ``major.minor`` of the running Python.
        config: Hash from :func:`config_hash`.

    Returns:
        The first :data:`FINGERPRINT_LENGTH` hex characters of a SHA-256 over
        the layout version, ``sys.platform``, ``platform.machine()``, the
        runtime, the tool version and the config hash.
    """
    version = sys.version_info
    payload = {
        "layout": LAYOUT_VERSION,
        "platform": sys.platform,
        "machine": platform.machine(),
        "runtime": f"python{version.major}.{version.minor}" if python_hosted else None,
        "tool_version": tool_version,
        "config": config,
    }
    return hashlib.sha256(_canonical(payload)).hexdigest()[:FINGERPRINT_LENGTH]


def _is_real_dir(path: Path) -> bool:
    """Tell whether a path is a directory itself, not a symlink to one.

    Args:
        path: Path to look at without following a symlink.

    Returns:
        True for a real directory.
    """
    return stat.S_ISDIR(os.lstat(path).st_mode)


def route_native_cache(
    *,
    root: Path,
    tool: str,
    native: NativeCache,
    tool_version: str | None,
    settings: Mapping[str, object],
) -> CacheRoute | None:
    """Decide where a tool's cache goes under the cache root.

    Nothing is created here: :func:`ensure_cache_dir` does that just before
    the tool is spawned.

    Args:
        root: Cache root from :func:`active_cache_root`.
        tool: Tool name.
        native: The tool's cache description.
        tool_version: Version the version gate read, or ``None``.
        settings: Lintro's own rule options and enforced arguments.

    Returns:
        The route, or ``None`` when the user set the tool's own cache
        location, the version is unknown, or the directory would be reached
        through something that is not a real directory.
    """
    if native.overridden or native.env_var in os.environ:
        logger.debug(f"[{tool}] Own cache location set; {CACHE_DIR_ENV} not applied")
        return None
    if tool_version is None or not _TOOL_COMPONENT.fullmatch(tool):
        logger.debug(f"[{tool}] No version to key a cache on; default cache kept")
        return None
    fingerprint = cache_fingerprint(
        tool_version=tool_version,
        python_hosted=native.python_hosted,
        config=config_hash(
            tool=tool,
            config_files=native.config_files,
            settings=settings,
            keyed=native.keyed,
        ),
    )
    path = root / tool / fingerprint
    try:
        safe = all(
            _is_real_dir(component)
            for component in (path.parent, path)
            if os.path.lexists(component)
        )
    except OSError:
        safe = False
    if not safe:
        logger.warning(f"[{tool}] {path} is not a real directory; default cache kept")
        return None
    return CacheRoute(env_var=native.env_var, path=path)


def ensure_cache_dir(path: Path) -> bool:
    """Create a routed cache directory, refusing to go through a symlink.

    Args:
        path: ``<root>/<tool>/<fingerprint>`` from a :class:`CacheRoute`.

    Returns:
        True when the tool directory and the fingerprint directory both
        exist as real directories. The ones lintro creates are private to
        the user.
    """
    try:
        os.makedirs(path.parent.parent, exist_ok=True)
        for component in (path.parent, path):
            with contextlib.suppress(FileExistsError):
                os.mkdir(component, 0o700)
            if not _is_real_dir(component):
                return False
    except OSError:
        return False
    return True
