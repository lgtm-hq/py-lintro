"""Ruff format and check get the same line length and target (#3068)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.config.enforce_config import EnforceConfig
from lintro.config.lintro_config import LintroConfig
from lintro.models.core.tool_outcome import Checked, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.tools.core.line_length_resolution import LINE_LENGTH_CONFLICT_SUMMARY
from lintro.tools.ruff.commands import (
    build_ruff_check_command,
    build_ruff_format_command,
)
from lintro.tools.ruff.definition import RuffPlugin
from lintro.utils.tool_metadata import tool_notes


def _flag_values(command: list[str], flag: str) -> list[str]:
    """Return every value passed for ``flag`` in an argv.

    Args:
        command: Native argv.
        flag: Flag whose values to collect.

    Returns:
        Each value following ``flag``, in order.
    """
    return [command[i + 1] for i, arg in enumerate(command[:-1]) if arg == flag]


@pytest.mark.parametrize(
    ("enforce", "expected_length", "expected_target"),
    [
        pytest.param(EnforceConfig(), ["110"], ["py312"], id="options-only"),
        pytest.param(
            EnforceConfig(line_length=100),
            ["100"],
            ["py312"],
            id="enforce-length-option-target",
        ),
        pytest.param(
            EnforceConfig(target_python="py311"),
            ["110"],
            ["py311"],
            id="enforce-target-option-length",
        ),
        pytest.param(
            EnforceConfig(line_length=100, target_python="py311"),
            ["100"],
            ["py311"],
            id="enforce-both",
        ),
    ],
)
def test_format_and_check_builders_agree(
    ruff_plugin: RuffPlugin,
    enforce: EnforceConfig,
    expected_length: list[str],
    expected_target: list[str],
) -> None:
    """Each setting comes from enforce when set, else from the option.

    Args:
        ruff_plugin: Ruff plugin under test.
        enforce: The run's ``enforce`` section.
        expected_length: ``--line-length`` values both commands must carry.
        expected_target: ``--target-version`` values both commands must carry.
    """
    ruff_plugin.set_options(line_length=110, target_version="py312")

    with patch.object(
        ruff_plugin,
        "_get_lintro_config",
        return_value=LintroConfig(enforce=enforce),
    ):
        commands = [
            build_ruff_check_command(ruff_plugin, ["a.py"]),
            build_ruff_format_command(ruff_plugin, ["a.py"], check_only=True),
            build_ruff_format_command(ruff_plugin, ["a.py"]),
        ]

    for command in commands:
        assert_that(_flag_values(command, "--line-length")).is_equal_to(
            expected_length,
        )
        assert_that(_flag_values(command, "--target-version")).is_equal_to(
            expected_target,
        )


@pytest.mark.parametrize(
    ("enforce", "ruff_native", "noted"),
    [
        pytest.param(100, 90, True, id="conflict"),
        pytest.param(100, 100, False, id="equal"),
        pytest.param(None, 90, False, id="native-only"),
    ],
)
def test_ruff_conflict_note_on_final_result(
    ruff_plugin: RuffPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    enforce: int | None,
    ruff_native: int,
    noted: bool,
) -> None:
    """Ruff's result names enforce overriding ``[tool.ruff]``, once.

    Args:
        ruff_plugin: Ruff plugin under test.
        tmp_path: Project directory.
        monkeypatch: Working-directory isolation.
        enforce: ``enforce.line_length``.
        ruff_native: ``[tool.ruff] line-length``.
        noted: Whether the note is expected.
    """
    (tmp_path / "pyproject.toml").write_text(
        f"[tool.ruff]\nline-length = {ruff_native}\n",
    )
    monkeypatch.chdir(tmp_path)
    clean = ToolResult.from_outcome(
        ToolOutcome(execution=Checked(success=True)),
        name="ruff",
        issues=[],
    )

    with (
        patch.object(
            ruff_plugin,
            "_get_lintro_config",
            return_value=LintroConfig(enforce=EnforceConfig(line_length=enforce)),
        ),
        patch("lintro.tools.ruff.check.execute_ruff_check", return_value=clean),
    ):
        result = ruff_plugin.check(["a.py"], {})

    notes = tool_notes(result.metadata)
    assert_that(notes).is_length(1 if noted else 0)
    if noted:
        assert_that(notes[0]["summary"]).is_equal_to(LINE_LENGTH_CONFLICT_SUMMARY)
        assert_that(notes[0]["message"]).contains(
            "ruff used line length 100",
            "line-length 90 in [tool.ruff]",
        )


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        pytest.param(
            {"ruff.toml": "line-length = 120\n"},
            "line-length 120 in ruff.toml",
            id="ruff-toml",
        ),
        pytest.param(
            {
                "ruff.toml": "line-length = 120\n",
                "pyproject.toml": "[tool.ruff]\nline-length = 90\n",
            },
            "line-length 120 in ruff.toml",
            id="ruff-toml-over-pyproject",
        ),
        pytest.param(
            {
                ".ruff.toml": "line-length = 110\n",
                "ruff.toml": "line-length = 120\n",
            },
            "line-length 110 in .ruff.toml",
            id="dot-ruff-toml-first",
        ),
        pytest.param(
            {
                "ruff.toml": "[lint]\nselect = ['E']\n",
                "pyproject.toml": "[tool.ruff]\nline-length = 90\n",
            },
            None,
            id="standalone-without-length-shadows-pyproject",
        ),
        pytest.param(
            {"ruff.toml": "line-length = 100\n"},
            None,
            id="standalone-equal",
        ),
    ],
)
def test_ruff_note_reads_standalone_config_with_ruff_precedence(
    ruff_plugin: RuffPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    files: dict[str, str],
    expected: str | None,
) -> None:
    """The note names the Ruff file Ruff itself would take the value from.

    Args:
        ruff_plugin: Ruff plugin under test.
        tmp_path: Project directory.
        monkeypatch: Working-directory isolation.
        files: Config files to write in the project directory.
        expected: Text naming the native value and file, or None for no note.
    """
    files = {"pyproject.toml": "[project]\nname = 'demo'\n", **files}
    for name, content in files.items():
        (tmp_path / name).write_text(content)
    monkeypatch.chdir(tmp_path)
    clean = ToolResult.from_outcome(
        ToolOutcome(execution=Checked(success=True)),
        name="ruff",
        issues=[],
    )

    with (
        patch.object(
            ruff_plugin,
            "_get_lintro_config",
            return_value=LintroConfig(enforce=EnforceConfig(line_length=100)),
        ),
        patch("lintro.tools.ruff.fix.execute_ruff_fix", return_value=clean),
    ):
        result = ruff_plugin.fix(["a.py"], {})

    notes = tool_notes(result.metadata)
    assert_that(notes).is_length(0 if expected is None else 1)
    if expected is not None:
        assert_that(notes[0]["message"]).contains(
            "ruff used line length 100",
            expected,
        )
