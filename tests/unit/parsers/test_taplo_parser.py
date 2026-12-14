"""Unit tests for taplo parser."""

from __future__ import annotations

import pytest
from assertpy import assert_that

from lintro.parsers.taplo.taplo_parser import (
    parse_taplo_fmt_check,
    parse_taplo_fmt_diff,
    parse_taplo_output,
)


@pytest.mark.parametrize(
    "output",
    [
        None,
        "",
        "   \n  \n   ",
    ],
    ids=["none", "empty", "whitespace_only"],
)
def test_parse_taplo_output_returns_empty_for_no_content(output: str | None) -> None:
    """Parse empty, None, or whitespace-only output returns empty list.

    Args:
        output: The taplo output to parse.
    """
    result = parse_taplo_output(output)
    assert_that(result).is_empty()


def test_parse_taplo_output_extracts_all_fields() -> None:
    """Parse error-level issue extracts all fields correctly."""
    output = """error[invalid_value]: invalid value
  --> pyproject.toml:5:10
   |
 5 | version =
   |          ^ expected a value"""
    result = parse_taplo_output(output)
    assert_that(result).is_length(1)
    assert_that(result[0].file).is_equal_to("pyproject.toml")
    assert_that(result[0].line).is_equal_to(5)
    assert_that(result[0].column).is_equal_to(10)
    assert_that(result[0].level).is_equal_to("error")
    assert_that(result[0].code).is_equal_to("invalid_value")
    assert_that(result[0].message).is_equal_to("invalid value")


@pytest.mark.parametrize(
    ("level", "code", "output"),
    [
        (
            "error",
            "invalid_value",
            "error[invalid_value]: missing value\n  --> file.toml:1:5",
        ),
        (
            "warning",
            "deprecated_syntax",
            "warning[deprecated_syntax]: use new syntax\n  --> file.toml:2:1",
        ),
        (
            "error",
            "expected_table_array",
            "error[expected_table_array]: expected table array\n  --> config.toml:10:1",
        ),
    ],
    ids=["error_invalid_value", "warning_deprecated", "error_expected_table_array"],
)
def test_parse_taplo_output_severity_levels(
    level: str,
    code: str,
    output: str,
) -> None:
    """Parse issues with different severity levels.

    Args:
        level: The expected severity level.
        code: The expected error code.
        output: The taplo output to parse.
    """
    result = parse_taplo_output(output)
    assert_that(result).is_length(1)
    assert_that(result[0].level).is_equal_to(level)
    assert_that(result[0].code).is_equal_to(code)


def test_parse_taplo_output_multiple_issues() -> None:
    """Parse multiple issues from output."""
    output = """error[invalid_value]: first error
  --> file1.toml:1:5
   |
 1 | key =
   |     ^ expected value

error[syntax_error]: second error
  --> file2.toml:10:1
   |
10 | [invalid
   | ^ unclosed bracket

warning[deprecated]: third issue
  --> file3.toml:5:3"""
    result = parse_taplo_output(output)
    assert_that(result).is_length(3)
    assert_that(result[0].line).is_equal_to(1)
    assert_that(result[0].file).is_equal_to("file1.toml")
    assert_that(result[1].line).is_equal_to(10)
    assert_that(result[1].file).is_equal_to("file2.toml")
    assert_that(result[2].line).is_equal_to(5)
    assert_that(result[2].file).is_equal_to("file3.toml")


def test_parse_taplo_output_non_matching_lines_ignored() -> None:
    """Non-matching lines are ignored."""
    output = """Some header text
Taplo version 0.9.0

error[invalid_value]: actual error
  --> pyproject.toml:5:10

Other random output
Done."""
    result = parse_taplo_output(output)
    assert_that(result).is_length(1)
    assert_that(result[0].code).is_equal_to("invalid_value")


def test_parse_taplo_output_file_with_path() -> None:
    """Parse file with directory path."""
    output = """error[invalid_key]: invalid key name
  --> config/settings/app.toml:10:1"""
    result = parse_taplo_output(output)
    assert_that(result[0].file).is_equal_to("config/settings/app.toml")


