"""Unit tests for yamllint parser."""

from __future__ import annotations

import pytest
from assertpy import assert_that

from lintro.parsers.yamllint.yamllint_parser import parse_yamllint_output


@pytest.mark.parametrize(
    "output",
    [
        "",
        "   \n  \n   ",
    ],
    ids=["empty", "whitespace_only"],
)
def test_parse_yamllint_output_returns_empty_for_no_content(output: str) -> None:
    """Parse empty or whitespace-only output returns empty list.

    Args:
        output: The yamllint output string to parse.
    """
    result = parse_yamllint_output(output)
    assert_that(result).is_empty()


@pytest.mark.parametrize(
    "level,output_line",
    [
        ("error", "config.yml:10:5: [error] trailing spaces (trailing-spaces)"),
        (
            "warning",
            'test.yml:3:1: [warning] missing document start "---" (document-start)',
        ),
    ],
)
def test_parse_yamllint_output_severity_levels(level: str, output_line: str) -> None:
    """Parse issues with different severity levels.

    Args:
        level: The expected severity level.
        output_line: The yamllint output line to parse.
    """
    result = parse_yamllint_output(output_line)
    assert_that(result).is_length(1)
    assert_that(result[0].level.value.lower()).is_equal_to(level)


def test_parse_yamllint_output_extracts_all_fields() -> None:
    """Parse error-level issue extracts all fields correctly."""
    output = "config.yml:10:5: [error] trailing spaces (trailing-spaces)"
    result = parse_yamllint_output(output)
    assert_that(result).is_length(1)
    assert_that(result[0].file).is_equal_to("config.yml")
    assert_that(result[0].line).is_equal_to(10)
    assert_that(result[0].column).is_equal_to(5)
    assert_that(result[0].message).is_equal_to("trailing spaces")
    assert_that(result[0].rule).is_equal_to("trailing-spaces")


def test_parse_yamllint_output_multiple_issues() -> None:
    """Parse multiple issues."""
    output = """config.yml:5:10: [error] trailing spaces (trailing-spaces)
config.yml:10:1: [warning] missing document start (document-start)
other.yml:3:15: [error] line too long (line-length)"""
    result = parse_yamllint_output(output)
    assert_that(result).is_length(3)
    assert_that(result[0].file).is_equal_to("config.yml")
    assert_that(result[1].line).is_equal_to(10)
    assert_that(result[2].file).is_equal_to("other.yml")


def test_parse_yamllint_output_non_matching_lines_ignored() -> None:
    """Non-matching lines are ignored."""
    output = """Some header text
config.yml:5:10: [error] trailing spaces (trailing-spaces)
Other random output"""
    result = parse_yamllint_output(output)
    assert_that(result).is_length(1)


def test_parse_yamllint_output_issue_without_rule() -> None:
    """Parse issue without rule in parentheses."""
    output = "config.yml:5:10: [error] trailing spaces"
    result = parse_yamllint_output(output)
    assert_that(result).is_length(1)
    assert_that(result[0].rule).is_none()


def test_parse_yamllint_output_complex_message() -> None:
    """Parse issue with complex message."""
    output = "test.yml:11:81: [error] line too long (149 > 80 characters) (line-length)"
    result = parse_yamllint_output(output)
    assert_that(result).is_length(1)
    assert_that(result[0].message).contains("line too long")


def test_parse_yamllint_output_blank_lines_between_issues() -> None:
    """Handle blank lines between issues."""
    output = """config.yml:5:10: [error] error one (rule1)

config.yml:10:1: [warning] warning one (rule2)"""
    result = parse_yamllint_output(output)
    assert_that(result).is_length(2)


def test_parse_yamllint_output_ansi_codes_stripped() -> None:
    """Strip ANSI escape codes from output for consistent CI/local parsing."""
    # Output with ANSI color codes (common in CI environments)
    output = "\x1b[31mconfig.yml:10:5: [error] trailing spaces (trailing-spaces)\x1b[0m"
    result = parse_yamllint_output(output)
    assert_that(result).is_length(1)
    assert_that(result[0].file).is_equal_to("config.yml")
    assert_that(result[0].rule).is_equal_to("trailing-spaces")


