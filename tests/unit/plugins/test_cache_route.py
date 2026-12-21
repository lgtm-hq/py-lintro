"""Tests for routing each pilot tool's cache under the unified root (#3830)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that
from loguru import logger

from lintro.enums.cache_state import CacheState
from lintro.models.core.subprocess_result import SubprocessResult
from lintro.models.core.tool_result import ToolResult
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.execution_preparation import PreparedExecution
from lintro.tools.mypy.definition import MypyPlugin
from lintro.tools.pylint.definition import PylintPlugin, find_pylint_config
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


@pytest.fixture
def logged_warnings() -> Iterator[list[str]]:
    """Capture the warnings lintro logs during the test.

    Yields:
        list[str]: The warning messages, appended to as they are logged.
    """
    messages: list[str] = []
    sink_id = logger.add(
        lambda message: messages.append(message.record["message"]),
        level="WARNING",
        format="{message}",
    )
    try:
        yield messages
    finally:
        logger.remove(sink_id)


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
    _skip_version_probe(monkeypatch, version=version)
    if isinstance(plugin, MypyPlugin):
        # ``MypyPlugin.check`` loads the config before it prepares the run.
        plugin._config_data, plugin._config_path = load_mypy_config(base_dir=project)
    if isinstance(plugin, PylintPlugin):
        # ``PylintPlugin.check`` resolves the rcfile before it prepares the run.
        plugin._config_path = find_pylint_config([str(project)])
    prepared = plugin.prepare([str(project)], options or {})
    assert_that(prepared).is_instance_of(PreparedExecution)


def _skip_version_probe(
    monkeypatch: pytest.MonkeyPatch,
    *,
    version: str | None = "1.19.0",
) -> None:
    """Let preparation pass its version gate without running the tool.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        version: Version the version gate is said to have read.
    """
    monkeypatch.setattr(
        "lintro.plugins.execution_preparation.verify_tool_version",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "lintro.plugins.execution_preparation.cached_tool_version",
        lambda *args, **kwargs: version,
    )


@dataclass(frozen=True)
class _Spawn:
    """One command a plugin handed to the subprocess runner.

    Attributes:
        argv: The command line.
        cwd: Directory it ran in.
        env: Environment the plugin passed, or None.
    """

    argv: list[str]
    cwd: str | None
    env: dict[str, str] | None


def _record_spawns(
    monkeypatch: pytest.MonkeyPatch,
    *,
    stdout: str = "[]",
) -> list[_Spawn]:
    """Replace the subprocess runner with one that records and succeeds.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        stdout: Report every recorded command prints.

    Returns:
        The commands spawned so far, in order.
    """
    spawns: list[_Spawn] = []

    def fake_run(*args: Any, **kwargs: Any) -> SubprocessResult:
        spawns.append(_Spawn(argv=list(args[0]), cwd=args[2], env=args[3]))
        return SubprocessResult(returncode=0, stdout=stdout, stderr="", output=stdout)

    monkeypatch.setattr("lintro.plugins.base.run_subprocess", fake_run)
    return spawns


def _observed_cache_state(plugin: BaseToolPlugin) -> object:
    """Read the ``cache_state`` a finished run of ``plugin`` reports.

    Args:
        plugin: A plugin whose run is over.

    Returns:
        The ``cache_state`` of the run's ``--profile`` observation.
    """
    result = with_run_facts(
        plugin,
        ToolResult(name=plugin.definition.name, success=True, duration_seconds=1.0),
    )
    return build_observation(result)["cache_state"]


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


def test_mypy_cache_dir_given_to_check_is_respected(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``cache_dir`` passed to ``check`` wins like the configured option.

    Routing, the reported state and ``--cache-dir`` all follow the value of
    the run. No config is looked for: the user's own location already wins.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    (project / "own").mkdir()
    (project / "own" / "entry").write_text("x", encoding="utf-8")
    looked: list[Path] = []
    monkeypatch.setattr(
        "lintro.tools.mypy.definition.find_mypy_config",
        looked.append,
    )
    _skip_version_probe(monkeypatch)
    spawns = _record_spawns(monkeypatch)
    plugin = MypyPlugin()

    plugin.check(["a.py"], {"cache_dir": "own"})

    assert_that(spawns).is_length(1)
    argv = spawns[0].argv
    assert_that(argv[argv.index("--cache-dir") + 1]).is_equal_to("own")
    assert_that(spawns[0].env).is_none()
    assert_that(looked).is_empty()
    assert_that(plugin.cache_route).is_none()
    assert_that((project.parent / "cache").exists()).is_false()
    assert_that(_observed_cache_state(plugin)).is_equal_to(str(CacheState.WARM))


def test_mypy_cache_dir_given_to_check_does_not_outlive_the_run(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The next ``check`` without the option is routed again.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    _skip_version_probe(monkeypatch)
    spawns = _record_spawns(monkeypatch)
    plugin = MypyPlugin()
    plugin.check(["a.py"], {"cache_dir": "own"})

    plugin.check(["a.py"], {})

    route = plugin.cache_route
    assert route is not None
    assert_that(spawns[1].argv).does_not_contain("--cache-dir")
    assert_that(spawns[1].env).is_equal_to({"MYPY_CACHE_DIR": str(route.path)})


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
    if location.startswith("xdg/"):
        # With the variable set Ruff no longer looks under ``~/.config``.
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
    prepared = PreparedExecution(
        files=[str(project / "a.py")],
        rel_files=["a.py"],
        cwd=str(project),
        timeout=30.0,
    )

    assert_that(plugin._native_cache(prepared)).is_none()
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

    The routed directory is then not used, so it is not created and its
    state is not what ``--profile`` reports.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    plugin = RuffPlugin()
    _prepare(plugin, project, monkeypatch)
    assert_that(plugin.run_facts).has_cache_state(CacheState.COLD)
    spawns = _record_spawns(monkeypatch)

    plugin._run_subprocess_result(
        ["python", "--version"],
        env={"RUFF_CACHE_DIR": "/caller", "OTHER": "1"},
    )

    assert_that(spawns[0].env).is_equal_to({"RUFF_CACHE_DIR": "/caller", "OTHER": "1"})
    assert_that((project.parent / "cache").exists()).is_false()
    assert_that(_observed_cache_state(plugin)).is_equal_to(str(CacheState.UNKNOWN))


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
    route = plugin.cache_route
    assert route is not None
    assert_that(plugin.run_facts).has_cache_state(CacheState.COLD)
    elsewhere = project.parent / "elsewhere"
    elsewhere.mkdir()
    route.path.parent.mkdir(parents=True)
    route.path.symlink_to(elsewhere, target_is_directory=True)

    env = _spawn_env(plugin, monkeypatch)

    assert_that(env).is_none()
    assert_that(plugin.cache_route).is_none()
    assert_that(list(elsewhere.iterdir())).is_empty()
    assert_that(list(route.path.parent.iterdir())).is_equal_to([route.path])
    assert_that(_observed_cache_state(plugin)).is_equal_to(str(CacheState.UNKNOWN))


def test_cache_directory_that_cannot_be_created_is_not_reported(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A route that fails at the spawn leaves no state of its directory behind.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    plugin = PylintPlugin()
    _prepare(plugin, project, monkeypatch)
    assert_that(plugin.run_facts).has_cache_state(CacheState.COLD)
    cache_root = project.parent / "cache"
    cache_root.write_text("a file took the root's place", encoding="utf-8")

    env = _spawn_env(plugin, monkeypatch)

    assert_that(env).is_none()
    assert_that(plugin.cache_route).is_none()
    assert_that(cache_root.is_file()).is_true()
    assert_that(_observed_cache_state(plugin)).is_equal_to(str(CacheState.UNKNOWN))


@_ROUTED
@pytest.mark.parametrize(
    "scope",
    [{"diff_base": "origin/main"}, {"incremental": True}, {"exclude_patterns": ["x"]}],
    ids=["diff-base", "incremental", "exclude"],
)
def test_scope_options_do_not_move_the_cache(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    plugin_class: type[BaseToolPlugin],
    scope: dict[str, object],
) -> None:
    """What lintro hands a tool to look at is no part of the cache key.

    A ``--diff`` base differs on every CI run, so keying on it would give
    each run a cold directory.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
        plugin_class: Plugin under test.
        scope: A scope option lintro sets on every tool.
    """
    base, configured, at_runtime = plugin_class(), plugin_class(), plugin_class()
    configured.set_options(**scope)

    _prepare(base, project, monkeypatch)
    _prepare(configured, project, monkeypatch)
    _prepare(at_runtime, project, monkeypatch, options=scope)

    assert_that(base.cache_route).is_not_none()
    assert_that(configured.cache_route).is_equal_to(base.cache_route)
    assert_that(at_runtime.cache_route).is_equal_to(base.cache_route)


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


# -- Ruff: the config of every file the run is handed --------------------------


def _ruff_action(plugin: RuffPlugin, action: str, paths: list[str]) -> ToolResult:
    """Run ``lintro check`` or ``lintro format`` through the Ruff plugin.

    Args:
        plugin: Plugin under test.
        action: ``check`` or ``fix``.
        paths: Paths handed to the plugin.

    Returns:
        The result of the run.
    """
    if action == "check":
        return plugin.check(paths, {})
    return plugin.fix(paths, {})


def _nested_ruff_project(project: Path, nested_config: str) -> list[str]:
    """Give the project a root Ruff config and another one below it.

    Args:
        project: Project directory, holding ``a.py``.
        nested_config: Text of ``pkg/ruff.toml``.

    Returns:
        ``a.py`` and ``pkg/b.py``: one input under each config.
    """
    (project / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "1"\n\n[tool.ruff]\nline-length = 88\n',
        encoding="utf-8",
    )
    (project / "pkg").mkdir()
    (project / "pkg" / "b.py").write_text("y = 2\n", encoding="utf-8")
    (project / "pkg" / "ruff.toml").write_text(nested_config, encoding="utf-8")
    return [str(project / "a.py"), str(project / "pkg" / "b.py")]


def _ruff_subcommands(spawns: list[_Spawn]) -> set[str]:
    """Name the Ruff subcommands among the recorded spawns.

    Args:
        spawns: Recorded commands.

    Returns:
        ``check`` and/or ``format``.
    """
    return {
        word for spawn in spawns for word in spawn.argv if word in {"check", "format"}
    }


@pytest.mark.parametrize("action", ["check", "fix"])
def test_ruff_cache_dir_below_the_run_directory_is_respected(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    """A nested ``cache-dir`` keeps ``ruff check`` and ``ruff format`` off the root.

    ``a.py`` and ``pkg/b.py`` run from the project root, so ``pkg/ruff.toml``
    is below the run directory. ``RUFF_CACHE_DIR`` would override its
    ``cache-dir`` for both subcommands.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
        action: Lintro action under test.
    """
    paths = _nested_ruff_project(project, 'cache-dir = "nested-cache"\n')
    _skip_version_probe(monkeypatch)
    spawns = _record_spawns(monkeypatch)
    plugin = RuffPlugin()

    _ruff_action(plugin, action, paths)

    assert_that(_ruff_subcommands(spawns)).is_equal_to({"check", "format"})
    assert_that({spawn.cwd for spawn in spawns}).is_equal_to({str(project)})
    assert_that([spawn.env for spawn in spawns]).contains_only(None)
    assert_that(plugin.cache_route).is_none()
    assert_that((project.parent / "cache").exists()).is_false()
    assert_that(_observed_cache_state(plugin)).is_equal_to(str(CacheState.UNKNOWN))


@pytest.mark.parametrize("action", ["check", "fix"])
def test_ruff_check_and_format_share_the_routed_cache(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    """Without a ``cache-dir`` every Ruff command of the run gets the route.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
        action: Lintro action under test.
    """
    paths = _nested_ruff_project(project, "line-length = 100\n")
    _skip_version_probe(monkeypatch)
    spawns = _record_spawns(monkeypatch)
    plugin = RuffPlugin()

    _ruff_action(plugin, action, paths)

    route = plugin.cache_route
    assert route is not None
    assert_that(_ruff_subcommands(spawns)).is_equal_to({"check", "format"})
    assert_that([spawn.env for spawn in spawns]).contains_only(
        {"RUFF_CACHE_DIR": str(route.path)},
    )
    assert_that(route.path.is_dir()).is_true()


def test_ruff_config_below_the_run_directory_is_part_of_the_key(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Editing the rules of a nested config gives the next run a cold directory.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    _nested_ruff_project(project, "line-length = 100\n")
    before = RuffPlugin()
    _prepare(before, project, monkeypatch)
    (project / "pkg" / "ruff.toml").write_text("line-length = 120\n", encoding="utf-8")
    after = RuffPlugin()

    _prepare(after, project, monkeypatch)

    assert before.cache_route is not None
    assert after.cache_route is not None
    assert_that(after.cache_route.path).is_not_equal_to(before.cache_route.path)


def test_ruff_cache_dir_inherited_through_extend_is_respected(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``cache-dir`` only an extended config names still wins.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    (project.parent / "base.toml").write_text(
        'cache-dir = "shared-cache"\n',
        encoding="utf-8",
    )
    (project / "ruff.toml").write_text('extend = "../base.toml"\n', encoding="utf-8")
    plugin = RuffPlugin()

    _prepare(plugin, project, monkeypatch)

    assert_that(plugin.cache_route).is_none()
    assert_that(_spawn_env(plugin, monkeypatch)).is_none()


def test_ruff_user_config_a_project_config_shadows_does_not_stop_routing(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A per-user ``cache-dir`` Ruff never reads leaves the route in place.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    user = project.parent / "home" / ".config" / "ruff" / "ruff.toml"
    user.parent.mkdir(parents=True)
    user.write_text('cache-dir = "user-cache"\n', encoding="utf-8")
    (project / "ruff.toml").write_text("line-length = 100\n", encoding="utf-8")
    plugin = RuffPlugin()

    _prepare(plugin, project, monkeypatch)

    route = plugin.cache_route
    assert route is not None
    assert_that(_spawn_env(plugin, monkeypatch)).is_equal_to(
        {"RUFF_CACHE_DIR": str(route.path)},
    )


@pytest.mark.parametrize("action", ["check", "fix"])
@pytest.mark.parametrize(
    ("loser", "content"),
    [
        ("home/.config/ruff/ruff.toml", 'cache-dir = "shadowed-cache"\n'),
        ("home/.config/ruff/ruff.toml", "line-length = 120\n"),
        ("home/.config/ruff/pyproject.toml", '[tool.ruff]\ncache-dir = "shadowed"\n'),
        ("xdg/ruff/ruff.toml", 'cache-dir = "other-directory"\n'),
    ],
    ids=["cache-dir", "rule-edit", "pyproject", "other-directory"],
)
def test_ruff_user_config_ruff_passes_over_changes_nothing(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    loser: str,
    content: str,
) -> None:
    """Only the one per-user config Ruff reads counts for the route and the key.

    ``~/.config/ruff/.ruff.toml`` is the file Ruff reads here: no project
    config applies and ``XDG_CONFIG_HOME`` is unset. A file next to it under
    a later name, or one in a directory Ruff does not look in, is never
    opened by Ruff, whatever it says.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
        action: Lintro action under test.
        loser: The file Ruff passes over, relative to the directory above
            the project.
        content: Text of that file.
    """
    winner = project.parent / "home" / ".config" / "ruff" / ".ruff.toml"
    winner.parent.mkdir(parents=True)
    winner.write_text("line-length = 100\n", encoding="utf-8")
    _skip_version_probe(monkeypatch)
    spawns = _record_spawns(monkeypatch)
    paths = [str(project / "a.py")]
    before = RuffPlugin()
    _ruff_action(before, action, paths)
    passed_over = project.parent / loser
    passed_over.parent.mkdir(parents=True, exist_ok=True)
    passed_over.write_text(content, encoding="utf-8")
    del spawns[:]
    after = RuffPlugin()

    _ruff_action(after, action, paths)

    assert before.cache_route is not None
    assert after.cache_route is not None
    assert_that(after.cache_route.path).is_equal_to(before.cache_route.path)
    assert_that(_ruff_subcommands(spawns)).is_equal_to({"check", "format"})
    assert_that([spawn.env for spawn in spawns]).contains_only(
        {"RUFF_CACHE_DIR": str(after.cache_route.path)},
    )


def _ruff_route_for(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    pyproject: str,
) -> Path:
    """Route Ruff for a project with the given ``pyproject.toml``.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
        pyproject: Text of the project's ``pyproject.toml``.

    Returns:
        The routed cache directory.
    """
    (project / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    plugin = RuffPlugin()
    _prepare(plugin, project, monkeypatch)
    assert plugin.cache_route is not None
    return plugin.cache_route.path


_RUFF_PROJECT = (
    '[project]\nname = "demo"\nversion = "{version}"\n'
    'requires-python = "{requires}"\n\n[tool.ruff]\nline-length = 88\n{target}'
)


def test_ruff_requires_python_moves_the_cache(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The target Ruff infers from ``requires-python`` is part of the key.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    old = _RUFF_PROJECT.format(version="1", requires=">=3.9", target="")
    new = _RUFF_PROJECT.format(version="1", requires=">=3.12", target="")

    before = _ruff_route_for(project, monkeypatch, old)
    after = _ruff_route_for(project, monkeypatch, new)

    assert_that(after).is_not_equal_to(before)


def test_ruff_project_version_keeps_the_cache(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A release bump next to ``requires-python`` leaves the key alone.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    old = _RUFF_PROJECT.format(version="1", requires=">=3.9", target="")
    new = _RUFF_PROJECT.format(version="2", requires=">=3.9", target="")

    before = _ruff_route_for(project, monkeypatch, old)
    after = _ruff_route_for(project, monkeypatch, new)

    assert_that(after).is_equal_to(before)


def test_ruff_requires_python_is_ignored_under_an_explicit_target(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With ``target-version`` set Ruff infers nothing, so the key holds.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    target = 'target-version = "py311"\n'
    old = _RUFF_PROJECT.format(version="1", requires=">=3.9", target=target)
    new = _RUFF_PROJECT.format(version="1", requires=">=3.12", target=target)

    before = _ruff_route_for(project, monkeypatch, old)
    after = _ruff_route_for(project, monkeypatch, new)

    assert_that(after).is_equal_to(before)


def test_ruff_requires_python_wins_over_a_user_target_version(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A per-user ``target-version`` does not hide the project's constraint.

    The project has no Ruff config, so Ruff reads the per-user one, and its
    target still comes from the project's ``requires-python``.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    user = project.parent / "home" / ".config" / "ruff" / "ruff.toml"
    user.parent.mkdir(parents=True)
    user.write_text('target-version = "py39"\n', encoding="utf-8")
    plain = '[project]\nname = "demo"\nversion = "1"\nrequires-python = "{requires}"\n'

    before = _ruff_route_for(project, monkeypatch, plain.format(requires=">=3.9"))
    after = _ruff_route_for(project, monkeypatch, plain.format(requires=">=3.12"))

    assert_that(after).is_not_equal_to(before)


def test_ruff_requires_python_wins_over_an_inherited_target_version(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``pyproject.toml`` infers its own target before it is merged.

    The ``target-version`` of the config it extends applies only where the
    ``pyproject.toml`` has no ``requires-python`` of its own.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    (project.parent / "base.toml").write_text(
        'target-version = "py311"\n',
        encoding="utf-8",
    )
    extend = 'extend = "../base.toml"\n'
    old = _RUFF_PROJECT.format(version="1", requires=">=3.9", target=extend)
    new = _RUFF_PROJECT.format(version="1", requires=">=3.12", target=extend)

    before = _ruff_route_for(project, monkeypatch, old)
    after = _ruff_route_for(project, monkeypatch, new)

    assert_that(after).is_not_equal_to(before)


# -- pylint: the rcfile of the run ---------------------------------------------

_PYLINT_REPORT = '{"messages": [], "statistics": {"score": 10.0}}'


def _pylint_run(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[PylintPlugin, _Spawn]:
    """Check ``pkg/a.py`` with pylint and return the plugin and its command.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The plugin after the run and the one pylint command it spawned.
    """
    _skip_version_probe(monkeypatch)
    spawns = _record_spawns(monkeypatch, stdout=_PYLINT_REPORT)
    plugin = PylintPlugin()
    plugin.check([str(project / "pkg" / "a.py")], {})
    assert_that(spawns).is_length(1)
    return plugin, spawns[0]


def test_pylint_rcfile_below_the_run_directory_is_part_of_the_key(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rcfile pylint is handed is the one the cache is keyed on.

    The project marker anchors the run at the root, while the rcfile of
    ``pkg/a.py`` is ``pkg/.pylintrc``, below it.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    (project / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "1"\n',
        encoding="utf-8",
    )
    (project / "pkg").mkdir()
    (project / "pkg" / "a.py").write_text("x = 1\n", encoding="utf-8")
    rcfile = project / "pkg" / ".pylintrc"
    rcfile.write_text("[MESSAGES CONTROL]\ndisable=C0114\n", encoding="utf-8")

    before, first = _pylint_run(project, monkeypatch)
    rcfile.write_text("[MESSAGES CONTROL]\ndisable=C0115\n", encoding="utf-8")
    after, second = _pylint_run(project, monkeypatch)

    assert before.cache_route is not None
    assert after.cache_route is not None
    for spawn in (first, second):
        assert_that(spawn.cwd).is_equal_to(str(project))
        assert_that(spawn.argv[spawn.argv.index("--rcfile") + 1]).is_equal_to(
            str(rcfile),
        )
    assert_that(first.env).is_equal_to({"PYLINTHOME": str(before.cache_route.path)})
    assert_that(second.env).is_equal_to({"PYLINTHOME": str(after.cache_route.path)})
    assert_that(after.cache_route.path).is_not_equal_to(before.cache_route.path)


def test_pylint_rcfile_is_resolved_once_for_the_key_and_the_command(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One lookup decides both the hashed file and ``--rcfile``.

    A second lookup could pick another file than the one already hashed.
    Here every lookup after the first would find none.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    (project / "pkg").mkdir()
    (project / "pkg" / "a.py").write_text("x = 1\n", encoding="utf-8")
    rcfile = project / "pkg" / ".pylintrc"
    rcfile.write_text("[MESSAGES CONTROL]\ndisable=C0114\n", encoding="utf-8")
    answers: list[Path | None] = [rcfile]
    monkeypatch.setattr(
        "lintro.tools.pylint.definition.find_pylint_config",
        lambda paths: answers.pop() if answers else None,
    )

    plugin, spawn = _pylint_run(project, monkeypatch)

    assert_that(answers).is_empty()
    assert_that(plugin._config_path).is_equal_to(rcfile)
    assert_that(spawn.argv[spawn.argv.index("--rcfile") + 1]).is_equal_to(str(rcfile))


# -- mypy: overrides first, then the one config mypy reads ---------------------

_NOT_UTF8 = b"[mypy]\n# \xe9\ncache_dir = own-cache\n"


@pytest.mark.parametrize("override", ["environment", "option"])
def test_mypy_override_is_settled_before_any_config_is_read(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    override: str,
) -> None:
    """``MYPY_CACHE_DIR`` or the ``cache_dir`` option needs no config discovery.

    A valid ``setup.cfg`` sits next to the files and a parent ``mypy.ini`` is
    not UTF-8. Neither is opened: the user's own location already wins.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
        override: How the user set mypy's cache location.
    """
    (project / "setup.cfg").write_text("[mypy]\nstrict = True\n", encoding="utf-8")
    (project.parent / "mypy.ini").write_bytes(_NOT_UTF8)
    looked: list[Path] = []
    monkeypatch.setattr(
        "lintro.tools.mypy.definition.find_mypy_config",
        looked.append,
        raising=False,
    )
    plugin = MypyPlugin()
    if override == "environment":
        monkeypatch.setenv("MYPY_CACHE_DIR", str(project / "own-cache"))
    else:
        plugin.set_options(cache_dir="own-cache")

    _prepare(plugin, project, monkeypatch)

    assert_that(looked).is_empty()
    assert_that(plugin.cache_route).is_none()
    assert_that(_spawn_env(plugin, monkeypatch)).is_none()
    assert_that((project.parent / "cache").exists()).is_false()


def test_mypy_config_behind_the_one_it_reads_is_ignored(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mypy stops at the first config, so a later one cannot stop the route.

    ``setup.cfg`` next to the files is the config mypy reads. The parent
    ``mypy.ini`` behind it is not UTF-8 and names a ``cache_dir``, and
    neither matters.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
    """
    (project / "setup.cfg").write_text("[mypy]\nstrict = True\n", encoding="utf-8")
    (project.parent / "mypy.ini").write_bytes(_NOT_UTF8)
    plugin = MypyPlugin()

    _prepare(plugin, project, monkeypatch)

    route = plugin.cache_route
    assert route is not None
    assert_that(_spawn_env(plugin, monkeypatch)).is_equal_to(
        {"MYPY_CACHE_DIR": str(route.path)},
    )


@pytest.mark.parametrize("unreadable", ["not-utf8", "directory"])
def test_mypy_config_that_cannot_be_read_leaves_routing_off(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    logged_warnings: list[str],
    unreadable: str,
) -> None:
    """A config mypy would open but lintro cannot read stops no run.

    Whether it names a ``cache_dir`` is unknown, so the cache stays where
    mypy puts it and preparation goes on.

    Args:
        project: Project directory with the cache root on.
        monkeypatch: Pytest monkeypatch fixture.
        logged_warnings: Warnings logged during the test.
        unreadable: Why the config cannot be read.
    """
    config = project / "setup.cfg"
    if unreadable == "not-utf8":
        config.write_bytes(_NOT_UTF8)
    else:
        config.mkdir()
    plugin = MypyPlugin()

    _prepare(plugin, project, monkeypatch)

    assert_that(plugin.cache_route).is_none()
    assert_that(plugin.run_facts).has_cache_state(CacheState.UNKNOWN)
    assert_that(_spawn_env(plugin, monkeypatch)).is_none()
    assert_that((project.parent / "cache").exists()).is_false()
    assert_that(logged_warnings).is_length(1)
    assert_that(logged_warnings[0]).contains("Cannot read the mypy config")
