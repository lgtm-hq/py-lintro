"""Tests for the unified cache root and its per-tool directories (#3830)."""

from __future__ import annotations

import os
import platform
import re
import stat
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from assertpy import assert_that

from lintro.utils.native_cache import (
    CACHE_DIR_ENV,
    FINGERPRINT_LENGTH,
    CacheRoute,
    NativeCache,
    active_cache_root,
    cache_fingerprint,
    cache_root_override,
    config_hash,
    config_table,
    ensure_cache_dir,
    native_config_files,
    resolve_cache_root,
    route_native_cache,
    user_config_files,
)

_NATIVE = NativeCache(env_var="FAKE_CACHE_DIR")


def _route(
    root: Path,
    *,
    native: NativeCache = _NATIVE,
    tool: str = "fake",
    tool_version: str | None = "1.2.3",
    settings: dict[str, object] | None = None,
) -> CacheRoute | None:
    """Route a fake tool's cache under ``root``.

    Args:
        root: Cache root.
        native: Cache description of the tool.
        tool: Tool name.
        tool_version: Version the gate read.
        settings: Lintro's own rule options.

    Returns:
        The route, or None when none is made.
    """
    return route_native_cache(
        root=root,
        tool=tool,
        native=native,
        tool_version=tool_version,
        settings=settings or {},
    )


# -- resolve_cache_root -------------------------------------------------------


def test_root_is_made_absolute_from_the_working_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A relative root is anchored where lintro was started.

    Args:
        tmp_path: Temporary working directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.chdir(tmp_path)

    root = resolve_cache_root("caches/lintro")

    assert_that(root).is_equal_to(tmp_path.resolve() / "caches" / "lintro")


def test_leading_tilde_expands_to_the_home_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``~/x`` is read in the user's home directory.

    Args:
        tmp_path: Temporary home directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    root = resolve_cache_root("~/.cache/lintro")

    assert_that(root).is_equal_to(tmp_path.resolve() / ".cache" / "lintro")


def test_tilde_inside_a_path_is_a_directory_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only a leading ``~`` is expanded: ``./~/x`` stays in the project.

    Args:
        tmp_path: Temporary working directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    root = resolve_cache_root("./~/cache")

    assert_that(root).is_equal_to(tmp_path.resolve() / "~" / "cache")


def test_root_symlink_is_resolved_once(tmp_path: Path) -> None:
    """A root the user symlinked elsewhere names the real directory.

    Args:
        tmp_path: Temporary directory.
    """
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real, target_is_directory=True)

    root = resolve_cache_root(str(tmp_path / "link"))

    assert_that(root).is_equal_to(real.resolve())


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("", "it is empty"),
        ("   ", "it is empty"),
        ("cache\0dir", "null byte"),
        ("~lintro-no-such-user-3830/cache", "cannot expand the home directory"),
        (os.path.abspath(os.sep), "filesystem root"),
    ],
    ids=["empty", "blank", "null-byte", "unknown-user", "filesystem-root"],
)
def test_unusable_root_is_refused_with_its_reason(value: str, message: str) -> None:
    """An empty or unsafe root is refused, and the error says why.

    Args:
        value: Root as the user gave it.
        message: Text the error must carry.
    """
    assert_that(resolve_cache_root).raises(ValueError).when_called_with(
        value,
    ).contains(message)


def test_root_that_is_a_file_is_refused(tmp_path: Path) -> None:
    """A root naming an existing file is refused.

    Args:
        tmp_path: Temporary directory.
    """
    target = tmp_path / "cache"
    target.write_text("not a directory", encoding="utf-8")

    assert_that(resolve_cache_root).raises(ValueError).when_called_with(
        str(target),
    ).contains("is not a directory")


_NEEDS_PERMISSION_BITS = pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs a directory the current user may not search",
)


@pytest.fixture
def locked_directory(tmp_path: Path) -> Iterator[Path]:
    """Provide a directory the current user may not search.

    Args:
        tmp_path: Temporary directory.

    Yields:
        Path: The directory, made searchable again after the test.
    """
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        yield locked
    finally:
        locked.chmod(0o700)


@_NEEDS_PERMISSION_BITS
def test_root_below_an_unsearchable_directory_is_refused(
    locked_directory: Path,
) -> None:
    """A root lintro may not look up is refused, not a crash.

    On Python 3.11 to 3.13 ``Path.exists()`` raises ``PermissionError``
    there, which no caller of the validation catches.

    Args:
        locked_directory: Directory the current user may not search.
    """
    assert_that(resolve_cache_root).raises(ValueError).when_called_with(
        str(locked_directory / "cache"),
    ).contains("cannot look up", "Permission denied")