def test_parse_taplo_output_blank_lines_between_issues() -> None:
    """Handle blank lines between issues."""
    output = """error[error_one]: first
  --> file.toml:1:1


error[error_two]: second
  --> file.toml:5:1"""
    result = parse_taplo_output(output)
    assert_that(result).is_length(2)


# =============================================================================
# Edge case tests
# =============================================================================


def test_parse_taplo_output_unicode_in_message() -> None:
    """Handle Unicode characters in error messages."""
    output = """error[invalid_value]: caractere invalide
  --> file.toml:1:1"""
    result = parse_taplo_output(output)
    assert_that(result).is_length(1)
    assert_that(result[0].message).contains("invalide")


def test_parse_taplo_output_very_long_message() -> None:
    """Handle extremely long error messages."""
    long_text = "x" * 5000
    output = f"""error[long_error]: {long_text}
  --> file.toml:1:1"""
    result = parse_taplo_output(output)
    assert_that(result).is_length(1)
    assert_that(len(result[0].message)).is_equal_to(5000)


def test_parse_taplo_output_very_large_line_number() -> None:
    """Handle very large line numbers."""
    output = """error[error]: error on large line
  --> file.toml:999999:1"""
    result = parse_taplo_output(output)
    assert_that(result).is_length(1)
    assert_that(result[0].line).is_equal_to(999999)


def test_parse_taplo_output_special_chars_in_message() -> None:
    """Handle special characters in error messages."""
    output = """error[special]: Use "quotes" and <brackets> and [arrays]
  --> file.toml:1:1"""
    result = parse_taplo_output(output)
    assert_that(result).is_length(1)
    assert_that(result[0].message).contains("quotes")
    assert_that(result[0].message).contains("<brackets>")


def test_parse_taplo_output_colon_in_message() -> None:
    """Handle colons in error messages."""
    output = """error[invalid]: expected format: key = value
  --> file.toml:1:1"""
    result = parse_taplo_output(output)
    assert_that(result).is_length(1)
    assert_that(result[0].message).contains("key = value")


def test_parse_taplo_output_deeply_nested_path() -> None:
    """Handle deeply nested file paths."""
    deep_path = "a/b/c/d/e/f/g/h/i/j/config.toml"
    output = f"""error[nested]: deep path error
  --> {deep_path}:1:1"""
    result = parse_taplo_output(output)
    assert_that(result).is_length(1)
    assert_that(result[0].file).is_equal_to(deep_path)


def test_parse_taplo_output_code_with_underscores() -> None:
    """Handle error codes with underscores."""
    output = """error[expected_table_array_header]: expected table array
  --> file.toml:1:1"""
    result = parse_taplo_output(output)
    assert_that(result).is_length(1)
    assert_that(result[0].code).is_equal_to("expected_table_array_header")


def test_parse_taplo_output_column_position() -> None:
    """Verify column position is correctly extracted."""
    output = """error[syntax]: error at column
  --> file.toml:5:42"""
    result = parse_taplo_output(output)
    assert_that(result).is_length(1)
    assert_that(result[0].column).is_equal_to(42)


def test_parse_taplo_output_windows_path() -> None:
    """Handle Windows-style paths if present."""
    # Note: Taplo typically uses forward slashes even on Windows,
    # but we test path handling nonetheless
    output = """error[error]: windows path
  --> C:/Users/test/config.toml:1:1"""
    result = parse_taplo_output(output)
    assert_that(result).is_length(1)
    # The path includes drive letter
    assert_that(result[0].file).contains("config.toml")


def test_parse_taplo_output_location_with_extra_spaces() -> None:
    """Handle location line with varying whitespace."""
    output = """error[invalid]: error message
    -->    pyproject.toml:5:10"""
    result = parse_taplo_output(output)
    assert_that(result).is_length(1)
    assert_that(result[0].file).is_equal_to("pyproject.toml")


def test_parse_taplo_output_issue_dataclass_fields() -> None:
    """Verify TaploIssue has correct field defaults."""
    output = """error[test_code]: test message
  --> test.toml:1:1"""
    result = parse_taplo_output(output)
    assert_that(result).is_length(1)
    issue = result[0]

    # Verify all fields are populated
    assert_that(issue.file).is_equal_to("test.toml")
    assert_that(issue.line).is_equal_to(1)
    assert_that(issue.column).is_equal_to(1)
    assert_that(issue.level).is_equal_to("error")
    assert_that(issue.code).is_equal_to("test_code")
    assert_that(issue.message).is_equal_to("test message")


