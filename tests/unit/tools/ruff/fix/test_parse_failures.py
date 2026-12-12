"""Ruff fix reports must retain rejected-record evidence at every stage."""

from __future__ import annotations

import json
import subprocess  # nosec B404 - constructs process results and timeout exceptions only
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from assertpy import assert_that

if TYPE_CHECKING:
    from lintro.tools.ruff.definition import RuffPlugin


_SYNTAX_ERROR = '{"file": "syntax.py", "message": "Expected expression", "code": null}'
_MIXED_REPORT = f"[{{}}, {_SYNTAX_ERROR}]"


@pytest.mark.parametrize("format_stage", ["disabled", "complete", "timeout"])
def test_fix_retains_larger_lint_report_through_formatting(
    ruff_plugin: RuffPlugin,
    temp_python_file: str,
    format_stage: str,
) -> None:
    """New lint findings remain counted even if a later format invocation times out."""
    initial = json.loads(_SYNTAX_ERROR)
    later = {**initial, "message": "Expected statement"}
    reports: list[tuple[bool, str] | subprocess.TimeoutExpired] = [
        (False, json.dumps([initial])),
    ]
    if format_stage != "disabled":
        reports.append((False, f"Would reformat: {temp_python_file}\n"))
    reports.append((False, json.dumps([initial, later])))
    if format_stage == "complete":
        reports.append((True, ""))
    elif format_stage == "timeout":
        reports.append(subprocess.TimeoutExpired(cmd=["ruff", "format"], timeout=30))
    with (
        patch(
            "lintro.plugins.execution_preparation.verify_tool_version",
            return_value=None,
        ),
        patch.object(ruff_plugin, "_run_subprocess", side_effect=reports),
    ):
        result = ruff_plugin.fix(
            [temp_python_file],
            {"format": format_stage != "disabled", "unsafe_fixes": True},
        )

    assert_that(result.success).is_false()
    assert_that(result.issues).extracting("message").is_equal_to(
        ["Expected expression", "Expected statement"],
    )
    assert_that(result.timed_out).is_equal_to(format_stage == "timeout")
    assert_that(result.initial_issues_count).is_equal_to(
        2 if format_stage == "disabled" else 3,
    )
    assert_that(result.fixed_issues_count).is_equal_to(int(format_stage == "complete"))
    assert_that(result.remaining_issues_count).is_equal_to(
        3 if format_stage == "timeout" else 2,
    )
    assert_that(result.issues_count).is_equal_to(result.remaining_issues_count)
    assert_that(result.parse_failures_count).is_not_none().is_zero()


@pytest.mark.parametrize("stage", ["initial", "final", "both", "lint-disabled"])
@pytest.mark.parametrize("returncode", [0, 1])
@pytest.mark.parametrize(
    ("report", "failures"),
    [
        ("[{}]", 1),
        ('[{"filename": "a.py"}]', 1),
        ("[null, 42]", 2),
        ("[null,", 1),
        ("{}", 1),
        ('{"filename":', 1),
    ],
)
def test_fix_rejects_incomplete_diagnostics(
    ruff_plugin: RuffPlugin,
    temp_python_file: str,
    stage: str,
    returncode: int,
    report: str,
    failures: int,
) -> None:
    """Real discovery, commands and parsers fail closed on rejected records."""
    initial = report if stage != "final" else "[]"
    final = report if stage in ("final", "both") else "[]"
    reports = [initial, final] if stage != "lint-disabled" else [initial]
    with (
        patch(
            "lintro.plugins.execution_preparation.verify_tool_version",
            return_value=None,
        ),
        patch(
            "subprocess.run",
            side_effect=[
                subprocess.CompletedProcess(["ruff"], returncode, output, "")
                for output in reports
            ],
        ),
    ):
        result = ruff_plugin.fix(
            [temp_python_file],
            {"format": False, "lint_fix": stage != "lint-disabled"},
        )

    assert_that(result.success).is_false()
    assert_that(result.parse_failures_count).is_equal_to(
        failures * (2 if stage == "both" else 1),
    )
    assert_that(result.issues).is_empty()
    assert_that(
        (
            result.initial_issues_count,
            result.fixed_issues_count,
            result.remaining_issues_count,
            result.issues_count,
        ),
    ).is_equal_to((0, 0, 0, 0))


