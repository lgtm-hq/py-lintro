"""Tests for finding the config file mypy picks by itself (#3830)."""

from __future__ import annotations

from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.tools.mypy.config_discovery import find_mypy_config

_LATIN_1 = b"[mypy]\n# \xe9\ncache_dir = own-cache\n"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Provide a project directory below an empty home and config home.

    Args:
        tmp_path: Temporary directory.
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The project directory.
    """
    root = tmp_path / "work" / "project"
    root.mkdir(parents=True)
    # Mypy stops climbing at a repository root, so nothing above the test's
    # own directory is ever looked at.
    (tmp_path / ".git").mkdir()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    return root


def test_no_config_is_found_in_an_empty_tree(project: Path) -> None:
    """Without any candidate mypy runs on its defaults.

    Args:
        project: Project directory.
    """
    assert_that(find_mypy_config(project)).is_none()


def test_names_in_one_directory_follow_mypys_order(project: Path) -> None:
    """``mypy.ini`` is taken before every other name next to it.

    Args:
        project: Project directory.
    """
    (project / "mypy.ini").write_text("[mypy]\nstrict = True\n", encoding="utf-8")
    (project / ".mypy.ini").write_text("[mypy]\ncache_dir = a\n", encoding="utf-8")
    (project / "pyproject.toml").write_text(
        '[tool.mypy]\ncache_dir = "b"\n',
        encoding="utf-8",
    )
    (project / "setup.cfg").write_text("[mypy]\ncache_dir = c\n", encoding="utf-8")

    found = find_mypy_config(project)

    assert_that(found).is_equal_to((project / "mypy.ini", {"strict": "True"}))


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("pyproject.toml", '[project]\nname = "demo"\n'),
        ("pyproject.toml", "[tool.mypy"),
        ("setup.cfg", "[metadata]\nname = demo\n"),
        ("setup.cfg", "no section header\n"),
    ],
    ids=["pyproject-no-table", "pyproject-invalid", "setup-cfg-no-section", "bad-ini"],
)
def test_candidate_mypy_skips_gives_way_to_the_next_one(
    project: Path,
    name: str,
    content: str,
) -> None:
    """A shared file without mypy settings, or one that does not parse, is passed.

    Args:
        project: Project directory.
        name: Name of the skipped candidate.
        content: Its text.
    """
    (project / name).write_text(content, encoding="utf-8")
    parent = project.parent / "mypy.ini"
    parent.write_text("[mypy]\ncache_dir = own-cache\n", encoding="utf-8")

    found = find_mypy_config(project)

    assert_that(found).is_equal_to((parent, {"cache_dir": "own-cache"}))


def test_own_ini_without_a_mypy_section_is_still_the_config(project: Path) -> None:
    """Mypy stops at a ``mypy.ini`` even when it holds no ``[mypy]`` section.

    Args:
        project: Project directory.
    """
    (project / "mypy.ini").write_text(
        "[mypy-pkg.*]\nignore_errors = True\n",
        encoding="utf-8",
    )
    (project.parent / "mypy.ini").write_text(
        "[mypy]\ncache_dir = unread\n",
        encoding="utf-8",
    )

    assert_that(find_mypy_config(project)).is_equal_to((project / "mypy.ini", {}))


def test_climb_stops_at_the_repository_root(project: Path) -> None:
    """A config above the repository root is not mypy's, so it is not opened.

    Args:
        project: Project directory.
    """
    (project / ".git").mkdir()
    (project.parent / "mypy.ini").write_bytes(_LATIN_1)

    assert_that(find_mypy_config(project)).is_none()


def test_user_config_is_the_last_resort(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``$XDG_CONFIG_HOME/mypy/config`` is read before the files in the home.

    Args:
        project: Project directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    home = project.parent.parent / "home"
    (home / ".mypy.ini").write_text("[mypy]\ncache_dir = home\n", encoding="utf-8")
    xdg = project.parent.parent / "xdg"
    (xdg / "mypy").mkdir(parents=True)
    (xdg / "mypy" / "config").write_text("[mypy]\ncache_dir = xdg\n", encoding="utf-8")

    assert_that(find_mypy_config(project)).is_equal_to(
        (home / ".mypy.ini", {"cache_dir": "home"}),
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    assert_that(find_mypy_config(project)).is_equal_to(
        (xdg / "mypy" / "config", {"cache_dir": "xdg"}),
    )


def test_candidate_behind_the_chosen_one_is_never_opened(project: Path) -> None:
    """A file mypy does not reach cannot fail the discovery.

    Args:
        project: Project directory.
    """
    (project / "setup.cfg").write_text("[mypy]\nstrict = True\n", encoding="utf-8")
    (project.parent / "mypy.ini").write_bytes(_LATIN_1)

    found = find_mypy_config(project)

    assert_that(found).is_equal_to((project / "setup.cfg", {"strict": "True"}))


@pytest.mark.parametrize("name", ["mypy.ini", "pyproject.toml"])
def test_candidate_that_is_not_utf8_fails_the_discovery(
    project: Path,
    name: str,
) -> None:
    """A candidate mypy would open but lintro cannot decode is reported.

    Args:
        project: Project directory.
        name: Name of the candidate.
    """
    (project / name).write_bytes(_LATIN_1)

    assert_that(find_mypy_config).raises(UnicodeDecodeError).when_called_with(project)


def test_candidate_that_cannot_be_read_fails_the_discovery(project: Path) -> None:
    """A candidate that exists but cannot be opened as a file is reported.

    Args:
        project: Project directory.
    """
    (project / "mypy.ini").mkdir()

    assert_that(find_mypy_config).raises(OSError).when_called_with(project)
