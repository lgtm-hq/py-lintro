"""Tests for routing each pilot tool's cache under the unified root (#3830)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

from lintro.enums.cache_state import CacheState
from lintro.models.core.subprocess_result import SubprocessResult
from lintro.models.core.tool_result import ToolResult
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.execution_preparation import PreparedExecution
from lintro.tools.mypy.definition import MypyPlugin
from lintro.tools.pylint.definition import PylintPlugin
from lintro.tools.ruff.definition import RuffPlugin
from lintro.tools.semgrep.definition import SemgrepPlugin
from lintro.utils.config import load_mypy_config
from lintro.utils.execution.run_facts import with_run_facts
from lintro.utils.native_cache import CACHE_DIR_ENV
from lintro.utils.run_observations import build_observation

_NATIVE_ENV: dict[type[BaseToolPlugin], str] = {
    MypyPlugin: "MYPY_CACHE_DIR",
    RuffPlugin: "RUFF_CACHE_DIR",
    PylintPlugin: "PYLINTHOME",
}
_ROUTED = pytest.mark.parametrize("plugin_class", list(_NATIVE_ENV))


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Provide a project directory with the unified cache root switched on.

    The root is ``<tmp_path>/cache``, outside the project. No tool's own
    cache variable is set and the home directory is an empty one, so no
    per-user tool config of the developer is read.

    Args:
        tmp_path: Temporary directory.
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The project directory, already the working directory.
    """
    root = tmp_path / "project"
    root.mkdir()
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.chdir(root)
    monkeypatch.setenv(CACHE_DIR_ENV, str(tmp_path / "cache"))
    for name in (*_NATIVE_ENV.values(), "XDG_CONFIG_HOME", "APPDATA"):
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return root


def _prepare(
    plugin: BaseToolPlugin,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    version: str | None = "1.19.0",
    options: dict[str, object] | None = None,
) -> None:
    """Prepare a run of ``plugin`` without probing a binary.

    Args:
        plugin: Plugin under test.
        project: Project directory.
        monkeypatch: Pytest monkeypatch fixture.
        version: Version the version gate is said to have read.
        options: Runtime options of the run.
    """
    monkeypatch.setattr(
        "lintro.plugins.execution_preparation.verify_tool_version",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "lintro.plugins.execution_preparation.cached_tool_version",
        lambda *args, **kwargs: version,
    )
    if isinstance(plugin, MypyPlugin):
        # ``MypyPlugin.check`` loads the config before it prepares the run.
        plugin._config_data, plugin._config_path = load_mypy_config(base_dir=project)
    prepared = plugin.prepare([str(project)], options or {})
    assert_that(prepared).is_instance_of(PreparedExecution)


