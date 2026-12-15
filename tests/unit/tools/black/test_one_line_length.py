"""Black and its E501 supplement measure one line length (#3068)."""

from __future__ import annotations

from collections.abc import Callable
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
from lintro.tools.core.line_length_resolution import LINE_LENGTH_CONFLICT_SUMMARY
from lintro.utils.tool_metadata import tool_notes
from tests.unit.tools.subprocess_helpers import subprocess_result


def _project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    black_native: int | None,
) -> Path:
    """Create a project whose ``[tool.black]`` may set a line length.

    Args:
        tmp_path: Project directory.
        monkeypatch: Moves the working directory into the project.
        black_native: ``[tool.black] line-length``, or None to leave it unset.

    Returns:
        A Python file inside the project.
    """
    table = "" if black_native is None else f"line-length = {black_native}\n"
    (tmp_path / "pyproject.toml").write_text(f"[tool.black]\n{table}")
    target = tmp_path / "module.py"
    target.write_text("x = 1\n")
    monkeypatch.chdir(tmp_path)
    return target


def _run_black(
    plugin: BlackPlugin,
    action: str,
    target: Path,
    config: LintroConfig,
) -> tuple[list[list[str]], list[int | None], ToolResult]:
    """Run Black, recording its argv and every E501 supplement's length.

    Args:
        plugin: Black plugin under test.
        action: ``check`` or ``fix``.
        target: File to run on.
        config: Lintro configuration the run sees.

    Returns:
        Black argv per pass, supplement line length per pass, and the result.
    """
    commands: list[list[str]] = []
    lengths: list[int | None] = []

    def fake_black(*, cmd: list[str], **_kwargs: object) -> SubprocessResult:
        commands.append(list(cmd))
        return subprocess_result(True, "")

    def fake_supplement(**kwargs: Any) -> list[object]:
        lengths.append(kwargs["line_length"])
        return []

    run: Callable[[list[str], dict[str, object]], ToolResult] = getattr(
        plugin,
        action,
    )
    with (
        patch.object(plugin, "_get_lintro_config", return_value=config),
        patch.object(plugin, "_run_subprocess_result", side_effect=fake_black),
        patch(
            "lintro.tools.black.definition.check_line_length_violations",
            side_effect=fake_supplement,
        ),
    ):
        result = run([str(target)], {})
    return commands, lengths, result


def _flag_values(command: list[str], flag: str) -> list[str]:
    """Return every value passed for ``flag`` in an argv.

    Args:
        command: Native argv.
        flag: Flag whose values to collect.

    Returns:
        Each value following ``flag``, in order.
    """
    return [command[i + 1] for i, arg in enumerate(command[:-1]) if arg == flag]


@pytest.mark.parametrize("action", ["check", "fix"])
@pytest.mark.parametrize(
    ("enforce", "option", "black_native", "expected"),
    [
        pytest.param(EnforceConfig(line_length=100), None, None, 100, id="enforce"),
        # Black reads [tool.black] itself and gets no flag; the E501 pass is
        # handed the same number (#3079).
        pytest.param(EnforceConfig(), None, 100, 100, id="native"),
        pytest.param(EnforceConfig(), None, None, None, id="nothing-set"),
        pytest.param(EnforceConfig(), 110, 100, 110, id="option"),
        pytest.param(EnforceConfig(line_length=100), 100, 100, 100, id="equal"),
        pytest.param(EnforceConfig(line_length=100), 88, 88, 100, id="conflict"),
        pytest.param(
            EnforceConfig(target_python="py311"),
            100,
            88,
            100,
            id="target-python-only",
        ),
    ],
)
def test_supplement_uses_the_length_black_runs_with(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    enforce: EnforceConfig,
    option: int | None,
    black_native: int | None,
    expected: int | None,
) -> None:
    """Every E501 pass gets the length Black formats to.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Project directory.
        monkeypatch: Working-directory isolation.
        action: ``check`` or ``fix``.
        enforce: The run's ``enforce`` section.
        option: Black's ``line_length`` option, as config loading fills it.
        black_native: ``[tool.black] line-length``.
        expected: The one length every E501 pass must use, or None when it
            reads its own configuration.
    """
    target = _project(tmp_path, monkeypatch, black_native)
    if option is not None:
        black_plugin.set_options(line_length=option)

    commands, lengths, result = _run_black(
        black_plugin,
        action,
        target,
        LintroConfig(enforce=enforce),
    )

    assert_that(result.success).is_true()
    assert_that(lengths).is_not_empty()
    assert_that(set(lengths)).is_equal_to({expected})
    # Black is handed a flag only for an explicit length; from [tool.black]
    # alone it reads the file itself.
    explicit = enforce.line_length is not None or option is not None
    for command in commands:
        assert_that(_flag_values(command, "--line-length")).is_equal_to(
            [str(expected)] if explicit else [],
        )
        if enforce.target_python:
            assert_that(_flag_values(command, "--target-version")).is_equal_to(
                [enforce.target_python],
            )


