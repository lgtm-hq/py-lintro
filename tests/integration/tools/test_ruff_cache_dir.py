"""End-to-end tests for ``--cache-dir`` with the real Ruff (#3830).

Ruff reads the closest config of every file it is handed, and
``RUFF_CACHE_DIR`` overrides the ``cache-dir`` of all of them. These tests
run the real binary through ``lintro chk`` and ``lintro fmt`` to check where
its cache ends up.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli import cli
from tests.integration._tools import require_tool

pytestmark = require_tool("ruff")

_COMMANDS = pytest.mark.parametrize("command", ["chk", "fmt"])


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Provide a project with a root Ruff config and a package below it.

    The home directory is an empty one and no cache variable is set, so only
    the project's own configs decide where Ruff caches.

    Args:
        tmp_path: Temporary directory.
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The project directory, already the working directory.
    """
    root = tmp_path / "project"
    (root / "pkg").mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "1"\n\n[tool.ruff]\nline-length = 88\n',
        encoding="utf-8",
    )
    (root / "a.py").write_text('"""Module a."""\n\nX = 1\n', encoding="utf-8")
    (root / "pkg" / "b.py").write_text('"""Module b."""\n\nY = 2\n', encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for name in ("RUFF_CACHE_DIR", "XDG_CONFIG_HOME", "APPDATA", "LINTRO_TEST_MODE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(root)
    return root


def _run(command: str, cache_root: Path) -> int:
    """Run Ruff over both sample files with the cache root on.

    Args:
        command: ``chk`` or ``fmt``.
        cache_root: Value of ``--cache-dir``.

    Returns:
        The command's exit code.
    """
    result = CliRunner().invoke(
        cli,
        [
            command,
            "--tools",
            "ruff",
            "--cache-dir",
            str(cache_root),
            "a.py",
            "pkg/b.py",
        ],
    )
    return result.exit_code


@_COMMANDS
def test_cache_dir_of_a_nested_config_is_used_instead_of_the_root(
    project: Path,
    command: str,
) -> None:
    """Ruff keeps the ``cache-dir`` a config below the run directory names.

    Args:
        project: Project directory.
        command: Command under test.
    """
    (project / "pkg" / "ruff.toml").write_text(
        'cache-dir = "nested-cache"\n',
        encoding="utf-8",
    )
    cache_root = project.parent / "cache"

    exit_code = _run(command, cache_root)

    assert_that(exit_code).is_equal_to(0)
    assert_that((project / "pkg" / "nested-cache").is_dir()).is_true()
    assert_that(cache_root.exists()).is_false()


@_COMMANDS
def test_cache_is_routed_when_no_config_names_one(
    project: Path,
    command: str,
) -> None:
    """Without a ``cache-dir`` both files' entries land under the root.

    Args:
        project: Project directory.
        command: Command under test.
    """
    (project / "pkg" / "ruff.toml").write_text("line-length = 100\n", encoding="utf-8")
    cache_root = project.parent / "cache"

    exit_code = _run(command, cache_root)

    assert_that(exit_code).is_equal_to(0)
    routed = list((cache_root / "ruff").iterdir())
    assert_that(routed).is_length(1)
    assert_that(list(routed[0].iterdir())).is_not_empty()
    assert_that(list(project.rglob(".ruff_cache"))).is_empty()
