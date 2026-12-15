"""Black and its E501 supplement follow the config Black discovers (#3079)."""

from __future__ import annotations

from collections.abc import Callable, Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.config.enforce_config import EnforceConfig
from lintro.config.lintro_config import LintroConfig
from lintro.models.core.subprocess_result import SubprocessResult
from lintro.models.core.tool_result import ToolResult
from lintro.tools.black.definition import BlackPlugin
from lintro.tools.core.line_length_checker import (
    LineLengthCheckUnavailableError,
    LineLengthViolation,
)
from tests.unit.tools.subprocess_helpers import subprocess_result


@dataclass
class _Run:
    """What one plugin call handed to Black and to the E501 supplement."""

    result: ToolResult
    black: list[list[str]]
    supplement: list[tuple[list[str], int | None]]

    def black_files(self) -> list[list[str]]:
        """Return the file names each Black invocation was given.

        Returns:
            One sorted list of base names per invocation, in call order.
        """
        return [
            sorted(Path(arg).name for arg in cmd if arg.endswith(".py"))
            for cmd in self.black
        ]

    def supplement_lengths(self) -> dict[str, int | None]:
        """Return the length each file's E501 pass used.

        Returns:
            Line length by file base name, across every supplement pass.
        """
        return {
            Path(name).name: length
            for names, length in self.supplement
            for name in names
        }


@pytest.fixture(autouse=True)
def _no_user_config(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[None, None, None]:
    """Keep Black's user-level configuration out of these projects.

    Args:
        tmp_path_factory: Factory for an empty directory.
        monkeypatch: Environment isolation.

    Yields:
        None: While the user-level configuration is absent.
    """
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path_factory.mktemp("xdg")))
    yield


def _tree(root: Path, projects: dict[str, int | None]) -> None:
    """Create a repository whose subdirectories are Black projects.

    Args:
        root: Repository root; gets a ``.git`` and a Black table with no length.
        projects: Subdirectory to its ``[tool.black] line-length``; None
            leaves the subdirectory without its own configuration.
    """
    (root / ".git").mkdir(parents=True)
    (root / "pyproject.toml").write_text("[tool.black]\n")
    for name, length in projects.items():
        (root / name).mkdir()
        (root / name / f"{name}_mod.py").write_text("x = 1\n")
        if length is not None:
            (root / name / "pyproject.toml").write_text(
                f"[tool.black]\nline-length = {length}\n",
            )


def _run(
    plugin: BlackPlugin,
    action: str,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    enforce: int | None = None,
    findings: Callable[[list[str]], list[LineLengthViolation]] | None = None,
) -> _Run:
    """Run the plugin on a tree with Black and the E501 pass recorded.

    Args:
        plugin: Black plugin under test.
        action: ``check`` or ``fix``.
        root: Directory handed to lintro.
        monkeypatch: Moves the working directory to ``root``.
        enforce: ``enforce.line_length``, or None.
        findings: Violations for a supplement pass, given its files.

    Returns:
        The result with every Black argv and supplement call.
    """
    monkeypatch.chdir(root)
    black_calls: list[list[str]] = []
    supplement_calls: list[tuple[list[str], int | None]] = []

    def fake_black(*, cmd: list[str], **_kwargs: object) -> SubprocessResult:
        black_calls.append(list(cmd))
        return subprocess_result(True, "")

    def fake_supplement(**kwargs: Any) -> list[LineLengthViolation]:
        files = list(kwargs["files"])
        supplement_calls.append((files, kwargs["line_length"]))
        return findings(files) if findings else []

    config = LintroConfig(enforce=EnforceConfig(line_length=enforce))
    with (
        patch.object(plugin, "_get_lintro_config", return_value=config),
        patch.object(plugin, "_run_subprocess_result", side_effect=fake_black),
        patch(
            "lintro.tools.black.definition.check_line_length_violations",
            side_effect=fake_supplement,
        ),
    ):
        result = getattr(plugin, action)([str(root)], {})
    return _Run(result, black_calls, supplement_calls)


