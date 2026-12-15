"""Ruff unsafe fixes are opt-in and never applied by a probe (#3745)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, cast
from unittest.mock import patch

import pytest
from assertpy import assert_that

if TYPE_CHECKING:
    from lintro.models.core.tool_result import ToolResult
    from lintro.tools.ruff.definition import RuffPlugin


#: The Ruff flags that decide which fixes a run applies.
_FIX_FLAGS: frozenset[str] = frozenset(
    {
        "--fix",
        "--no-fix",
        "--fix-only",
        "--no-fix-only",
        "--unsafe-fixes",
        "--no-unsafe-fixes",
    },
)

#: Flags that keep a check read-only whatever Ruff's own config says.
_READ_ONLY: list[str] = ["--no-fix", "--no-fix-only"]


def _unsafe_only_report(filename: str) -> str:
    """Build a Ruff JSON report with one finding only an unsafe fix removes.

    Args:
        filename: File the finding names.

    Returns:
        The report Ruff prints for an ``F841`` its safe fix pass left alone.
    """
    return json.dumps(
        [
            {
                "code": "F841",
                "message": "Local variable `x` is assigned to but never used",
                "filename": filename,
                "location": {"row": 2, "column": 5},
                "end_location": {"row": 2, "column": 6},
                "fix": {"applicability": "unsafe", "edits": []},
            },
        ],
    )


def _fix_flags(
    ruff_plugin: RuffPlugin,
    temp_python_file: str,
    options: dict[str, object],
) -> tuple[list[list[str]], ToolResult]:
    """Run the real fix path with Ruff stubbed, recording each argv.

    Args:
        ruff_plugin: Real Ruff plugin under test mode.
        temp_python_file: File handed to the fix.
        options: Runtime options for ``fix``.

    Returns:
        For every Ruff call, its fix-related flags, and the fix result.
    """
    report = _unsafe_only_report(temp_python_file)
    calls: list[list[str]] = []

    def fake_run(**kwargs: object) -> tuple[bool, str]:
        """Record one Ruff call's fix flags and answer with the report.

        Args:
            **kwargs: Arguments the fix path passed to ``_run_subprocess``.

        Returns:
            Ruff's exit status and report.
        """
        cmd = cast("list[str]", kwargs["cmd"])
        calls.append([arg for arg in cmd if arg in _FIX_FLAGS])
        return False, report

    with (
        patch(
            "lintro.plugins.execution_preparation.verify_tool_version",
            return_value=None,
        ),
        patch.object(ruff_plugin, "_run_subprocess", side_effect=fake_run),
    ):
        result = ruff_plugin.fix([temp_python_file], {"format": False, **options})
    return calls, result


@pytest.mark.parametrize(
    ("options", "fix_flags"),
    [
        pytest.param({}, ["--fix", "--no-fix-only"], id="default-defers-to-ruff"),
        pytest.param(
            {"unsafe_fixes": False},
            ["--fix", "--no-unsafe-fixes", "--no-fix-only"],
            id="explicit-off",
        ),
        pytest.param(
            {"unsafe_fixes": True},
            ["--fix", "--unsafe-fixes", "--no-fix-only"],
            id="opt-in",
        ),
    ],
)
def test_fix_argv_applies_unsafe_fixes_only_on_opt_in(
    ruff_plugin: RuffPlugin,
    temp_python_file: str,
    options: dict[str, object],
    fix_flags: list[str],
) -> None:
    """The fix path runs one check and one fix, with the unsafe flag as asked.

    No other Ruff call is made: a ``--fix --unsafe-fixes`` probe would write
    the unsafe fixes to disk. The check is read-only even when Ruff's own
    ``fix`` or ``fix-only`` is set, and the fix pass reports what remains.
    """
    calls, _result = _fix_flags(ruff_plugin, temp_python_file, options)

    assert_that(calls).is_equal_to([_READ_ONLY, fix_flags])


@pytest.mark.parametrize(
    ("options", "hinted"),
    [
        pytest.param({}, True, id="default"),
        pytest.param({"unsafe_fixes": False}, True, id="explicit-off"),
        pytest.param({"unsafe_fixes": True}, False, id="opt-in"),
    ],
)
def test_unsafe_fix_hint_comes_from_the_fix_report(
    ruff_plugin: RuffPlugin,
    temp_python_file: str,
    options: dict[str, object],
    hinted: bool,
) -> None:
    """The opt-in hint reads the fix report's applicability, not a second run.

    The finding stays remaining and not auto-fixable either way; only the
    summary's hint differs.
    """
    calls, result = _fix_flags(ruff_plugin, temp_python_file, options)

    assert_that(calls).is_length(2)
    assert_that(result.issues).extracting("code", "fixable").is_equal_to(
        [("F841", False)],
    )
    assert_that("ruff:unsafe_fixes=True" in (result.output or "")).is_equal_to(
        hinted,
    )


def test_unsafe_fixes_default_is_unset(ruff_plugin: RuffPlugin) -> None:
    """Unset, not False, so Ruff's own ``unsafe-fixes`` setting still applies."""
    assert_that(ruff_plugin.definition.default_options).contains_entry(
        {"unsafe_fixes": None},
    )
    assert_that(ruff_plugin.options.get("unsafe_fixes")).is_none()