@_NEEDS_PERMISSION_BITS
def test_unsearchable_environment_root_routes_nothing(
    locked_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Outside the CLI a root that cannot be looked up is warned about and left.

    Args:
        locked_directory: Directory the current user may not search.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setenv(CACHE_DIR_ENV, str(locked_directory / "cache"))

    assert_that(active_cache_root()).is_none()


def test_root_below_a_file_is_refused(tmp_path: Path) -> None:
    """A root whose parent is a file can never become a directory.

    Args:
        tmp_path: Temporary directory.
    """
    (tmp_path / "occupied").write_text("not a directory", encoding="utf-8")

    assert_that(resolve_cache_root).raises(ValueError).when_called_with(
        str(tmp_path / "occupied" / "cache"),
    ).contains("cannot look up")


@pytest.mark.parametrize(
    "failure",
    [PermissionError(13, "Permission denied"), OSError(5, "Input/output error")],
    ids=["permission", "io"],
)
def test_any_lookup_failure_is_a_validation_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: OSError,
) -> None:
    """Whatever stops the lookup, callers only ever see ``ValueError``.

    Args:
        tmp_path: Temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
        failure: Error the lookup of the root raises.
    """

    def fail(path: Path) -> bool:
        raise failure

    monkeypatch.setattr("lintro.utils.native_cache._is_not_a_directory", fail)

    assert_that(resolve_cache_root).raises(ValueError).when_called_with(
        str(tmp_path / "cache"),
    ).contains("cannot look up", str(failure.strerror))


# -- active_cache_root / cache_root_override ----------------------------------


def test_no_root_is_active_when_the_variable_is_unset() -> None:
    """Without ``LINTRO_CACHE_DIR`` nothing is routed."""
    assert_that(active_cache_root()).is_none()


def test_root_is_read_from_the_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``LINTRO_CACHE_DIR`` names the root for entry points without the flag.

    Args:
        tmp_path: Temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setenv(CACHE_DIR_ENV, str(tmp_path / "cache"))

    assert_that(active_cache_root()).is_equal_to(tmp_path.resolve() / "cache")


def test_refused_environment_value_routes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bad value outside the CLI leaves the tools on their own caches.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setenv(CACHE_DIR_ENV, "")

    assert_that(active_cache_root()).is_none()


@pytest.mark.parametrize("previous", [None, "/earlier/cache"], ids=["unset", "set"])
def test_override_lasts_for_one_run_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    previous: str | None,
) -> None:
    """The override is visible during the run and undone afterwards.

    Args:
        tmp_path: Temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
        previous: Value of the variable before the run.
    """
    if previous is not None:
        monkeypatch.setenv(CACHE_DIR_ENV, previous)

    with cache_root_override(tmp_path):
        during = os.environ.get(CACHE_DIR_ENV)

    assert_that(during).is_equal_to(str(tmp_path))
    assert_that(os.environ.get(CACHE_DIR_ENV)).is_equal_to(previous)


def test_override_without_a_root_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No flag and no variable leave the environment alone.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setenv(CACHE_DIR_ENV, "/from/env")

    with cache_root_override(None):
        during = os.environ.get(CACHE_DIR_ENV)

    assert_that(during).is_equal_to("/from/env")


# -- config files and their hash ----------------------------------------------


def test_config_files_are_listed_nearest_first(tmp_path: Path) -> None:
    """Config files are found in the run directory and every ancestor.

    Args:
        tmp_path: Temporary project directory.
    """
    nested = tmp_path / "pkg" / "sub"
    nested.mkdir(parents=True)
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    (tmp_path / "pkg" / "ruff.toml").write_text("", encoding="utf-8")

    found = native_config_files(nested, ["pyproject.toml", "ruff.toml"])

    assert_that([path.name for path in found[:2]]).is_equal_to(
        ["ruff.toml", "pyproject.toml"],
    )