# =============================================================================
# Format check output tests (taplo fmt --check)
# =============================================================================


def test_parse_taplo_output_fmt_check_format() -> None:
    """Parse taplo fmt --check output format.

    Taplo fmt --check outputs:
    ERROR taplo:format_files: the file is not properly formatted path="file.toml"
    """
    output = 'ERROR taplo:format_files: the file is not properly formatted path="/tmp/test.toml"'
    result = parse_taplo_output(output)

    assert_that(result).is_length(1)
    assert_that(result[0].file).is_equal_to("/tmp/test.toml")
    assert_that(result[0].level).is_equal_to("error")
    assert_that(result[0].code).is_equal_to("format")
    assert_that(result[0].message).is_equal_to("the file is not properly formatted")


def test_parse_taplo_output_fmt_check_multiple_files() -> None:
    """Parse taplo fmt --check output with multiple files."""
    output = """ERROR taplo:format_files: the file is not properly formatted path="config.toml"
ERROR taplo:format_files: the file is not properly formatted path="pyproject.toml"
ERROR operation failed error=some files were not properly formatted"""
    result = parse_taplo_output(output)

    assert_that(result).is_length(2)
    assert_that(result[0].file).is_equal_to("config.toml")
    assert_that(result[1].file).is_equal_to("pyproject.toml")


def test_parse_taplo_output_fmt_check_with_info_lines() -> None:
    """Parse taplo fmt --check output with INFO lines mixed in."""
    output = """ INFO taplo:format_files:collect_files: found files total=1 excluded=0
ERROR taplo:format_files: the file is not properly formatted path="test.toml"
ERROR operation failed error=some files were not properly formatted"""
    result = parse_taplo_output(output)

    assert_that(result).is_length(1)
    assert_that(result[0].file).is_equal_to("test.toml")


def test_parse_taplo_output_fmt_check_rust_log_error_format() -> None:
    """Parse taplo fmt --check output when RUST_LOG=error is set.

    When RUST_LOG=error is set, taplo outputs a simplified format without
    the taplo:format_files: prefix.
    """
    output = """ERROR the file is not properly formatted path="/tmp/test.toml"
ERROR operation failed error=some files were not properly formatted"""
    result = parse_taplo_output(output)

    assert_that(result).is_length(1)
    assert_that(result[0].file).is_equal_to("/tmp/test.toml")
    assert_that(result[0].level).is_equal_to("error")
    assert_that(result[0].code).is_equal_to("format")
    assert_that(result[0].message).is_equal_to("the file is not properly formatted")


def test_parse_taplo_output_ansi_codes_stripped() -> None:
    """Strip ANSI escape codes from output for consistent CI/local parsing."""
    # Output with ANSI color codes (common in CI environments)
    output = """\x1b[31merror[invalid_value]: invalid value\x1b[0m
  --> pyproject.toml:5:10"""
    result = parse_taplo_output(output)
    assert_that(result).is_length(1)
    assert_that(result[0].file).is_equal_to("pyproject.toml")
    assert_that(result[0].code).is_equal_to("invalid_value")


_RED = "\x1b[31m"
_GREEN = "\x1b[32m"
_RESET = "\x1b[0m"


def _file_header(path: str) -> str:
    return f"diff a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"


def _replace_hunk(old: str, new: str) -> str:
    return f"@@ -0,1 +0,1 @@\n{_RED}-{old}{_RESET}\n{_GREEN}+{new}{_RESET}\n"


_DIFF_ONLY = _file_header("/proj/[c].toml") + _replace_hunk("x=1", "x = 1")
_INFO_LINE = ' INFO taplo:format_files:collect_files: found files total=1 files=["/proj/[c].toml"]\n'


def test_parse_taplo_fmt_check_reads_diff_header_without_log_line() -> None:
    """A ``--diff`` header names the file when taplo's ERROR line was lost (#3709)."""
    result = parse_taplo_fmt_check(stdout=_DIFF_ONLY, stderr=_INFO_LINE)
    assert_that([(i.file, i.code) for i in result]).is_equal_to(
        [("/proj/[c].toml", "format")],
    )


