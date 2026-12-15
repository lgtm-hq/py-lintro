"""The conflict note's documented limits (#3079).

The note compares ``enforce.line_length`` with the native value lintro reads next
to the ``pyproject.toml`` it loads. A value that lives anywhere else is not read,
so overriding it produces no note. ``docs/configuration.md`` lists both cases;
these tests pin them so a change to either is a deliberate one.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.tools.core.line_length_resolution import (
    ResolvedLineLength,
    native_line_length,
)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a project root with a ``pyproject.toml`` and work from it.

    Args:
        tmp_path: Project directory.
        monkeypatch: Moves the working directory into the project.

    Returns:
        The project directory.
    """
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\n")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_ruff_extend_chain_is_not_followed(project: Path) -> None:
    """A length inherited through ``extend`` is not read, so no note is made.

    Args:
        project: Project directory.
    """
    (project / "base.toml").write_text("line-length = 120\n")
    (project / "ruff.toml").write_text('extend = "base.toml"\n')

    assert_that(native_line_length("ruff")).is_none()


def test_ruff_own_value_beats_the_extended_one(project: Path) -> None:
    """A value set in the file itself is read, as before.

    Args:
        project: Project directory.
    """
    (project / "base.toml").write_text("line-length = 120\n")
    (project / "ruff.toml").write_text('extend = "base.toml"\nline-length = 90\n')

    assert_that(native_line_length("ruff")).is_equal_to(
        ResolvedLineLength(90, "ruff.toml"),
    )


@pytest.mark.parametrize("tool", ["black", "ruff"])
def test_nested_project_config_is_not_read(project: Path, tool: str) -> None:
    """A package's own config below the working directory gives no native value.

    Args:
        project: Project directory.
        tool: Tool whose native value is read.
    """
    nested = project / "pkg"
    nested.mkdir()
    (nested / "pyproject.toml").write_text(
        f"[tool.{tool}]\nline-length = 120\n",
    )

    assert_that(native_line_length(tool)).is_none()
