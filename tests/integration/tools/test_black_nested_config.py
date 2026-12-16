"""Black's E501 check follows the config real Black discovers (#3079).

Every test builds its own repository under ``tmp_path`` and points Black's
user-level lookup at an empty directory, so nothing is shared between tests
or xdist workers.
"""

from __future__ import annotations

import subprocess  # nosec B404 - fixed argv, shell disabled
import sys
from collections.abc import Generator, Sequence
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.config.lintro_config import LintroConfig
from lintro.parsers.black.black_issue import BlackIssue
from lintro.tools.black.definition import BlackPlugin
from tests.integration._tools import require_tool

pytestmark = [require_tool("black"), require_tool("ruff")]


@pytest.fixture
def black_plugin(monkeypatch: pytest.MonkeyPatch) -> BlackPlugin:
    """Provide a fresh Black plugin that sees an empty Lintro configuration.

    The registry's shared instance keeps options earlier tests set on it, and the
    process-wide configuration may carry an ``enforce.line_length`` another test
    loaded. Either would put an explicit ``--line-length`` on every run here.

    Args:
        monkeypatch: Pins the plugin's configuration for this test only.

    Returns:
        A new plugin with default options and no ``enforce`` section.
    """
    plugin = BlackPlugin()
    monkeypatch.setattr(plugin, "_get_lintro_config", lambda: LintroConfig())
    return plugin


@pytest.fixture(autouse=True)
def _isolated_black(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[None, None, None]:
    """Keep Black's user-level configuration out of the repositories.

    Args:
        tmp_path_factory: Factory for an empty configuration directory.
        monkeypatch: Environment isolation.

    Yields:
        None: While Black finds no user-level configuration.
    """
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path_factory.mktemp("xdg")))
    yield


def _repo(root: Path) -> Path:
    """Create a repository whose root ``[tool.black]`` sets no length.

    Args:
        root: Directory to turn into a repository.

    Returns:
        ``root``.
    """
    (root / ".git").mkdir(parents=True)
    (root / "pyproject.toml").write_text("[tool.black]\n")
    return root


def _project(directory: Path, columns: int, length: int | None = None) -> Path:
    """Create a subpackage holding one line Black cannot wrap.

    Args:
        directory: Subpackage directory.
        columns: Width of the unwrappable line.
        length: ``[tool.black] line-length`` of the subpackage, or None to
            give it no configuration of its own.

    Returns:
        The Python file.
    """
    directory.mkdir(parents=True)
    if length is not None:
        (directory / "pyproject.toml").write_text(
            f"[tool.black]\nline-length = {length}\n",
        )
    target = directory / f"{directory.name}_mod.py"
    target.write_text(f'X = "{"a" * (columns - 6)}"\n')
    return target


def _black_issues(issues: Sequence[object]) -> list[BlackIssue]:
    """Narrow a result's issues to Black's.

    Args:
        issues: Issues of a Black result.

    Returns:
        The ``BlackIssue`` entries, in order.
    """
    return [issue for issue in issues if isinstance(issue, BlackIssue)]


def _black_native(target: Path) -> int:
    """Run real Black on one file the way a user would, from the repository.

    Args:
        target: File to check.

    Returns:
        Black's exit status.
    """
    return subprocess.run(  # nosec B603 B607 - fixed argv built here
        ["black", "--check", "--quiet", str(target)],
        check=False,
        cwd=target.parent.parent,
    ).returncode