def test_user_config_files_are_found_in_the_per_user_directories(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A tool's per-user config is found under XDG and the home directory.

    Args:
        tmp_path: Temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    home, xdg = tmp_path / "home", tmp_path / "xdg"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.delenv("APPDATA", raising=False)
    expected = [xdg / "ruff" / "ruff.toml", home / ".config" / "ruff" / "ruff.toml"]
    for path in expected:
        path.parent.mkdir(parents=True)
        path.write_text("", encoding="utf-8")
    (xdg / "other").mkdir()
    (xdg / "other" / "ruff.toml").write_text("", encoding="utf-8")

    found = user_config_files("ruff", ["ruff.toml", ".ruff.toml"])

    assert_that(list(found)).is_equal_to(expected)


def test_pyproject_contributes_only_the_tools_own_table(tmp_path: Path) -> None:
    """Only ``[tool.<name>]`` of a ``pyproject.toml`` belongs to the tool.

    Args:
        tmp_path: Temporary project directory.
    """
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        '[project]\nname = "x"\n[tool.ruff]\nline-length = 88\n',
        encoding="utf-8",
    )

    assert_that(config_table(pyproject, "ruff")).is_equal_to({"line-length": 88})
    assert_that(config_table(pyproject, "mypy")).is_empty()


def test_dedicated_toml_file_is_read_whole(tmp_path: Path) -> None:
    """A ``ruff.toml`` is the tool's table itself.

    Args:
        tmp_path: Temporary project directory.
    """
    config = tmp_path / "ruff.toml"
    config.write_text('cache-dir = "x"\n', encoding="utf-8")

    assert_that(config_table(config, "ruff")).is_equal_to({"cache-dir": "x"})


@pytest.mark.parametrize("content", ["[tool.ruff", None], ids=["invalid", "missing"])
def test_unreadable_toml_gives_an_empty_table(
    tmp_path: Path,
    content: str | None,
) -> None:
    """A file that cannot be read or parsed contributes nothing.

    Args:
        tmp_path: Temporary project directory.
        content: File text, or None for a file that does not exist.
    """
    config = tmp_path / "pyproject.toml"
    if content is not None:
        config.write_text(content, encoding="utf-8")

    assert_that(config_table(config, "ruff")).is_empty()


def _pyproject(directory: Path, *, version: str, line_length: int) -> Path:
    """Write a ``pyproject.toml`` with a project version and a ruff table.

    Args:
        directory: Directory to write into.
        version: Project version, unrelated to ruff.
        line_length: Ruff's line length.

    Returns:
        The file written.
    """
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "pyproject.toml"
    path.write_text(
        f'[project]\nversion = "{version}"\n[tool.ruff]\nline-length = {line_length}\n',
        encoding="utf-8",
    )
    return path


def test_unrelated_pyproject_edit_keeps_the_config_hash(tmp_path: Path) -> None:
    """Bumping the project version does not move the tool's cache.

    Args:
        tmp_path: Temporary directory.
    """
    before = _pyproject(tmp_path / "a", version="1.0.0", line_length=88)
    after = _pyproject(tmp_path / "b", version="2.0.0", line_length=88)

    assert_that(
        config_hash(tool="ruff", config_files=[before], settings={}),
    ).is_equal_to(config_hash(tool="ruff", config_files=[after], settings={}))


def test_tool_config_edit_changes_the_config_hash(tmp_path: Path) -> None:
    """A change to the tool's own table gives a different hash.

    Args:
        tmp_path: Temporary directory.
    """
    before = _pyproject(tmp_path / "a", version="1.0.0", line_length=88)
    after = _pyproject(tmp_path / "b", version="1.0.0", line_length=100)

    assert_that(
        config_hash(tool="ruff", config_files=[before], settings={}),
    ).is_not_equal_to(config_hash(tool="ruff", config_files=[after], settings={}))


def test_non_toml_config_is_hashed_by_its_bytes(tmp_path: Path) -> None:
    """An INI config contributes its whole content.

    Args:
        tmp_path: Temporary directory.
    """
    config = tmp_path / "mypy.ini"
    config.write_text("[mypy]\nstrict = True\n", encoding="utf-8")
    before = config_hash(tool="mypy", config_files=[config], settings={})
    config.write_text("[mypy]\nstrict = False\n", encoding="utf-8")

    assert_that(
        config_hash(tool="mypy", config_files=[config], settings={}),
    ).is_not_equal_to(before)


def test_keyed_values_are_part_of_the_config_hash() -> None:
    """A value the tool infers, such as Ruff's target, separates two caches."""
    hashes = {
        config_hash(tool="ruff", config_files=[], settings={}, keyed=keyed)
        for keyed in ((), (">=3.9",), (">=3.12",), (">=3.9", ">=3.12"))
    }

    assert_that(hashes).is_length(4)