@pytest.mark.parametrize("stage", ["format-check", "lint-fix", "unsafe", "format"])
def test_fix_retains_parse_failures_across_timeouts(
    ruff_plugin: RuffPlugin,
    temp_python_file: str,
    stage: str,
) -> None:
    """Later timeouts retain usable null-code issues and all earlier rejections."""
    reports: list[tuple[bool, str] | subprocess.TimeoutExpired] = [
        (False, _MIXED_REPORT),
    ]
    if stage == "format":
        reports.append((True, ""))  # Initial format check
    if stage in ("unsafe", "format"):
        reports.append((False, _MIXED_REPORT))  # Lint fix
    if stage == "format":
        reports.append((True, "[{}]"))  # Unsafe probe
    reports.append(subprocess.TimeoutExpired(cmd=["ruff"], timeout=30))
    with (
        patch(
            "lintro.plugins.execution_preparation.verify_tool_version",
            return_value=None,
        ),
        patch.object(ruff_plugin, "_run_subprocess", side_effect=reports),
    ):
        result = ruff_plugin.fix(
            [temp_python_file],
            {"format": stage in ("format-check", "format"), "unsafe_fixes": False},
        )

    expected_failures = {"format-check": 1, "lint-fix": 1, "unsafe": 2, "format": 3}
    assert_that(result.parse_failures_count).is_equal_to(expected_failures[stage])
    assert_that(result.success).is_false()
    # The unsafe probe's timeout is optional; its earlier parse evidence is not.
    assert_that(result.timed_out).is_equal_to(stage != "unsafe")
    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.issues).extracting("code").is_equal_to([""])


@pytest.mark.parametrize("report", [_MIXED_REPORT, f'{{"filename":\n{_SYNTAX_ERROR}'])
def test_fix_accumulates_unsafe_probe_rejections(
    ruff_plugin: RuffPlugin,
    temp_python_file: str,
    report: str,
) -> None:
    """An unusable unsafe report cannot erase the remaining syntax error."""
    with (
        patch(
            "lintro.plugins.execution_preparation.verify_tool_version",
            return_value=None,
        ),
        patch.object(
            ruff_plugin,
            "_run_subprocess",
            side_effect=[
                (False, report),
                (False, report),
                (True, "[{}, null]"),
            ],
        ),
    ):
        result = ruff_plugin.fix(
            [temp_python_file],
            {"format": False, "unsafe_fixes": False},
        )

    assert_that(result.parse_failures_count).is_equal_to(4)
    assert_that(result.success).is_false()
    assert_that(result.remaining_issues_count).is_equal_to(1)
    assert_that(result.issues).extracting("message").is_equal_to(
        ["Expected expression"],
    )


@pytest.mark.parametrize("fixed", [True, False])
def test_fix_accepts_null_code_diagnostics(
    ruff_plugin: RuffPlugin,
    temp_python_file: str,
    fixed: bool,
) -> None:
    """A null rule code remains a usable diagnostic in both fix measurements."""
    report = f"[{_SYNTAX_ERROR}]"
    with (
        patch(
            "lintro.plugins.execution_preparation.verify_tool_version",
            return_value=None,
        ),
        patch.object(
            ruff_plugin,
            "_run_subprocess",
            side_effect=[(False, report), (fixed, "[]" if fixed else report)],
        ),
    ):
        result = ruff_plugin.fix(
            [temp_python_file],
            {"format": False, "unsafe_fixes": True},
        )

    assert_that(result.parse_failures_count).is_not_none().is_zero()
    assert_that(result.success).is_equal_to(fixed)
    assert_that(result.initial_issues_count).is_equal_to(1)
    assert_that(result.initial_issues[0].get_code()).is_empty()
    assert_that(result.remaining_issues_count).is_equal_to(int(not fixed))
    assert_that(result.fixed_issues_count).is_equal_to(int(fixed))


