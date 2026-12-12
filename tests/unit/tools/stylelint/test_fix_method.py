"""Tests for StylelintPlugin.fix method."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.tools.stylelint.definition import StylelintPlugin
from tests.test_samples_helpers import copy_sample
from tests.unit.tools.conftest import record_subprocess_argv
from tests.unit.tools.stylelint.conftest import make_ctx

INITIAL_JSON = (
    '[{"source":"/tmp/a.css","warnings":['
    '{"line":2,"column":10,"rule":"color-hex-length","severity":"error",'
    '"text":"Expected \\"#FFFFFF\\" to be \\"#FFF\\" (color-hex-length)"},'
    '{"line":5,"column":8,"rule":"block-no-empty","severity":"error",'
    '"text":"Empty block (block-no-empty)"}]}]'
)
# After --fix: color-hex-length auto-fixed, empty block remains.
REMAINING_JSON = (
    '[{"source":"/tmp/a.css","warnings":['
    '{"line":4,"column":8,"rule":"block-no-empty","severity":"error",'
    '"text":"Empty block (block-no-empty)"}]}]'
)
CLEAN_JSON = '[{"source":"/tmp/a.css","errored":false,"warnings":[]}]'
NO_CONFIG = "ConfigurationError: No configuration provided for /tmp/a.css"


@pytest.mark.parametrize("stage", [0, 1, 2], ids=["initial", "fix", "verification"])
@pytest.mark.parametrize(
    "report",
    [
        "null",
        "[]\nnotice\n[null]",
        '[null]\n[{"source":"a.css","warnings":[]}]',
        '[{"source":"a.css","warnings":[]}]\n[null]',
        "null\n[]",
        "[]\nnull",
        "null\n" + REMAINING_JSON,
        REMAINING_JSON + "\nnull",
    ],
)
def test_invalid_report_cannot_verify_a_stylelint_fix(
    stylelint_plugin: StylelintPlugin,
    tmp_path: Path,
    stage: int,
    report: str,
) -> None:
    """An exit-zero invalid report at any JSON stage makes fix accounting unknown."""
    outputs = [(False, INITIAL_JSON), (True, CLEAN_JSON), (True, CLEAN_JSON)]
    outputs[stage] = (True, report)
    with (
        patch.object(
            stylelint_plugin,
            "prepare",
            return_value=make_ctx(tmp_path, ["a.css"]),
        ),
        patch.object(
            stylelint_plugin,
            "_get_executable_command",
            return_value=["stylelint"],
        ),
        patch.object(stylelint_plugin, "_run_subprocess", side_effect=outputs),
    ):
        result = stylelint_plugin.fix([str(tmp_path / "a.css")], {})

    assert_that(result.success).is_false()
    assert_that(result.parse_failures_count).is_not_none().is_positive()
    assert_that(result.fixed_issues_count).is_none()
    assert_that(result.remaining_issues_count).is_none()
    if stage:
        assert_that(result.initial_issues).is_length(2)


def test_fix_preserves_warnings_exposed_by_recheck(
    stylelint_plugin: StylelintPlugin,
    tmp_path: Path,
) -> None:
    """One initial warning growing to two does not erase the post-fix report."""
    with (
        patch.object(
            stylelint_plugin,
            "_prepare_execution",
            return_value=make_ctx(tmp_path, ["a.css"]),
        ),
        patch.object(
            stylelint_plugin,
            "_get_executable_command",
            return_value=["stylelint"],
        ),
        patch.object(
            stylelint_plugin,
            "_run_subprocess",
            side_effect=[
                (False, REMAINING_JSON),
                (False, INITIAL_JSON),
                (False, INITIAL_JSON),
            ],
        ),
    ):
        result = stylelint_plugin.fix([str(tmp_path / "a.css")], {})

    assert_that(result.success).is_false()
    assert_that(result.initial_issues).is_length(1)
    assert_that(result.initial_issues_count).is_equal_to(2)
    assert_that(result.fixed_issues_count).is_not_none().is_zero()
    assert_that(result.remaining_issues_count).is_equal_to(2)
    assert_that(result.issues_count).is_equal_to(2)
    assert_that(result.issues).extracting("code").is_equal_to(
        ["color-hex-length", "block-no-empty"],
    )
    assert_that(result.output).is_not_none().contains(
        "Found 2 issue(s)",
    ).does_not_contain("Fixed")


def test_fix_partial_preserves_invariant(
    stylelint_plugin: StylelintPlugin,
    tmp_path: Path,
) -> None:
    """Fix reports fixed/remaining counts satisfying the count invariant."""
    copy_sample(
        tmp_path,
        "tools",
        "web",
        "stylelint",
        "stylelint_fix_input.css",
        dest_name="a.css",
    )

    # check -> fix -> re-check
    outputs = [
        (False, INITIAL_JSON),
        (False, INITIAL_JSON),
        (False, REMAINING_JSON),
    ]

    with (
        patch.object(stylelint_plugin, "_prepare_execution") as prep,
        patch.object(stylelint_plugin, "_run_subprocess", side_effect=outputs),
        patch.object(
            stylelint_plugin,
            "_get_executable_command",
            return_value=["stylelint"],
        ),
    ):
        prep.return_value = make_ctx(tmp_path, ["a.css"])
        result = stylelint_plugin.fix([str(tmp_path / "a.css")], {})

    assert_that(result.initial_issues_count).is_equal_to(2)
    assert_that(result.fixed_issues_count).is_equal_to(1)
    assert_that(result.remaining_issues_count).is_equal_to(1)
    fixed = result.fixed_issues_count or 0
    remaining = result.remaining_issues_count or 0
    assert_that(fixed + remaining).is_equal_to(result.initial_issues_count)
    assert_that(result.success).is_false()
    assert_that(result.output).is_not_none().contains("Fixed 1")


def test_fix_all_resolved(
    stylelint_plugin: StylelintPlugin,
    tmp_path: Path,
) -> None:
    """Fix succeeds when every issue is auto-fixed."""
    copy_sample(
        tmp_path,
        "tools",
        "web",
        "stylelint",
        "stylelint_violations.css",
        dest_name="a.css",
    )

    outputs = [
        (False, INITIAL_JSON),
        (True, CLEAN_JSON),
        (True, CLEAN_JSON),
    ]

    with (
        patch.object(stylelint_plugin, "_prepare_execution") as prep,
        patch.object(stylelint_plugin, "_run_subprocess", side_effect=outputs),
        patch.object(
            stylelint_plugin,
            "_get_executable_command",
            return_value=["stylelint"],
        ),
    ):
        prep.return_value = make_ctx(tmp_path, ["a.css"])
        result = stylelint_plugin.fix([str(tmp_path / "a.css")], {})

    assert_that(result.success).is_true()
    assert_that(result.remaining_issues_count).is_equal_to(0)
    assert_that(result.fixed_issues_count).is_equal_to(2)
    assert_that(result.output).is_not_none().contains("successfully auto-fixed")


def test_fix_uses_fix_flag(
    stylelint_plugin: StylelintPlugin,
    tmp_path: Path,
) -> None:
    """The fix path invokes stylelint with the --fix flag."""
    copy_sample(
        tmp_path,
        "tools",
        "web",
        "stylelint",
        "stylelint_violations.css",
        dest_name="a.css",
    )

    outputs = [
        (True, CLEAN_JSON),
        (True, CLEAN_JSON),
        (True, CLEAN_JSON),
    ]
    commands: list[list[str]] = []

    with (
        patch.object(stylelint_plugin, "_prepare_execution") as prep,
        patch.object(
            stylelint_plugin,
            "_run_subprocess",
            side_effect=record_subprocess_argv(commands, outputs=outputs),
        ),
        patch.object(
            stylelint_plugin,
            "_get_executable_command",
            return_value=["stylelint"],
        ),
    ):
        prep.return_value = make_ctx(tmp_path, ["a.css"])
        result = stylelint_plugin.fix([str(tmp_path / "a.css")], {})

    assert_that(commands[1]).contains("--fix")
    assert_that(commands[0]).does_not_contain("--fix")
    assert_that(result.success).is_true()


def test_fix_skips_when_no_config(
    stylelint_plugin: StylelintPlugin,
    tmp_path: Path,
) -> None:
    """Fix returns a non-error skip when no stylelint config exists."""
    copy_sample(
        tmp_path,
        "tools",
        "web",
        "stylelint",
        "stylelint_red.css",
        dest_name="a.css",
    )

    with (
        patch.object(stylelint_plugin, "_prepare_execution") as prep,
        patch.object(
            stylelint_plugin,
            "_run_subprocess",
            return_value=(False, NO_CONFIG),
        ),
        patch.object(
            stylelint_plugin,
            "_get_executable_command",
            return_value=["stylelint"],
        ),
    ):
        prep.return_value = make_ctx(tmp_path, ["a.css"])
        result = stylelint_plugin.fix([str(tmp_path / "a.css")], {})

    assert_that(result.success).is_true()
    assert_that(result.output).is_not_none().contains("no stylelint configuration")