_STANDARD_OUTPUT = """m.yaml
  1:1       warning  missing document start "---"  (document-start)
  2:5       error    too many spaces after colon  (colons)

other.yaml
  7:3       error    syntax error: expected ',' or ']', but got ':' (syntax)
"""

_COLORED_OUTPUT = (
    "\x1b[4mm.yaml\x1b[0m\n"
    "  \x1b[2m1:1\x1b[0m       \x1b[33mwarning\x1b[0m  "
    'missing document start "---"  \x1b[2m(document-start)\x1b[0m\n'
)

_GITHUB_OUTPUT = """::group::m.yaml
::warning file=m.yaml,line=1,col=1::1:1 [document-start] missing document start "---"
::error file=m.yaml,line=2,col=5::2:5 [colons] too many spaces after colon
::endgroup::

::group::other.yaml
::error file=other.yaml,line=7,col=3::7:3 syntax error: expected ',' (syntax)
::endgroup::
"""


def test_parse_yamllint_output_standard_format() -> None:
    """The ``standard`` format yields every finding with its file header."""
    result = parse_yamllint_output(_STANDARD_OUTPUT)

    assert_that(
        [(i.file, i.line, i.column, i.level.value.lower(), i.rule) for i in result],
    ).is_equal_to(
        [
            ("m.yaml", 1, 1, "warning", "document-start"),
            ("m.yaml", 2, 5, "error", "colons"),
            ("other.yaml", 7, 3, "error", "syntax"),
        ],
    )
    assert_that(result[0].message).is_equal_to('missing document start "---"')


def test_parse_yamllint_output_colored_format() -> None:
    """The ``colored`` format parses like ``standard`` once colours are stripped."""
    result = parse_yamllint_output(_COLORED_OUTPUT)

    assert_that([(i.file, i.line, i.rule) for i in result]).is_equal_to(
        [("m.yaml", 1, "document-start")],
    )


def test_parse_yamllint_output_github_format() -> None:
    """The ``github`` format yields every finding, syntax errors included."""
    result = parse_yamllint_output(_GITHUB_OUTPUT)

    assert_that(
        [(i.file, i.line, i.column, i.level.value.lower(), i.rule) for i in result],
    ).is_equal_to(
        [
            ("m.yaml", 1, 1, "warning", "document-start"),
            ("m.yaml", 2, 5, "error", "colons"),
            ("other.yaml", 7, 3, "error", "syntax"),
        ],
    )
    assert_that(result[2].message).is_equal_to("syntax error: expected ','")


_LONG_LINE = "line too long (90 > 80 characters)"

_LONG_LINE_OUTPUT = {
    "parsable": (f"m.yaml:1:81: [warning] {_LONG_LINE} (line-length)",),
    "standard": ("m.yaml", f"  1:81      warning  {_LONG_LINE}  (line-length)"),
    "colored": (
        "\x1b[4mm.yaml\x1b[0m",
        f"  \x1b[2m1:81\x1b[0m      \x1b[33mwarning\x1b[0m  {_LONG_LINE}  "
        "\x1b[2m(line-length)\x1b[0m",
    ),
    "github": (
        "::group::m.yaml",
        f"::warning file=m.yaml,line=1,col=81::1:81 [line-length] {_LONG_LINE}",
        "::endgroup::",
    ),
}


@pytest.mark.parametrize("output_format", sorted(_LONG_LINE_OUTPUT))
def test_parse_yamllint_output_keeps_parenthesized_message(
    output_format: str,
) -> None:
    """A message ending in parentheses is kept whole beside its rule, in any format.

    Args:
        output_format: yamllint output format under test.
    """
    result = parse_yamllint_output("\n".join(_LONG_LINE_OUTPUT[output_format]))

    assert_that(
        [(i.line, i.column, i.rule, i.message) for i in result],
    ).is_equal_to([(1, 81, "line-length", _LONG_LINE)])