@pytest.mark.parametrize("output", ["", "[]"])
def test_fix_empty_reports_stay_clean(
    ruff_plugin: RuffPlugin,
    temp_python_file: str,
    output: str,
) -> None:
    """Valid empty reports remain successful through the same real fix path."""
    with (
        patch(
            "lintro.plugins.execution_preparation.verify_tool_version",
            return_value=None,
        ),
        patch.object(ruff_plugin, "_run_subprocess", return_value=(True, output)),
    ):
        result = ruff_plugin.fix([temp_python_file], {"format": False})

    assert_that(result.success).is_true()
    assert_that(result.parse_failures_count).is_not_none().is_zero()
    assert_that(result.issues_count).is_zero()


@pytest.mark.parametrize("ansi", [False, True])
@pytest.mark.parametrize(
    ("suffix", "failures_per_report"),
    [
        ("", 0),
        ("warning: cache [cache]/ruff is unavailable\n", 0),
        (
            "warning: The top-level linter settings are deprecated:\n"
            "  - 'ignore' -> 'lint.ignore'\n"
            "  - 'select' -> 'lint.select'\n",
            0,
        ),
        (
            "warning: The following rules have been removed and ignoring them has no effect:\n"
            "    - ANN101\n"
            "    - UP027\n\n",
            0,
        ),
        (
            "warning: The following rules have been removed and ignoring them has no effect:\n"
            "    - `missing-type-self` (`ANN101`)\n"
            "    - `unpacked-list-comprehension` (`UP027`)\n\n",
            0,
        ),
        ("error: Failed to read [cache]/other.py (os error 2)\n", 1),
        ("Ruff failed\n  Cause: configuration error\n", 1),
        ("[]", 1),
        ("[", 1),
        ("null", 1),
        ("42", 1),
        ('"diagnostics"', 1),
        ("garbage", 1),
    ],
)
def test_fix_suffix_retains_measurements_and_failure_evidence(
    ruff_plugin: RuffPlugin,
    temp_python_file: str,
    suffix: str,
    failures_per_report: int,
    ansi: bool,
) -> None:
    """Initial, final and unsafe reads retain findings without hiding bad suffixes."""
    if ansi:
        suffix = f"\x1b[1;33m{suffix}\x1b[0m\n"
    initial = [
        {"filename": temp_python_file, "message": "unused import", "code": "F401"},
        {"filename": temp_python_file, "message": "undefined name", "code": "F821"},
    ]
    with (
        patch(
            "lintro.plugins.execution_preparation.verify_tool_version",
            return_value=None,
        ),
        patch(
            "subprocess.run",
            side_effect=[
                subprocess.CompletedProcess(
                    ["ruff"],
                    1,
                    json.dumps(items, indent=2),
                    suffix,
                )
                for items in (initial, initial[1:], initial[1:])
            ],
        ),
    ):
        result = ruff_plugin.fix(
            [temp_python_file],
            {"format": False, "unsafe_fixes": False},
        )

    assert_that(result.success).is_false()
    assert_that(result.initial_issues).extracting("code").is_equal_to(["F401", "F821"])
    assert_that(result.issues).extracting("code", "message").is_equal_to(
        [("F821", "undefined name")],
    )
    assert_that(result.parse_failures_count).is_equal_to(3 * failures_per_report)
    assert_that(
        (
            result.initial_issues_count,
            result.fixed_issues_count,
            result.remaining_issues_count,
            result.issues_count,
        ),
    ).is_equal_to((2, 1, 1, 1))