@pytest.mark.parametrize("action", ["check", "fix"])
def test_nested_project_passes_at_the_length_black_discovers(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    """The issue's reproduction: 100 columns under a nested length of 120.

    Args:
        black_plugin: A fresh Black plugin, not the shared registry instance.
        tmp_path: Repository location.
        monkeypatch: Working-directory isolation.
        action: ``check`` or ``fix``.
    """
    root = _repo(tmp_path / "repo")
    target = _project(root / "pkg", columns=100, length=120)
    monkeypatch.chdir(root)

    assert_that(_black_native(target)).is_equal_to(0)
    result = getattr(black_plugin, action)([str(root / "pkg")], {})

    assert_that(result.execution_failed).is_false()
    assert_that(result.issues_count).is_equal_to(0)
    assert_that(result.success).is_true()


def test_nested_project_still_reports_lines_over_its_own_length(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The nested length is applied, not ignored: 130 columns still fail E501.

    Args:
        black_plugin: A fresh Black plugin, not the shared registry instance.
        tmp_path: Repository location.
        monkeypatch: Working-directory isolation.
    """
    root = _repo(tmp_path / "repo")
    _project(root / "pkg", columns=130, length=120)
    monkeypatch.chdir(root)

    result = black_plugin.check([str(root / "pkg")], {})

    assert_that(result.success).is_false()
    assert_that([i.code for i in _black_issues(result.issues)]).is_equal_to(["E501"])
    assert_that(result.issues[0].message).contains("130 > 120")


def test_sibling_projects_each_use_their_own_length(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One run over two projects: 95 columns pass at 100, 110 fail at 105.

    Args:
        black_plugin: A fresh Black plugin, not the shared registry instance.
        tmp_path: Repository location.
        monkeypatch: Working-directory isolation.
    """
    root = _repo(tmp_path / "repo")
    first = _project(root / "first", columns=95, length=100)
    second = _project(root / "second", columns=110, length=105)
    monkeypatch.chdir(root)

    assert_that(_black_native(first)).is_equal_to(0)
    assert_that(_black_native(second)).is_equal_to(0)
    result = black_plugin.check([str(root)], {})

    assert_that(
        [(Path(i.file).name, i.code) for i in _black_issues(result.issues)],
    ).is_equal_to(
        [("second_mod.py", "E501")],
    )
    assert_that(result.issues[0].message).contains("110 > 105")


def test_root_only_config_leaves_the_supplement_on_ruffs_own_config(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Control: a single root config behaves exactly as on main (#3079).

    With no option set, Black formats at the root's 110 but the E501 pass reads
    Ruff's own configuration, whose default is 88, so both lines are reported.
    #3079 requires this to stay as it was.

    Args:
        black_plugin: A fresh Black plugin, not the shared registry instance.
        tmp_path: Repository location.
        monkeypatch: Working-directory isolation.
    """
    root = _repo(tmp_path / "repo")
    (root / "pyproject.toml").write_text("[tool.black]\nline-length = 110\n")
    _project(root / "one", columns=105)
    _project(root / "two", columns=111)
    monkeypatch.chdir(root)

    result = black_plugin.check([str(root)], {})

    assert_that(
        [(Path(i.file).name, i.code) for i in _black_issues(result.issues)],
    ).is_equal_to([("one_mod.py", "E501"), ("two_mod.py", "E501")])
    assert_that([i.message for i in result.issues]).is_equal_to(
        [
            "Line 1 exceeds line length limit (Line too long (105 > 88))",
            "Line 1 exceeds line length limit (Line too long (111 > 88))",
        ],
    )


def test_unparseable_nested_config_fails_visibly(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A config real Black rejects fails the run and names the file.

    Args:
        black_plugin: A fresh Black plugin, not the shared registry instance.
        tmp_path: Repository location.
        monkeypatch: Working-directory isolation.
    """
    root = _repo(tmp_path / "repo")
    target = _project(root / "pkg", columns=20)
    broken = root / "pkg" / "pyproject.toml"
    broken.write_text("[tool.black]\nline-length = \n")
    monkeypatch.chdir(root)

    assert_that(_black_native(target)).is_not_equal_to(0)
    result = black_plugin.check([str(root / "pkg")], {})

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.output).contains(str(broken))


def _lintro(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the lintro CLI the way a user does, from a repository root.

    Args:
        root: Working directory.
        *args: Arguments after ``lintro``.

    Returns:
        The finished process, with text output.
    """
    return subprocess.run(  # nosec B603 - fixed argv built here, shell disabled
        [sys.executable, "-m", "lintro", *args],
        check=False,
        cwd=root,
        capture_output=True,
        text=True,
        timeout=180,
    )


def test_cli_nested_length_beats_the_root_length_config_loading_inherits(
    tmp_path: Path,
) -> None:
    """Root ``line-length = 88`` and a nested 120: the nested length governs.

    Config loading copies the root ``[tool.black]`` length into Black's
    ``line_length`` option; that must not override the nested project.

    Args:
        tmp_path: Repository location.
    """
    root = _repo(tmp_path / "repo")
    (root / "pyproject.toml").write_text("[tool.black]\nline-length = 88\n")
    _project(root / "pkg", columns=100, length=120)

    check = _lintro(root, "chk", "pkg", "--tools", "black")
    fmt = _lintro(root, "fmt", "pkg", "--tools", "black")

    assert_that(check.returncode).described_as(check.stdout).is_equal_to(0)
    assert_that(check.stdout).does_not_contain("E501")
    assert_that(fmt.returncode).described_as(fmt.stdout).is_equal_to(0)


def test_cli_single_root_length_keeps_main_behaviour(tmp_path: Path) -> None:
    """Control: one root ``line-length = 110`` flags only the line over 110.

    This is what main's CLI reports; #3079 requires it to stay.

    Args:
        tmp_path: Repository location.
    """
    root = _repo(tmp_path / "repo")
    (root / "pyproject.toml").write_text("[tool.black]\nline-length = 110\n")
    _project(root / "one", columns=105)
    _project(root / "two", columns=111)

    check = _lintro(root, "chk", ".", "--tools", "black")

    assert_that(check.returncode).is_equal_to(1)
    assert_that(check.stdout).contains("two_mod.py", "111 > 110")
    assert_that(check.stdout).does_not_contain("one_mod.py")
