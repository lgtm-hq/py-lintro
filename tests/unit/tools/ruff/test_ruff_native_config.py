"""Tests for resolving the Ruff configs one run reads (#3830)."""

from __future__ import annotations

from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.tools.ruff.native_config import RuffRunConfigs, ruff_run_configs

_PROJECT = '[project]\nname = "demo"\nversion = "1"\nrequires-python = "{requires}"\n'


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Provide a project with ``a.py`` and ``pkg/b.py`` and an empty home.

    Args:
        tmp_path: Temporary directory.
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The project directory.
    """
    root = tmp_path / "project"
    (root / "pkg").mkdir(parents=True)
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")
    (root / "pkg" / "b.py").write_text("y = 2\n", encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for name in ("XDG_CONFIG_HOME", "APPDATA"):
        monkeypatch.delenv(name, raising=False)
    return root


def _resolve(project: Path, *files: str) -> RuffRunConfigs:
    """Resolve the configs of a run from the project root.

    Args:
        project: Project directory, which Ruff runs in.
        *files: Files handed to Ruff, relative to the project. Both sample
            files when none is named.

    Returns:
        The resolved configs.
    """
    names = files or ("a.py", "pkg/b.py")
    return ruff_run_configs([str(project / name) for name in names], str(project))


def test_each_file_reads_the_closest_config(project: Path) -> None:
    """A config below the run directory governs the files under it.

    Args:
        project: Project directory.
    """
    (project / "pyproject.toml").write_text(
        "[tool.ruff]\nline-length = 88\n",
        encoding="utf-8",
    )
    (project / "pkg" / "ruff.toml").write_text("line-length = 100\n", encoding="utf-8")

    configs = _resolve(project)

    assert_that(configs.files).contains_only(
        project / "pyproject.toml",
        project / "pkg" / "ruff.toml",
    )
    assert_that(configs.sets_cache_dir).is_false()


def test_cache_dir_in_a_nested_config_is_reported(project: Path) -> None:
    """A ``cache-dir`` only the nested config names is still the user's own.

    Args:
        project: Project directory.
    """
    (project / "pyproject.toml").write_text(
        "[tool.ruff]\nline-length = 88\n",
        encoding="utf-8",
    )
    (project / "pkg" / "ruff.toml").write_text(
        'cache-dir = "nested-cache"\n',
        encoding="utf-8",
    )

    assert_that(_resolve(project).sets_cache_dir).is_true()
    assert_that(_resolve(project, "a.py").sets_cache_dir).is_false()


def test_config_above_the_closest_one_is_not_read(project: Path) -> None:
    """A config another one shadows for every file is not part of the run.

    Args:
        project: Project directory.
    """
    (project / "pyproject.toml").write_text(
        '[tool.ruff]\ncache-dir = "root-cache"\n',
        encoding="utf-8",
    )
    (project / "pkg" / "ruff.toml").write_text("line-length = 100\n", encoding="utf-8")

    configs = _resolve(project, "pkg/b.py")

    assert_that(configs.files).is_equal_to((project / "pkg" / "ruff.toml",))
    assert_that(configs.sets_cache_dir).is_false()


def test_names_in_one_directory_follow_ruffs_order(project: Path) -> None:
    """``.ruff.toml`` wins over ``ruff.toml``, which wins over ``pyproject.toml``.

    Args:
        project: Project directory.
    """
    (project / "pyproject.toml").write_text(
        '[tool.ruff]\ncache-dir = "unread"\n',
        encoding="utf-8",
    )
    (project / "ruff.toml").write_text('cache-dir = "unread"\n', encoding="utf-8")
    (project / ".ruff.toml").write_text("line-length = 90\n", encoding="utf-8")

    configs = _resolve(project)

    assert_that(configs.files).is_equal_to((project / ".ruff.toml",))
    assert_that(configs.sets_cache_dir).is_false()


def test_pyproject_without_a_ruff_table_is_skipped(project: Path) -> None:
    """Ruff climbs past a ``pyproject.toml`` that does not configure it.

    Args:
        project: Project directory.
    """
    (project / "pyproject.toml").write_text(
        '[tool.ruff]\ncache-dir = "own-cache"\n',
        encoding="utf-8",
    )
    (project / "pkg" / "pyproject.toml").write_text(
        _PROJECT.format(requires=">=3.11"),
        encoding="utf-8",
    )

    configs = _resolve(project, "pkg/b.py")

    assert_that(configs.files).is_equal_to((project / "pyproject.toml",))
    assert_that(configs.sets_cache_dir).is_true()


@pytest.mark.parametrize(
    ("extend", "base"),
    [
        ("../shared/base.toml", "project/shared/base.toml"),
        ("~/base.toml", "home/base.toml"),
        ("${RUFF_SHARED}/base.toml", "shared/base.toml"),
    ],
    ids=["relative", "home", "environment-variable"],
)
def test_inherited_cache_dir_is_reported(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    extend: str,
    base: str,
) -> None:
    """A ``cache-dir`` that arrives through ``extend`` is the user's own too.

    Args:
        project: Project directory.
        monkeypatch: Pytest monkeypatch fixture.
        extend: Value of ``extend`` in the nested config.
        base: Inherited config, relative to the directory above the project.
    """
    monkeypatch.setenv("RUFF_SHARED", str(project.parent / "shared"))
    inherited = project.parent / base
    inherited.parent.mkdir(parents=True, exist_ok=True)
    inherited.write_text('cache-dir = "shared-cache"\n', encoding="utf-8")
    nested = project / "pkg" / "ruff.toml"
    nested.write_text(f'extend = "{extend}"\n', encoding="utf-8")

    configs = _resolve(project, "pkg/b.py")

    assert_that(configs.files).is_equal_to((nested, inherited))
    assert_that(configs.sets_cache_dir).is_true()


def test_pyproject_can_extend_another_pyproject(project: Path) -> None:
    """``extend`` in ``[tool.ruff]`` reads the other file's ``[tool.ruff]``.

    Args:
        project: Project directory.
    """
    (project / "pyproject.toml").write_text(
        '[tool.ruff]\nextend = "pkg/pyproject.toml"\n',
        encoding="utf-8",
    )
    (project / "pkg" / "pyproject.toml").write_text(
        '[tool.ruff]\ncache-dir = "own-cache"\n',
        encoding="utf-8",
    )

    assert_that(_resolve(project, "a.py").sets_cache_dir).is_true()


def test_configs_that_extend_each_other_end_the_walk(project: Path) -> None:
    """A cycle of ``extend`` is followed once, not forever.

    Args:
        project: Project directory.
    """
    first, second = project / "ruff.toml", project / "pkg" / "ruff.toml"
    first.write_text('extend = "pkg/ruff.toml"\n', encoding="utf-8")
    second.write_text('extend = "../ruff.toml"\n', encoding="utf-8")

    assert_that(_resolve(project, "a.py").files).is_equal_to((first, second))


def test_user_config_a_project_config_shadows_is_not_read(project: Path) -> None:
    """A per-user ``cache-dir`` does not count while a project config applies.

    Args:
        project: Project directory.
    """
    user = project.parent / "home" / ".config" / "ruff" / "ruff.toml"
    user.parent.mkdir(parents=True)
    user.write_text('cache-dir = "user-cache"\n', encoding="utf-8")
    (project / "ruff.toml").write_text("line-length = 90\n", encoding="utf-8")

    configs = _resolve(project)

    assert_that(configs.files).is_equal_to((project / "ruff.toml",))
    assert_that(configs.sets_cache_dir).is_false()


def test_user_config_is_read_without_a_project_config(project: Path) -> None:
    """With no project config Ruff reads the per-user one, ``cache-dir`` and all.

    Args:
        project: Project directory.
    """
    user = project.parent / "home" / ".config" / "ruff" / "ruff.toml"
    user.parent.mkdir(parents=True)
    user.write_text('cache-dir = "user-cache"\n', encoding="utf-8")

    configs = _resolve(project)

    assert_that(configs.files).is_equal_to((user,))
    assert_that(configs.sets_cache_dir).is_true()


def test_file_without_a_config_uses_the_run_directory_config(project: Path) -> None:
    """A file outside every config falls back to the run directory's config.

    Args:
        project: Project directory.
    """
    run_directory = project / "pkg"
    (run_directory / "ruff.toml").write_text(
        'cache-dir = "own-cache"\n',
        encoding="utf-8",
    )

    configs = ruff_run_configs([str(project / "a.py")], str(run_directory))

    assert_that(configs.files).is_equal_to((run_directory / "ruff.toml",))
    assert_that(configs.sets_cache_dir).is_true()


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ({"ruff.toml": "line-length = 90\n"}, (">=3.9",)),
        ({"pkg/ruff.toml": "line-length = 90\n"}, (">=3.9",)),
        ({}, (">=3.9",)),
        ({"ruff.toml": 'target-version = "py311"\n'}, ()),
        (
            {
                "pkg/ruff.toml": 'extend = "base.toml"\n',
                "pkg/base.toml": 'target-version = "py311"\n',
            },
            (),
        ),
    ],
    ids=["sibling", "ancestor", "no-config", "explicit-target", "inherited-target"],
)
def test_requires_python_is_reported_only_without_a_target_version(
    project: Path,
    written: dict[str, str],
    expected: tuple[str, ...],
) -> None:
    """Ruff infers its target from ``requires-python`` unless a config names one.

    Args:
        project: Project directory.
        written: Ruff config files to write, by path relative to the project.
        expected: The inferred targets.
    """
    (project / "pyproject.toml").write_text(
        _PROJECT.format(requires=">=3.9"),
        encoding="utf-8",
    )
    for name, content in written.items():
        (project / name).write_text(content, encoding="utf-8")

    assert_that(_resolve(project, "pkg/b.py").inferred_targets).is_equal_to(expected)


def test_closest_requires_python_wins(project: Path) -> None:
    """The ``pyproject.toml`` next to a config decides before an ancestor's.

    Args:
        project: Project directory.
    """
    (project / "pyproject.toml").write_text(
        _PROJECT.format(requires=">=3.9"),
        encoding="utf-8",
    )
    (project / "pkg" / "pyproject.toml").write_text(
        _PROJECT.format(requires=">=3.12") + "[tool.ruff]\nline-length = 90\n",
        encoding="utf-8",
    )

    assert_that(_resolve(project).inferred_targets).is_equal_to((">=3.12", ">=3.9"))


def test_config_without_any_requires_python_reports_an_empty_target(
    project: Path,
) -> None:
    """A config with nothing to infer from is still told apart from none.

    Args:
        project: Project directory.
    """
    (project / "ruff.toml").write_text("line-length = 90\n", encoding="utf-8")

    assert_that(_resolve(project).inferred_targets).is_equal_to(("",))


@pytest.mark.parametrize("content", ["line-length = ", None], ids=["invalid", "gone"])
def test_config_that_cannot_be_read_names_no_setting(
    project: Path,
    content: str | None,
) -> None:
    """An unreadable config is listed for the key and names no ``cache-dir``.

    Args:
        project: Project directory.
        content: Text of the inherited config, or None for a missing file.
    """
    (project / "ruff.toml").write_text('extend = "base.toml"\n', encoding="utf-8")
    if content is not None:
        (project / "base.toml").write_text(content, encoding="utf-8")

    configs = _resolve(project)

    assert_that(configs.files).is_equal_to(
        (project / "ruff.toml", project / "base.toml"),
    )
    assert_that(configs.sets_cache_dir).is_false()