def test_lintro_settings_are_part_of_the_config_hash() -> None:
    """Lintro's own rule options change the hash, whatever their key order."""
    base = config_hash(tool="ruff", config_files=[], settings={"a": 1, "b": [2]})

    assert_that(
        config_hash(tool="ruff", config_files=[], settings={"b": [2], "a": 1}),
    ).is_equal_to(base)
    assert_that(
        config_hash(tool="ruff", config_files=[], settings={"a": 2, "b": [2]}),
    ).is_not_equal_to(base)


# -- cache_fingerprint --------------------------------------------------------


def test_fingerprint_is_a_stable_filesystem_safe_name() -> None:
    """The same inputs always give the same short hex name."""
    first = cache_fingerprint(tool_version="1.2.3", python_hosted=True, config="c")
    second = cache_fingerprint(tool_version="1.2.3", python_hosted=True, config="c")

    assert_that(first).is_equal_to(second)
    assert_that(re.fullmatch(rf"[0-9a-f]{{{FINGERPRINT_LENGTH}}}", first)).is_not_none()


def test_fingerprint_separates_every_keyed_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Platform, machine, runtime, tool version and config each move the cache.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    base = cache_fingerprint(tool_version="1.2.3", python_hosted=True, config="c")
    variants = [
        cache_fingerprint(tool_version="1.2.4", python_hosted=True, config="c"),
        cache_fingerprint(tool_version="1.2.3", python_hosted=False, config="c"),
        cache_fingerprint(tool_version="1.2.3", python_hosted=True, config="d"),
    ]
    monkeypatch.setattr(sys, "platform", "darwin")
    variants.append(
        cache_fingerprint(tool_version="1.2.3", python_hosted=True, config="c"),
    )
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(platform, "machine", lambda: "aarch64")
    variants.append(
        cache_fingerprint(tool_version="1.2.3", python_hosted=True, config="c"),
    )
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(
        sys,
        "version_info",
        SimpleNamespace(major=3, minor=99),
    )
    variants.append(
        cache_fingerprint(tool_version="1.2.3", python_hosted=True, config="c"),
    )

    assert_that({base, *variants}).is_length(len(variants) + 1)


# -- route_native_cache -------------------------------------------------------


def test_route_is_root_tool_fingerprint_and_creates_nothing(tmp_path: Path) -> None:
    """The route is ``<root>/<tool>/<fingerprint>`` and deciding it writes nothing.

    Args:
        tmp_path: Temporary cache root.
    """
    route = _route(tmp_path)

    assert route is not None
    assert_that(route.env_var).is_equal_to("FAKE_CACHE_DIR")
    assert_that(route.path.parent).is_equal_to(tmp_path / "fake")
    assert_that(route.path.name).is_length(FINGERPRINT_LENGTH)
    assert_that(list(tmp_path.iterdir())).is_empty()


def test_route_is_the_same_on_every_run(tmp_path: Path) -> None:
    """Two runs with the same inputs share one directory.

    Args:
        tmp_path: Temporary cache root.
    """
    assert_that(_route(tmp_path)).is_equal_to(_route(tmp_path))


def test_route_moves_with_the_tool_version_and_the_settings(tmp_path: Path) -> None:
    """A new tool version or a changed rule option gets its own directory.

    Args:
        tmp_path: Temporary cache root.
    """
    routes = {
        _route(tmp_path),
        _route(tmp_path, tool_version="9.9.9"),
        _route(tmp_path, settings={"options": {"strict": True}}),
    }

    assert_that(routes).is_length(3)


def test_route_moves_with_the_keyed_values(tmp_path: Path) -> None:
    """Two runs that differ only in a keyed value get two directories.

    Args:
        tmp_path: Temporary directory.
    """
    older = NativeCache(env_var="FAKE_CACHE_DIR", keyed=(">=3.9",))
    newer = NativeCache(env_var="FAKE_CACHE_DIR", keyed=(">=3.12",))

    first, second = _route(tmp_path, native=older), _route(tmp_path, native=newer)

    assert first is not None
    assert second is not None
    assert_that(second.path).is_not_equal_to(first.path)
    assert_that(_route(tmp_path, native=older)).is_equal_to(first)


