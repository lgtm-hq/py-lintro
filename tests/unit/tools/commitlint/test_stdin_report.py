"""Reading commitlint's machine-readable stdin-mode report (#3620)."""

from __future__ import annotations

import json
from pathlib import Path

from assertpy import assert_that

from lintro.tools.commitlint.stdin_report import (
    REPORT_MARKER,
    REPORT_TOKEN_ENV,
    read_stdin_report,
    report_channel,
)

_RUN_KEY = "0123abcd"


def _line(report: object, *, key: str = _RUN_KEY) -> str:
    """Build the line lintro's formatter prints.

    Args:
        report: The report object.
        key: The run token the line carries.

    Returns:
        The report line.
    """
    return f"{REPORT_MARKER}{key} {json.dumps(report)}"


def _result(
    *,
    errors: list[dict[str, object]],
    warnings: list[dict[str, object]],
) -> dict[str, object]:
    """Build a report holding one linted message.

    Args:
        errors: Its error-level entries.
        warnings: Its warning-level entries.

    Returns:
        The report object.
    """
    return {
        "results": [
            {
                "input": "feat: bad thing\n\nbody\n",
                "errors": errors,
                "warnings": warnings,
            },
        ],
    }


def test_findings_keep_any_rule_name_and_their_level() -> None:
    """Plugin rule names with slashes, scopes and dots are read as they are."""
    report = _result(
        errors=[{"level": 2, "name": "team/subject", "message": "bad subject"}],
        warnings=[{"level": 1, "name": "@scope/x.y_z", "message": "scoped"}],
    )

    parsed = read_stdin_report(f"noise\n{_line(report)}\n", _RUN_KEY)

    assert_that(parsed).is_not_none()
    assert parsed is not None
    assert_that(
        [(i.rule, i.level, i.file, i.message) for i in parsed.errors],
    ).is_equal_to([("team/subject", "error", "feat: bad thing", "bad subject")])
    assert_that([(i.rule, i.level) for i in parsed.warnings]).is_equal_to(
        [("@scope/x.y_z", "warning")],
    )
    assert_that(parsed.rules_missing).is_false()


def test_line_without_this_runs_token_is_ignored() -> None:
    """Text that imitates the report without the run's token is no report."""
    forged = _line(_result(errors=[], warnings=[]), key="guessed")

    assert_that(read_stdin_report(forged, _RUN_KEY)).is_none()


def test_report_like_text_is_not_a_report() -> None:
    """Commitlint's human report syntax never counts as the report."""
    human = "⧗   --- input ---\nbad\n✖   config invalid [type-empty]\n"

    assert_that(read_stdin_report(human, _RUN_KEY)).is_none()


def test_malformed_report_is_no_report() -> None:
    """A report line whose JSON is not a lint report proves nothing."""
    entries = [
        f"{REPORT_MARKER}{_RUN_KEY} {{not json",
        _line({"results": "nope"}),
        _line(_result(errors=[{"name": "x"}], warnings=[])),
    ]

    assert_that([read_stdin_report(e, _RUN_KEY) for e in entries]).is_equal_to(
        [None, None, None],
    )


def test_no_rules_report_is_flagged() -> None:
    """Commitlint's ``empty-rules`` finding marks a config without rules."""
    report = _result(
        errors=[{"level": 2, "name": "empty-rules", "message": "Please add rules"}],
        warnings=[],
    )

    parsed = read_stdin_report(_line(report), _RUN_KEY)

    assert_that(parsed).is_not_none()
    assert parsed is not None
    assert_that(parsed.rules_missing).is_true()


def test_channel_writes_a_private_formatter_and_removes_it() -> None:
    """The formatter exists for the run only and reads the run's token."""
    with report_channel() as channel:
        formatter = Path(channel.args[1])
        source = formatter.read_text(encoding="utf-8")
        assert_that(channel.args[0]).is_equal_to("--format")
        assert_that(channel.env).is_equal_to({REPORT_TOKEN_ENV: channel.token})
        assert_that(source).contains(REPORT_TOKEN_ENV, REPORT_MARKER)

    assert_that(formatter.exists()).is_false()
    assert_that(channel.token).matches(r"^[0-9a-f]{32}$")


def test_unicode_line_separators_inside_the_report_do_not_split_it() -> None:
    """A message holding U+2028, U+2029 or U+0085 still yields its report.

    ``JSON.stringify`` leaves those characters unescaped, so the report line
    must be cut at line feeds only.
    """
    report = {
        "results": [
            {
                "input": "feat: x\n\nbody\u2028more\u2029and\u0085end",
                "errors": [],
                "warnings": [],
            },
        ],
    }
    line = f"{REPORT_MARKER}{_RUN_KEY} {json.dumps(report, ensure_ascii=False)}"

    parsed = read_stdin_report(f"{line}\r\n", _RUN_KEY)

    assert_that(parsed).is_not_none()
    assert parsed is not None
    assert_that(parsed.errors).is_empty()
    assert_that(parsed.warnings).is_empty()


def test_report_for_a_blank_input_is_read_without_a_subject() -> None:
    """A report whose ``input`` is blank still yields its findings."""
    report = {
        "results": [
            {
                "input": "  \n",
                "errors": [
                    {"level": 2, "name": "subject-empty", "message": "no subject"},
                ],
                "warnings": [],
            },
        ],
    }

    parsed = read_stdin_report(_line(report), _RUN_KEY)

    assert_that(parsed).is_not_none()
    assert parsed is not None
    assert_that([(issue.rule, issue.file) for issue in parsed.errors]).is_equal_to(
        [("subject-empty", "")],
    )