@pytest.mark.parametrize("action", ["check", "fix"])
def test_without_enforce_black_argv_is_unchanged(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    """With no enforce, Black's own flags are exactly the option-based ones.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Project directory.
        monkeypatch: Working-directory isolation.
        action: ``check`` or ``fix``.
    """
    target = _project(tmp_path, monkeypatch, black_native=90)
    black_plugin.set_options(line_length=90, target_version="py312")

    commands, lengths, _ = _run_black(black_plugin, action, target, LintroConfig())

    for command in commands:
        flags = [arg for arg in command if arg.startswith("--") and arg != "--check"]
        assert_that(flags).is_equal_to(["--line-length", "--target-version"])
        assert_that(_flag_values(command, "--line-length")).is_equal_to(["90"])
        assert_that(_flag_values(command, "--target-version")).is_equal_to(
            ["py312"],
        )
    assert_that(set(lengths)).is_equal_to({90})


@pytest.mark.parametrize("action", ["check", "fix"])
def test_without_any_black_length_supplement_reads_ruff_config(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    """With no enforce, option or Black length, nothing passes a length.

    Ruff's E501 supplement then reads its own config (a nested
    ``pyproject.toml`` or a ``ruff.toml``) exactly as before #3068.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Project directory.
        monkeypatch: Working-directory isolation.
        action: ``check`` or ``fix``.
    """
    target = _project(tmp_path, monkeypatch, black_native=None)
    (tmp_path / "ruff.toml").write_text("line-length = 120\n")

    commands, lengths, _ = _run_black(black_plugin, action, target, LintroConfig())

    assert_that(lengths).is_not_empty()
    assert_that(set(lengths)).is_equal_to({None})
    for command in commands:
        assert_that(command).does_not_contain("--line-length")


@pytest.mark.parametrize("action", ["check", "fix"])
@pytest.mark.parametrize(
    ("enforce", "black_native", "noted"),
    [
        pytest.param(100, 88, True, id="conflict"),
        pytest.param(100, 100, False, id="equal"),
        pytest.param(100, None, False, id="enforce-only"),
        pytest.param(None, 88, False, id="native-only"),
    ],
)
def test_conflict_note_only_on_disagreement_and_once(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    enforce: int | None,
    black_native: int | None,
    noted: bool,
) -> None:
    """One note names both values and sources, only when they differ.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Project directory.
        monkeypatch: Working-directory isolation.
        action: ``check`` or ``fix`` (fix runs several passes).
        enforce: ``enforce.line_length``.
        black_native: ``[tool.black] line-length``.
        noted: Whether the note is expected.
    """
    target = _project(tmp_path, monkeypatch, black_native)
    config = LintroConfig(
        enforce=EnforceConfig(line_length=enforce),
        config_path=str(tmp_path / ".lintro-config.yaml"),
    )

    _, _, result = _run_black(black_plugin, action, target, config)

    notes = tool_notes(result.metadata)
    assert_that(notes).is_length(1 if noted else 0)
    if noted:
        assert_that(notes[0]["summary"]).is_equal_to(LINE_LENGTH_CONFLICT_SUMMARY)
        assert_that(notes[0]["message"]).contains(
            "line length 100 from enforce.line_length in .lintro-config.yaml",
            "line-length 88 in [tool.black]",
        )