def test_tool_config_override_is_never_routed(tmp_path: Path) -> None:
    """A cache location in the tool's option or config file wins.

    Args:
        tmp_path: Temporary cache root.
    """
    native = NativeCache(env_var="FAKE_CACHE_DIR", overridden=True)

    assert_that(_route(tmp_path, native=native)).is_none()


@pytest.mark.parametrize("value", ["/own/cache", ""], ids=["set", "set-empty"])
def test_native_environment_variable_is_never_overwritten(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    value: str,
) -> None:
    """A tool's own cache variable in the environment wins, even when empty.

    Args:
        tmp_path: Temporary cache root.
        monkeypatch: Pytest monkeypatch fixture.
        value: Value of the tool's own variable.
    """
    monkeypatch.setenv("FAKE_CACHE_DIR", value)

    assert_that(_route(tmp_path)).is_none()


def test_unknown_tool_version_is_not_routed(tmp_path: Path) -> None:
    """Without a version there is no key to separate caches on.

    Args:
        tmp_path: Temporary cache root.
    """
    assert_that(_route(tmp_path, tool_version=None)).is_none()


@pytest.mark.parametrize("tool", ["../escape", "a/b", "", ".hidden", "UPPER"])
def test_tool_name_that_is_not_one_safe_component_is_not_routed(
    tmp_path: Path,
    tool: str,
) -> None:
    """A tool name that could leave the root is never used as a directory.

    Args:
        tmp_path: Temporary cache root.
        tool: Tool name.
    """
    assert_that(_route(tmp_path, tool=tool)).is_none()


@pytest.mark.parametrize("level", ["tool", "fingerprint"])
def test_symlinked_component_is_not_routed(tmp_path: Path, level: str) -> None:
    """A symlink where lintro's own directory belongs is not followed.

    Args:
        tmp_path: Temporary directory.
        level: Which lintro-owned component is the symlink.
    """
    root = tmp_path / "root"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    expected = _route(root)
    assert expected is not None
    link = expected.path.parent if level == "tool" else expected.path
    link.parent.mkdir(parents=True)
    link.symlink_to(elsewhere, target_is_directory=True)

    assert_that(_route(root)).is_none()


# -- ensure_cache_dir ---------------------------------------------------------


def test_cache_directory_is_created_private(tmp_path: Path) -> None:
    """The directories lintro creates are for this user only.

    Args:
        tmp_path: Temporary directory.
    """
    path = tmp_path / "root" / "fake" / "abc"

    assert_that(ensure_cache_dir(path)).is_true()

    assert_that(path.is_dir()).is_true()
    if os.name == "posix":
        assert_that(stat.S_IMODE(path.stat().st_mode)).is_equal_to(0o700)
        assert_that(stat.S_IMODE(path.parent.stat().st_mode)).is_equal_to(0o700)


def test_existing_cache_directory_is_reused(tmp_path: Path) -> None:
    """A directory left by an earlier run is kept with its entries.

    Args:
        tmp_path: Temporary directory.
    """
    path = tmp_path / "root" / "fake" / "abc"
    path.mkdir(parents=True)
    (path / "entry").write_text("cached", encoding="utf-8")

    assert_that(ensure_cache_dir(path)).is_true()
    assert_that((path / "entry").read_text(encoding="utf-8")).is_equal_to("cached")


@pytest.mark.parametrize("level", ["tool", "fingerprint"])
def test_cache_directory_is_not_created_through_a_symlink(
    tmp_path: Path,
    level: str,
) -> None:
    """A symlink planted before the spawn is refused and nothing is written.

    Args:
        tmp_path: Temporary directory.
        level: Which lintro-owned component is the symlink.
    """
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    path = tmp_path / "root" / "fake" / "abc"
    link = path.parent if level == "tool" else path
    link.parent.mkdir(parents=True)
    link.symlink_to(elsewhere, target_is_directory=True)

    assert_that(ensure_cache_dir(path)).is_false()
    assert_that(list(elsewhere.iterdir())).is_empty()


def test_file_in_place_of_the_cache_directory_is_refused(tmp_path: Path) -> None:
    """A file where the directory belongs is not replaced.

    Args:
        tmp_path: Temporary directory.
    """
    path = tmp_path / "root" / "fake" / "abc"
    path.parent.mkdir(parents=True)
    path.write_text("not a directory", encoding="utf-8")

    assert_that(ensure_cache_dir(path)).is_false()
    assert_that(path.read_text(encoding="utf-8")).is_equal_to("not a directory")