def _spawn_env(plugin: BaseToolPlugin, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Spawn one command through ``plugin`` and return the environment it got.

    Args:
        plugin: A prepared plugin.
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The ``env`` argument the subprocess runner received.
    """
    seen: list[Any] = []

    def fake_run(*args: Any, **kwargs: Any) -> SubprocessResult:
        seen.append(args[3])
        return SubprocessResult(returncode=0, stdout="", stderr="", output="")

    monkeypatch.setattr("lintro.plugins.base.run_subprocess", fake_run)
    plugin._run_subprocess_result(["python", "--version"])
    return seen[0]


@_ROUTED
def test_tool_cache_is_routed_under_the_root(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    plugin_class: type[BaseToolPlugin],
) -> None:
    """Each pilot tool gets ``<root>/<tool>/<fingerprint>`` in its own variable.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
        plugin_class: Plugin under test.
    """
    plugin = plugin_class()

    _prepare(plugin, project, monkeypatch)

    route = plugin.cache_route
    assert route is not None
    cache_root = (project.parent / "cache").resolve()
    assert_that(route.env_var).is_equal_to(_NATIVE_ENV[plugin_class])
    assert_that(route.path.parent).is_equal_to(cache_root / plugin.definition.name)
    assert_that(cache_root.exists()).is_false()

    env = _spawn_env(plugin, monkeypatch)

    assert_that(env).is_equal_to({route.env_var: str(route.path)})
    assert_that(route.path.is_dir()).is_true()


@_ROUTED
@pytest.mark.parametrize(
    ("populate", "expected"),
    [(False, CacheState.COLD), (True, CacheState.WARM)],
    ids=["cold", "warm"],
)
def test_profile_reads_the_state_of_the_routed_cache(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    plugin_class: type[BaseToolPlugin],
    populate: bool,
    expected: CacheState,
) -> None:
    """``cache_state`` is read off the directory the tool is routed to.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
        plugin_class: Plugin under test.
        populate: Whether an earlier run left an entry in the routed cache.
        expected: Expected cache state.
    """
    if populate:
        first = plugin_class()
        _prepare(first, project, monkeypatch)
        assert first.cache_route is not None
        first.cache_route.path.mkdir(parents=True)
        (first.cache_route.path / "entry").write_text("x", encoding="utf-8")
    plugin = plugin_class()

    _prepare(plugin, project, monkeypatch)

    assert_that(plugin.run_facts).has_cache_state(expected)
    result = with_run_facts(
        plugin,
        ToolResult(name=plugin.definition.name, success=True, duration_seconds=1.0),
    )
    assert_that(build_observation(result)["cache_state"]).is_equal_to(str(expected))


@_ROUTED
def test_without_a_cache_root_nothing_is_routed(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    plugin_class: type[BaseToolPlugin],
) -> None:
    """Without ``--cache-dir`` / ``LINTRO_CACHE_DIR`` every spawn is unchanged.

    Args:
        project: Project directory.
        monkeypatch: Pytest monkeypatch fixture.
        plugin_class: Plugin under test.
    """
    monkeypatch.delenv(CACHE_DIR_ENV)
    plugin = plugin_class()

    _prepare(plugin, project, monkeypatch)

    assert_that(plugin.cache_route).is_none()
    assert_that(plugin.run_facts).has_cache_state(CacheState.UNKNOWN)
    assert_that(_spawn_env(plugin, monkeypatch)).is_none()


@_ROUTED
def test_native_environment_variable_is_respected(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    plugin_class: type[BaseToolPlugin],
) -> None:
    """A tool's own cache variable is left for the tool to read.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
        plugin_class: Plugin under test.
    """
    monkeypatch.setenv(_NATIVE_ENV[plugin_class], str(project / "own-cache"))
    plugin = plugin_class()

    _prepare(plugin, project, monkeypatch)

    assert_that(plugin.cache_route).is_none()
    assert_that(_spawn_env(plugin, monkeypatch)).is_none()
    assert_that((project.parent / "cache").exists()).is_false()


def test_mypy_cache_dir_option_is_respected(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``--tool-options mypy:cache_dir=...`` wins and its state is reported.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    own = project / "own-cache"
    own.mkdir()
    (own / "entry").write_text("x", encoding="utf-8")
    plugin = MypyPlugin()
    plugin.set_options(cache_dir="own-cache")

    _prepare(plugin, project, monkeypatch)

    assert_that(plugin.cache_route).is_none()
    assert_that(plugin.run_facts).has_cache_state(CacheState.WARM)
    assert_that(plugin._build_command(files=["a.py"])).contains("--cache-dir")


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("pyproject.toml", '[tool.mypy]\ncache_dir = "own-cache"\n'),
        ("mypy.ini", "[mypy]\ncache_dir = own-cache\n"),
    ],
    ids=["pyproject", "mypy-ini"],
)
def test_mypy_config_file_cache_dir_is_respected(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    content: str,
) -> None:
    """A ``cache_dir`` in mypy's own config is not overwritten by the root.

    ``MYPY_CACHE_DIR`` would override the config file, so no route is made and
    the state of a directory lintro did not resolve stays unknown.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
        name: Config file name.
        content: Config file text.
    """
    (project / name).write_text(content, encoding="utf-8")
    plugin = MypyPlugin()

    _prepare(plugin, project, monkeypatch)

    assert_that(plugin.cache_route).is_none()
    assert_that(plugin.run_facts).has_cache_state(CacheState.UNKNOWN)


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("pyproject.toml", '[tool.ruff]\ncache-dir = "own-cache"\n'),
        ("ruff.toml", 'cache-dir = "own-cache"\n'),
        (".ruff.toml", 'cache-dir = "own-cache"\n'),
    ],
    ids=["pyproject", "ruff-toml", "dot-ruff-toml"],
)
def test_ruff_config_file_cache_dir_is_respected(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    content: str,
) -> None:
    """A ``cache-dir`` in Ruff's own config is not overwritten by the root.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
        name: Config file name.
        content: Config file text.
    """
    (project / name).write_text(content, encoding="utf-8")
    plugin = RuffPlugin()

    _prepare(plugin, project, monkeypatch)

    assert_that(plugin.cache_route).is_none()
    assert_that(_spawn_env(plugin, monkeypatch)).is_none()


@pytest.mark.parametrize(
    ("location", "content"),
    [
        ("project/setup.cfg", "[mypy]\ncache_dir = own-cache\n"),
        ("mypy.ini", "[mypy]\ncache_dir = own-cache\n"),
        ("home/.mypy.ini", "[mypy]\ncache_dir = own-cache\n"),
        ("home/.config/mypy/config", "[mypy]\ncache_dir = own-cache\n"),
        ("xdg/mypy/config", "[mypy]\ncache_dir = own-cache\n"),
    ],
    ids=["setup-cfg", "parent-directory", "home-ini", "home-config", "xdg-config"],
)
def test_mypy_config_that_mypy_finds_itself_is_respected(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    location: str,
    content: str,
) -> None:
    """A ``cache_dir`` in a config only mypy's own discovery reads still wins.

    Lintro loads ``pyproject.toml`` and ``mypy.ini`` from the working
    directory. Mypy also reads ``setup.cfg``, the parent directories and the
    per-user config, and ``MYPY_CACHE_DIR`` would override all of them.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
        location: Config file, relative to the directory above the project.
        content: Config file text.
    """
    monkeypatch.setenv("XDG_CONFIG_HOME", str(project.parent / "xdg"))
    config = project.parent / location
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(content, encoding="utf-8")
    plugin = MypyPlugin()

    _prepare(plugin, project, monkeypatch)

    assert_that(plugin.cache_route).is_none()
    assert_that(plugin.run_facts).has_cache_state(CacheState.UNKNOWN)


def test_mypy_config_without_cache_dir_is_part_of_the_key(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A discovered config that names no cache is routed and keyed on.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    bare = MypyPlugin()
    _prepare(bare, project, monkeypatch)
    (project / "setup.cfg").write_text("[mypy]\nstrict = True\n", encoding="utf-8")
    configured = MypyPlugin()

    _prepare(configured, project, monkeypatch)

    assert bare.cache_route is not None
    assert configured.cache_route is not None
    assert_that(configured.cache_route.path).is_not_equal_to(bare.cache_route.path)


@pytest.mark.parametrize(
    "location",
    ["ruff.toml", "home/.config/ruff/ruff.toml", "xdg/ruff/pyproject.toml"],
    ids=["parent-directory", "home-config", "xdg-config"],
)
def test_ruff_config_outside_the_project_is_respected(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    location: str,
) -> None:
    """A ``cache-dir`` in a parent or per-user Ruff config still wins.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
        location: Config file, relative to the directory above the project.
    """
    monkeypatch.setenv("XDG_CONFIG_HOME", str(project.parent / "xdg"))
    config = project.parent / location
    config.parent.mkdir(parents=True, exist_ok=True)
    table = "[tool.ruff]\n" if config.name == "pyproject.toml" else ""
    config.write_text(f'{table}cache-dir = "own-cache"\n', encoding="utf-8")
    plugin = RuffPlugin()

    _prepare(plugin, project, monkeypatch)

    assert_that(plugin.cache_route).is_none()


def test_semgrep_has_no_cache_directory_to_route(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Semgrep keeps no scan cache lintro could move, so it is left alone.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    plugin = SemgrepPlugin()

    assert_that(plugin._native_cache(str(project))).is_none()
    assert_that(plugin._cache_state(str(project))).is_equal_to(CacheState.UNKNOWN)
    assert_that(_spawn_env(plugin, monkeypatch)).is_none()


def test_tool_config_change_moves_the_cache(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Editing the tool's config gives the next run a cold directory.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    config = project / "pyproject.toml"
    config.write_text("[tool.ruff]\nline-length = 88\n", encoding="utf-8")
    before = RuffPlugin()
    _prepare(before, project, monkeypatch)
    config.write_text("[tool.ruff]\nline-length = 100\n", encoding="utf-8")
    after = RuffPlugin()

    _prepare(after, project, monkeypatch)

    assert before.cache_route is not None
    assert after.cache_route is not None
    assert_that(after.cache_route.path).is_not_equal_to(before.cache_route.path)


def test_tool_version_change_moves_the_cache(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An upgraded tool never reads the previous version's directory.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    before, after = PylintPlugin(), PylintPlugin()

    _prepare(before, project, monkeypatch, version="4.0.0")
    _prepare(after, project, monkeypatch, version="4.0.1")

    assert before.cache_route is not None
    assert after.cache_route is not None
    assert_that(after.cache_route.path).is_not_equal_to(before.cache_route.path)


def test_rule_option_moves_the_cache_and_a_run_option_does_not(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rule option is part of the key; the timeout is not.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    base, slower, looser = MypyPlugin(), MypyPlugin(), MypyPlugin()

    _prepare(base, project, monkeypatch)
    _prepare(slower, project, monkeypatch, options={"timeout": 999})
    _prepare(looser, project, monkeypatch, options={"strict": False})

    assert_that(slower.cache_route).is_equal_to(base.cache_route)
    assert_that(looser.cache_route).is_not_none()
    assert_that(looser.cache_route).is_not_equal_to(base.cache_route)


def test_unread_version_keeps_the_default_cache(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a tool version there is no key, so nothing is routed.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    plugin = RuffPlugin()

    _prepare(plugin, project, monkeypatch, version=None)

    assert_that(plugin.cache_route).is_none()
    assert_that(plugin.run_facts).has_cache_state(CacheState.UNKNOWN)


def test_caller_environment_wins_over_the_route(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A spawn that sets the tool's variable itself keeps its own value.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    plugin = RuffPlugin()
    _prepare(plugin, project, monkeypatch)
    seen: list[Any] = []

    def fake_run(*args: Any, **kwargs: Any) -> SubprocessResult:
        seen.append(args[3])
        return SubprocessResult(returncode=0, stdout="", stderr="", output="")

    monkeypatch.setattr("lintro.plugins.base.run_subprocess", fake_run)
    plugin._run_subprocess_result(
        ["python", "--version"],
        env={"RUFF_CACHE_DIR": "/caller", "OTHER": "1"},
    )

    assert_that(seen[0]).is_equal_to({"RUFF_CACHE_DIR": "/caller", "OTHER": "1"})


def test_symlink_planted_before_the_spawn_drops_the_route(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A routed directory swapped for a symlink is not handed to the tool.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    plugin = MypyPlugin()
    _prepare(plugin, project, monkeypatch)
    assert plugin.cache_route is not None
    elsewhere = project.parent / "elsewhere"
    elsewhere.mkdir()
    plugin.cache_route.path.parent.mkdir(parents=True)
    plugin.cache_route.path.symlink_to(elsewhere, target_is_directory=True)

    env = _spawn_env(plugin, monkeypatch)

    assert_that(env).is_none()
    assert_that(plugin.cache_route).is_none()
    assert_that(list(elsewhere.iterdir())).is_empty()


def test_streaming_spawn_is_routed_too(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The streaming runner receives the same cache variable.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    plugin = RuffPlugin()
    _prepare(plugin, project, monkeypatch)
    assert plugin.cache_route is not None
    seen: list[Any] = []

    def fake_stream(*args: Any, **kwargs: Any) -> SubprocessResult:
        seen.append(args[3])
        return SubprocessResult(returncode=0, stdout="", stderr="", output="")

    monkeypatch.setattr("lintro.plugins.base.run_subprocess_streaming", fake_stream)
    plugin._run_subprocess_streaming_result(["python", "--version"])

    assert_that(seen[0]).is_equal_to(
        {"RUFF_CACHE_DIR": str(plugin.cache_route.path)},
    )


def test_execution_copy_starts_without_a_route(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One run's route never leaks into the next run's copy of the plugin.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    plugin = RuffPlugin()
    _prepare(plugin, project, monkeypatch)

    assert_that(plugin.cache_route).is_not_none()
    assert_that(plugin.copy_for_execution().cache_route).is_none()