def test_parse_taplo_fmt_check_reports_a_file_once_from_diff_and_log_line() -> None:
    """The diff header and the ERROR line for one file give one finding."""
    stderr = (
        _INFO_LINE + "ERROR taplo:format_files: the file is not properly formatted "
        'path="/proj/[c].toml"\n'
    )
    result = parse_taplo_fmt_check(stdout=_DIFF_ONLY, stderr=stderr)
    assert_that([(i.file, i.code) for i in result]).is_equal_to(
        [("/proj/[c].toml", "format")],
    )


def test_parse_taplo_fmt_diff_skips_a_header_inside_a_multiline_string() -> None:
    """Context lines are printed verbatim, so TOML content can look like a header.

    Taplo 0.10 output for a file whose multiline string holds a fake diff and
    hunk header next to an unformatted ``x=1``. Only the real file is reported.
    """
    stdout = (
        _file_header("/proj/real.toml")
        + _replace_hunk("x=1", "x = 1")
        + "@@ -1,5 +1,5 @@\n"
        's = """\n'
        "diff a/fake.toml b/fake.toml\n"
        "--- a/fake.toml\n"
        "+++ b/fake.toml\n"
        '"""\n'
        "@@ -6,1 +6,1 @@\n"
        f"{_RED}-y=2{_RESET}\n"
        f"{_GREEN}+y = 2{_RESET}\n"
    )
    assert_that(parse_taplo_fmt_diff(stdout)).is_equal_to(["/proj/real.toml"])


def test_parse_taplo_fmt_diff_reads_files_after_an_empty_hunk() -> None:
    """A hunk with no lines is followed by one blank line, then the next file."""
    stdout = (
        _file_header("/proj/a.toml")
        + _replace_hunk("a=1", "a = 1")
        + "@@ -1,0 +1,0 @@\n\n"
        + _file_header("/proj/b.toml")
        + _replace_hunk("b=1", "b = 1")
    )
    assert_that(parse_taplo_fmt_diff(stdout)).is_equal_to(
        ["/proj/a.toml", "/proj/b.toml"],
    )


def test_parse_taplo_fmt_check_keeps_stderr_diagnostics_out_of_the_patch() -> None:
    """A parse error on stderr is a finding; the same text on stdout is not."""
    parse_error = "error[syntax]: invalid TOML\n  --> /proj/bad.toml:1:2\n"
    result = parse_taplo_fmt_check(stdout=parse_error, stderr=parse_error)
    assert_that([(i.file, i.code, i.line) for i in result]).is_equal_to(
        [("/proj/bad.toml", "syntax", 1)],
    )


def test_parse_taplo_output_decodes_an_escaped_quote_in_the_log_path() -> None:
    r"""Taplo logs ``a"b.toml`` as ``path="a\\"b.toml"``; that is one file.

    The diff names the file raw and the log line escapes the quote. Both must
    decode to the same path, or the run reports a second, truncated one.
    """
    stderr = (
        "ERROR taplo:format_files: the file is not properly formatted "
        'path="/proj/a\\"b.toml"\n'
    )
    stdout = _file_header('/proj/a"b.toml') + _replace_hunk("x=1", "x = 1")
    assert_that([i.file for i in parse_taplo_output(stderr)]).is_equal_to(
        ['/proj/a"b.toml'],
    )
    assert_that(
        [i.file for i in parse_taplo_fmt_check(stdout=stdout, stderr=stderr)],
    ).is_equal_to(['/proj/a"b.toml'])