@pytest.mark.parametrize("action", ["check", "fix"])
def test_nested_project_supplement_uses_the_length_black_discovers(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    """The reproduction: a nested ``[tool.black]`` sets the E501 length.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
        action: ``check`` or ``fix``.
    """
    _tree(tmp_path, {"pkg": 120})

    run = _run(black_plugin, action, tmp_path / "pkg", monkeypatch)

    assert_that(run.result.success).is_true()
    assert_that(run.supplement_lengths()).is_equal_to({"pkg_mod.py": 120})
    for command in run.black:
        assert_that(command).does_not_contain("--line-length")


@pytest.mark.parametrize("action", ["check", "fix"])
def test_sibling_projects_run_black_and_supplement_per_project(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    """Two projects with different lengths never share an invocation.

    Black would read one config for both files, so each project gets its own
    Black run and E501 pass at its own length.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
        action: ``check`` or ``fix``.
    """
    _tree(tmp_path, {"a": 100, "b": 120})

    run = _run(black_plugin, action, tmp_path, monkeypatch)

    assert_that(run.result.success).is_true()
    assert_that(run.supplement_lengths()).is_equal_to(
        {"a_mod.py": 100, "b_mod.py": 120},
    )
    for names in run.black_files():
        assert_that(names).is_length(1)
    assert_that(
        {name for names in run.black_files() for name in names},
    ).is_equal_to({"a_mod.py", "b_mod.py"})


def test_files_sharing_a_config_stay_one_batch(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Efficient batching: one config means one Black run and one E501 pass.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
    """
    _tree(tmp_path, {"a": None, "b": None})

    run = _run(black_plugin, "check", tmp_path, monkeypatch)

    assert_that(run.black_files()).is_equal_to([["a_mod.py", "b_mod.py"]])
    assert_that(run.supplement).is_length(1)
    assert_that(run.supplement[0][1]).is_none()


@pytest.mark.parametrize("action", ["check", "fix"])
def test_explicit_length_overrides_nested_projects(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    """``enforce.line_length`` wins over every nested table and keeps one batch.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
        action: ``check`` or ``fix``.
    """
    _tree(tmp_path, {"a": 100, "b": 120})

    run = _run(black_plugin, action, tmp_path, monkeypatch, enforce=90)

    assert_that(run.supplement_lengths()).is_equal_to(
        {"a_mod.py": 90, "b_mod.py": 90},
    )
    for names in run.black_files():
        assert_that(names).is_equal_to(["a_mod.py", "b_mod.py"])
    for command in run.black:
        assert_that(command).contains("--line-length", "90")


def test_option_overrides_nested_projects(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ``line_length`` option is an explicit length too.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
    """
    _tree(tmp_path, {"a": 100, "b": 120})
    black_plugin.set_options(line_length=95)

    run = _run(black_plugin, "check", tmp_path, monkeypatch)

    assert_that(set(run.supplement_lengths().values())).is_equal_to({95})
    assert_that(run.black_files()).is_equal_to([["a_mod.py", "b_mod.py"]])


@pytest.mark.parametrize("action", ["check", "fix"])
def test_root_only_config_is_unchanged(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    """Control: files under one root config run exactly as one batch.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
        action: ``check`` or ``fix``.
    """
    _tree(tmp_path, {"a": None, "b": None})
    (tmp_path / "pyproject.toml").write_text("[tool.black]\nline-length = 110\n")

    run = _run(black_plugin, action, tmp_path, monkeypatch)

    assert_that(run.supplement_lengths()).is_equal_to(
        {"a_mod.py": 110, "b_mod.py": 110},
    )
    for names in run.black_files():
        assert_that(names).is_equal_to(["a_mod.py", "b_mod.py"])


@pytest.mark.parametrize("action", ["check", "fix"])
def test_unparseable_config_fails_before_anything_runs(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    """A config Black cannot read fails visibly instead of using a default.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
        action: ``check`` or ``fix``.
    """
    _tree(tmp_path, {"pkg": None})
    broken = tmp_path / "pkg" / "pyproject.toml"
    broken.write_text("[tool.black]\nline-length = \n")

    run = _run(black_plugin, action, tmp_path, monkeypatch)

    assert_that(run.result.success).is_false()
    assert_that(run.result.execution_failed).is_true()
    assert_that(run.result.output).contains(str(broken), "pkg_mod.py")
    assert_that(run.black).is_empty()
    assert_that(run.supplement).is_empty()
    assert_that(black_plugin.incremental_checked).is_empty()
    if action == "fix":
        assert_that(run.result.residual_unknown).is_true()


def test_findings_from_every_group_are_reported_and_recorded(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Findings of each group add up, and all files count as checked.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
    """
    _tree(tmp_path, {"a": 100, "b": 120})

    def findings(files: list[str]) -> list[LineLengthViolation]:
        return [
            LineLengthViolation(
                file=str(tmp_path / name),
                line=1,
                column=9,
                message="Line too long",
            )
            for name in files
            if name.endswith("b_mod.py")
        ]

    run = _run(black_plugin, "check", tmp_path, monkeypatch, findings=findings)

    assert_that(run.result.success).is_false()
    assert_that(run.result.issues_count).is_equal_to(1)
    assert_that(run.result.findings_complete).is_true()
    assert_that(
        sorted(Path(f).name for f in black_plugin.incremental_checked),
    ).is_equal_to(
        ["a_mod.py", "b_mod.py"],
    )


def test_one_group_failing_leaves_nothing_recorded_as_checked(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A supplement that did not run in one group proves nothing for any file.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
    """
    _tree(tmp_path, {"a": 100, "b": 120})

    def fail_second(files: list[str]) -> list[LineLengthViolation]:
        if any(name.endswith("b_mod.py") for name in files):
            raise LineLengthCheckUnavailableError("ruff crashed")
        return []

    run = _run(black_plugin, "check", tmp_path, monkeypatch, findings=fail_second)

    assert_that(run.result.success).is_false()
    assert_that(run.result.execution_failed).is_true()
    assert_that(run.result.findings_complete).is_false()
    assert_that(black_plugin.incremental_checked).is_empty()
    assert_that(run.result.output).contains("ruff crashed")


def test_fix_counts_findings_across_groups(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fix accounting sums every group's unwrappable lines.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
    """
    _tree(tmp_path, {"a": 100, "b": 120})

    def findings(files: list[str]) -> list[LineLengthViolation]:
        return [
            LineLengthViolation(str(tmp_path / n), 1, 9, "Line too long") for n in files
        ]

    run = _run(black_plugin, "fix", tmp_path, monkeypatch, findings=findings)

    assert_that(run.result.success).is_false()
    assert_that(run.result.remaining_issues_count).is_equal_to(2)
    assert_that(run.result.initial_issues_count).is_equal_to(2)
    assert_that(run.result.fixed_issues_count).is_equal_to(0)
