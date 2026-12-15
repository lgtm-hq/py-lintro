"""Black's configuration discovery, as lintro reproduces it (#3079)."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.tools.black.config_groups import (
    BlackConfigError,
    group_by_black_config,
    read_line_length,
)


@pytest.fixture(autouse=True)
def _no_user_config(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[None, None, None]:
    """Point Black's user-level lookup at an empty directory.

    Args:
        tmp_path_factory: Factory for a directory outside the project.
        monkeypatch: Environment isolation.

    Yields:
        None: While the user-level configuration is absent.
    """
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path_factory.mktemp("xdg")))
    yield


def _project(root: Path, black_table: str | None = "") -> Path:
    """Create a project root: a ``.git`` marker and an optional Black table.

    Args:
        root: Directory to turn into a project root.
        black_table: Body of ``[tool.black]``, or None for no pyproject.

    Returns:
        ``root``.
    """
    root.mkdir(parents=True, exist_ok=True)
    (root / ".git").mkdir()
    if black_table is not None:
        (root / "pyproject.toml").write_text(f"[tool.black]\n{black_table}")
    return root


def _file(directory: Path, name: str = "mod.py") -> str:
    """Create a Python file.

    Args:
        directory: Directory to create it in.
        name: File name.

    Returns:
        Absolute path of the file.
    """
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text("x = 1\n")
    return str(path)


def _groups(
    *files: str,
    explicit: int | None = None,
    loaded: Path | None = None,
) -> list[tuple[str, int | None]]:
    """Group files and summarise each group.

    Args:
        *files: Absolute file paths.
        explicit: Explicit length handed to Black, or None.
        loaded: The ``pyproject.toml`` lintro loaded for the run, or None.

    Returns:
        ``(config path relative name, line length)`` per group, in order.
    """
    groups = group_by_black_config(
        files,
        files,
        explicit_length=explicit,
        loaded_pyproject=loaded,
    )
    return [
        (
            "" if g.config is None else str(g.config.parent.name),
            g.line_length,
        )
        for g in groups
    ]


def test_nested_project_uses_its_own_line_length(tmp_path: Path) -> None:
    """A nested ``[tool.black]`` wins over a root table with no length.

    Args:
        tmp_path: Project directory.
    """
    root = _project(tmp_path / "root")
    pkg = root / "pkg"
    pkg.mkdir()
    (pkg / "pyproject.toml").write_text("[tool.black]\nline-length = 120\n")

    assert_that(_groups(_file(pkg))).is_equal_to([("pkg", 120)])


def test_nested_project_without_black_table_defers_to_the_parent(
    tmp_path: Path,
) -> None:
    """A ``pyproject.toml`` with no ``[tool.black]`` is not a Black root.

    Args:
        tmp_path: Project directory.
    """
    root = _project(tmp_path / "root", "line-length = 100\n")
    pkg = root / "pkg"
    pkg.mkdir()
    (pkg / "pyproject.toml").write_text("[tool.ruff]\nline-length = 70\n")

    assert_that(_groups(_file(pkg))).is_equal_to([("root", 100)])


def test_sibling_projects_are_separate_groups_in_first_seen_order(
    tmp_path: Path,
) -> None:
    """Each project's files are grouped with its own length.

    Args:
        tmp_path: Project directory.
    """
    root = _project(tmp_path / "root")
    for name, length in (("a", 100), ("b", 120)):
        (root / name).mkdir()
        (root / name / "pyproject.toml").write_text(
            f"[tool.black]\nline-length = {length}\n",
        )
    files = [
        _file(root / "b"),
        _file(root / "a"),
        _file(root / "b" / "sub"),
        _file(root / "a", "other.py"),
    ]

    groups = group_by_black_config(files, files, explicit_length=None)

    assert_that([(g.config, g.line_length) for g in groups]).is_equal_to(
        [(root / "b" / "pyproject.toml", 120), (root / "a" / "pyproject.toml", 100)],
    )
    assert_that(groups[0].files).is_equal_to([files[0], files[2]])
    assert_that(groups[1].files).is_equal_to([files[1], files[3]])


def test_root_only_project_is_one_group(tmp_path: Path) -> None:
    """Files under one project config stay a single batch.

    Args:
        tmp_path: Project directory.
    """
    root = _project(tmp_path / "root", "line-length = 100\n")
    files = [_file(root), _file(root / "x"), _file(root / "x" / "y")]

    groups = group_by_black_config(
        files,
        files,
        explicit_length=None,
        loaded_pyproject=root / "pyproject.toml",
    )

    assert_that(groups).is_length(1)
    assert_that(groups[0].files).is_equal_to(files)
    # The pyproject lintro loaded keeps its long-standing behaviour (#3079):
    # the supplement is not handed its length.
    assert_that(groups[0].line_length).is_none()


def test_nested_project_differs_from_the_loaded_pyproject(tmp_path: Path) -> None:
    """Only a config lintro did not load feeds the supplement its length.

    Args:
        tmp_path: Project directory.
    """
    root = _project(tmp_path / "root", "line-length = 110\n")
    pkg = root / "pkg"
    pkg.mkdir()
    (pkg / "pyproject.toml").write_text("[tool.black]\nline-length = 120\n")
    files = [_file(root), _file(pkg)]

    summary = _groups(*files, loaded=root / "pyproject.toml")

    assert_that(summary).is_equal_to([("root", None), ("pkg", 120)])


def test_separate_git_roots_without_config_are_separate_groups(
    tmp_path: Path,
) -> None:
    """Sibling repositories with no ``pyproject.toml`` are not one batch.

    Black finds no config for each file on its own, but run together it would
    walk up to the parent's ``[tool.black]``, so the E501 pass and Black would
    disagree about the length.

    Args:
        tmp_path: Project directory.
    """
    parent = tmp_path / "parent"
    parent.mkdir()
    (parent / "pyproject.toml").write_text("[tool.black]\nline-length = 110\n")
    first = _file(_project(parent / "first", None))
    second = _file(_project(parent / "second", None))

    groups = group_by_black_config(
        [first, second],
        [first, second],
        explicit_length=None,
    )

    assert_that([g.files for g in groups]).is_equal_to([[first], [second]])
    assert_that([g.line_length for g in groups]).is_equal_to([None, None])


def test_files_in_one_fallback_root_stay_together(tmp_path: Path) -> None:
    """The root joins the key only to separate roots, not to split one.

    Args:
        tmp_path: Project directory.
    """
    repo = _project(tmp_path / "repo", None)
    files = [_file(repo / "a"), _file(repo / "b")]

    groups = group_by_black_config(files, files, explicit_length=None)

    assert_that(groups).is_length(1)
    assert_that(groups[0].files).is_equal_to(files)


def test_config_without_a_length_leaves_the_supplement_to_ruff(
    tmp_path: Path,
) -> None:
    """A project whose Black table sets no length yields None, not a default.

    Args:
        tmp_path: Project directory.
    """
    root = _project(tmp_path / "root", "skip-string-normalization = true\n")

    assert_that(_groups(_file(root))).is_equal_to([("root", None)])


def test_search_stops_at_a_git_directory(tmp_path: Path) -> None:
    """A table above the repository root is never read, as in Black.

    Args:
        tmp_path: Project directory.
    """
    (tmp_path / "pyproject.toml").write_text("[tool.black]\nline-length = 150\n")
    repo = _project(tmp_path / "repo", None)

    assert_that(_groups(_file(repo / "src"))).is_equal_to([("", None)])


def test_explicit_length_wins_without_reading_any_config(tmp_path: Path) -> None:
    """An explicit length overrides nested tables, even unparseable ones.

    Args:
        tmp_path: Project directory.
    """
    root = _project(tmp_path / "root")
    for name in ("a", "b"):
        (root / name).mkdir()
        (root / name / "pyproject.toml").write_text("[tool.black\nbroken")
    files = [_file(root / "a"), _file(root / "b")]

    groups = group_by_black_config(files, files, explicit_length=90)

    assert_that(groups).is_length(1)
    assert_that(groups[0].line_length).is_equal_to(90)
    assert_that(groups[0].files).is_equal_to(files)


def test_unparseable_config_fails_visibly(tmp_path: Path) -> None:
    """A config Black cannot parse is an error, never a default length.

    Args:
        tmp_path: Project directory.
    """
    root = _project(tmp_path / "root")
    (root / "pkg").mkdir()
    broken = root / "pkg" / "pyproject.toml"
    broken.write_text("[tool.black]\nline-length = \n")
    target = _file(root / "pkg")

    with pytest.raises(BlackConfigError) as raised:
        group_by_black_config([target], [target], explicit_length=None)

    assert_that(str(raised.value)).contains(str(broken))
    assert_that(raised.value.message()).contains(str(broken), target, "line_length")


@pytest.mark.parametrize("value", ['"wide"', "true", "1.5", "[1]"])
def test_non_integer_length_fails_visibly(tmp_path: Path, value: str) -> None:
    """A length Black rejects is an error, not a skipped setting.

    Args:
        tmp_path: Project directory.
        value: TOML literal for ``line-length``.
    """
    root = _project(tmp_path / "root", f"line-length = {value}\n")

    with pytest.raises(BlackConfigError) as raised:
        _groups(_file(root))

    assert_that(raised.value.reason).contains("line-length must be an integer")


def test_table_that_is_not_a_table_fails_visibly(tmp_path: Path) -> None:
    """``tool.black`` set to a scalar is rejected like Black rejects it.

    Args:
        tmp_path: Project directory.
    """
    root = _project(tmp_path / "root", None)
    (root / "pyproject.toml").write_text("[tool]\nblack = 3\n")

    with pytest.raises(BlackConfigError) as raised:
        _groups(_file(root))

    assert_that(raised.value.reason).contains("not a table")


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("line-length = 99", 99),
        ("line_length = 98", 98),
        ('line-length = "97"', 97),
        ('line-length = "+100"', 100),
        ('line-length = " 96 "', 96),
        ("target-version = ['py311']", None),
    ],
)
def test_read_line_length_accepts_black_spellings(
    tmp_path: Path,
    body: str,
    expected: int | None,
) -> None:
    """Both key spellings and a numeric string are what Black accepts.

    Args:
        tmp_path: Project directory.
        body: Body of ``[tool.black]``.
        expected: The length read.
    """
    config = tmp_path / "pyproject.toml"
    config.write_text(f"[tool.black]\n{body}\n")

    assert_that(read_line_length(config, "x.py")).is_equal_to(expected)


def test_user_level_config_is_read_but_not_fed_to_the_supplement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no project config, Black reads ``$XDG_CONFIG_HOME/black``.

    Like the loaded root config, it keeps main's behaviour: the supplement is
    not handed its length.

    Args:
        tmp_path: Project directory.
        monkeypatch: Environment isolation.
    """
    xdg = tmp_path / "xdg"
    xdg.mkdir()
    (xdg / "black").write_text("[tool.black]\nline-length = 111\n")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    repo = _project(tmp_path / "repo", None)

    assert_that(_groups(_file(repo))).is_equal_to([("xdg", None)])