@pytest.mark.parametrize(
    ("escaped", "decoded"),
    [
        ("/p/back\\\\slash.toml", "/p/back\\slash.toml"),
        ("/p/tab\\there.toml", "/p/tab\there.toml"),
        ("/p/bell\\u{7}.toml", "/p/bell\x07.toml"),
    ],
    ids=["backslash", "tab", "unicode_escape"],
)
def test_parse_taplo_output_decodes_rust_debug_escapes_in_paths(
    escaped: str,
    decoded: str,
) -> None:
    """Every escape Rust's ``Debug`` writes in a path decodes back to the file name.

    Args:
        escaped: The path as taplo logs it.
        decoded: The file name on disk.
    """
    line = f'ERROR the file is not properly formatted path="{escaped}"'
    assert_that([i.file for i in parse_taplo_output(line)]).is_equal_to([decoded])


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/p/x b/y.toml", ["/p/x b/y.toml"]),
        ("", []),
    ],
    ids=["separator_inside_path", "empty_path"],
)
def test_parse_taplo_fmt_diff_header_names_one_path_twice(
    path: str,
    expected: list[str],
) -> None:
    """A header naming one path twice is a finding, even with ``" b/"`` in it.

    Args:
        path: The path in a well-formed file header.
        expected: The files the parser should report.
    """
    stdout = _file_header(path) + _replace_hunk("x=1", "x = 1")
    assert_that(parse_taplo_fmt_diff(stdout)).is_equal_to(expected)


@pytest.mark.parametrize(
    "stdout",
    [
        "diff a//p/one.toml b//p/two.toml\n--- a//p/one.toml\n+++ b//p/two.toml\n",
        " diff a//p/x.toml b//p/x.toml\n--- a//p/x.toml\n+++ b//p/x.toml\n",
        "diff a//p/x.toml b//p/x.toml\n",
    ],
    ids=["different_halves", "indented", "no_file_lines"],
)
def test_parse_taplo_fmt_diff_ignores_a_malformed_header(stdout: str) -> None:
    """Only a full, consistent ``diff``/``---``/``+++`` header names a file.

    Args:
        stdout: Candidate patch text.
    """
    assert_that(parse_taplo_fmt_diff(stdout)).is_empty()


_LS = " "


def test_parse_taplo_fmt_diff_counts_only_lf_as_a_line_break() -> None:
    """A U+2028 inside a TOML string does not end a line (#3709 review).

    ``str.splitlines`` would cut the string at each separator, the six-line
    context hunk would end early, and the fake header after it would be read
    as a second file.
    """
    stdout = (
        _file_header("/proj/real.toml")
        + _replace_hunk("x=1", "x = 1")
        + "@@ -1,6 +1,6 @@\n"
        's = """\n' + f"A{_LS}" * 10 + "B\n"
        "diff a/fake.toml b/fake.toml\n"
        "--- a/fake.toml\n"
        "+++ b/fake.toml\n"
        '"""\n'
    )
    assert_that(parse_taplo_fmt_diff(stdout)).is_equal_to(["/proj/real.toml"])
    assert_that(
        parse_taplo_fmt_diff(stdout, targets=["/proj/real.toml", "fake.toml"]),
    ).is_equal_to(["/proj/real.toml"])


def test_parse_taplo_output_keeps_a_line_separator_inside_a_snippet() -> None:
    """A U+2028 in a quoted source line cannot start a fake diagnostic."""
    output = (
        "error[invalid_value]: invalid value\n"
        "  --> /proj/real.toml:1:5\n"
        "   |\n"
        f' 1 | s = "{_LS}error[fake]: no\n'
        "   |     ^ expected a value\n"
    )
    assert_that(
        [(i.file, i.code) for i in parse_taplo_output(output)],
    ).is_equal_to([("/proj/real.toml", "invalid_value")])


def test_parse_taplo_fmt_check_finds_a_file_name_with_a_newline() -> None:
    """A known target named ``a<LF>b.toml`` is read across physical lines.

    Taplo's log line was dropped, so the patch is the only report.
    """
    path = "/proj/a\nb.toml"
    stdout = _file_header(path) + _replace_hunk("x=1", "x = 1")
    result = parse_taplo_fmt_check(stdout=stdout, stderr=_INFO_LINE, targets=[path])
    assert_that([(i.file, i.code) for i in result]).is_equal_to([(path, "format")])


def test_parse_taplo_fmt_diff_with_targets_never_builds_a_path_from_fragments() -> None:
    """A file name holding a whole fake header yields only the known target."""
    path = "/proj/p\ndiff a/q b/q\n--- a/q\n+++ b/q\nz"
    stdout = _file_header(path) + _replace_hunk("x=1", "x = 1")
    assert_that(parse_taplo_fmt_diff(stdout, targets=[path])).is_equal_to([path])
    assert_that(parse_taplo_fmt_diff(stdout, targets=["/proj/other.toml"])).is_empty()
