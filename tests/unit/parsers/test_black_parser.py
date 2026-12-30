"""Tests for Black parser utilities."""

from __future__ import annotations

from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.parsers.black.black_parser import (
    black_inspected_paths,
    black_recheck_report,
    black_report_parse_failures,
    black_verdict_output,
    parse_black_output,
)


@pytest.mark.parametrize("metadata_first", [True, False])
@pytest.mark.parametrize(
    ("metadata", "covered"),
    [
        ("line_length: 88", True),
        ("target_version: ['py311']", True),
        ("error: cannot format broken.py: Cannot parse: 1:0: invalid", False),
    ],
)
def test_black_coverage_distinguishes_configuration_metadata_from_errors(
    tmp_path: Path,
    metadata_first: bool,
    metadata: str,
    covered: bool,
) -> None:
    """Error lines invalidate coverage even beside a valid per-file confirmation."""
    file = tmp_path / "example.py"
    file.touch()
    confirmation = f"{file.name} already well formatted, good job."
    lines = [metadata, confirmation] if metadata_first else [confirmation, metadata]

    inspected = black_inspected_paths(
        "\n".join(lines),
        files=[file.name],
        cwd=str(tmp_path),
    )

    assert inspected == (frozenset({str(file)}) if covered else None)


@pytest.mark.parametrize("reason", ["The required version `1` differs!", ""])
def test_recheck_without_discovery_keeps_only_the_reason(reason: str) -> None:
    """Settings never count as a report, but why Black stopped is kept.

    Args:
        reason: Last line that Black prints.
    """
    settings = "Using configuration from project root.\nexclude: (?x)\nreformatted a.py"

    last = f"Oh no! 💥 💔 💥 {reason}" if reason else ""

    report = black_verdict_output(black_recheck_report(f"{settings}\n\n{last}\n"))

    assert_that(report).is_equal_to(reason or "Black reported no input sources.")


def test_parse_black_output_would_reformat_single_file() -> None:
    """Parse a single-file 'would reformat' message into one issue."""
    output = (
        "would reformat src/app.py\nAll done! 💥 💔 💥\n1 file would be reformatted."
    )
    issues = parse_black_output(output)
    assert_that(issues).is_length(1)
    assert_that(issues[0].file).ends_with("src/app.py")
    assert_that(issues[0].message).contains("Would reformat")


def test_parse_black_output_reformatted_multiple_files() -> None:
    """Parse multi-file 'reformatted' output into per-file issues."""
    output = (
        "reformatted a.py\nreformatted b.py\nAll done! ✨ 🍰 ✨\n2 files reformatted"
    )
    issues = parse_black_output(output)
    files = {i.file for i in issues}
    assert_that(files).is_equal_to({"a.py", "b.py"})
    assert_that(all("Reformatted" in i.message for i in issues)).is_true()


def test_parse_black_output_no_issues() -> None:
    """Return empty list when Black reports no issues."""
    output = "All done! ✨ 🍰 ✨\n1 file left unchanged."
    issues = parse_black_output(output)
    assert_that(issues).is_equal_to([])


def test_parse_black_output_ansi_codes_stripped() -> None:
    """Strip ANSI escape codes from output for consistent CI/local parsing."""
    # Output with ANSI color codes (common in CI environments)
    output = "\x1b[1mwould reformat src/app.py\x1b[0m\n1 file would be reformatted."
    issues = parse_black_output(output)
    assert_that(issues).is_length(1)
    assert_that(issues[0].file).ends_with("src/app.py")


def test_parse_black_output_applied_uses_past_tense() -> None:
    """In applied (fix) context, 'would reformat' becomes 'Reformatted file'.

    Regression test for #1423: the pre-fix ``--check`` output used to build a
    fix result's detected issues must not read as preview-tense "Would
    reformat file" once the changes are applied.
    """
    output = "would reformat src/app.py\n1 file would be reformatted."
    issues = parse_black_output(output, applied=True)
    assert_that(issues).is_length(1)
    assert_that(issues[0].file).ends_with("src/app.py")
    assert_that(issues[0].message).is_equal_to("Reformatted file")


def test_parse_black_output_check_mode_keeps_preview_tense() -> None:
    """Default (check) context keeps the preview-tense 'Would reformat file'."""
    output = "would reformat src/app.py\n1 file would be reformatted."
    issues = parse_black_output(output)
    assert_that(issues[0].message).is_equal_to("Would reformat file")


@pytest.mark.parametrize("check", [True, False])
@pytest.mark.parametrize("unchanged,failed", [(0, 0), (1, 0), (0, 1), (3, 4)])
def test_native_summary_counts_include_trailing_clauses(
    check: bool,
    unchanged: int,
    failed: int,
) -> None:
    """Whole native summaries supply counts even with unchanged or failed files."""
    summary = "2 files " + ("would be reformatted" if check else "reformatted")
    if unchanged:
        tense = "would be left unchanged" if check else "left unchanged"
        summary += f", {unchanged} file{'s' if unchanged > 1 else ''} {tense}"
    if failed:
        tense = "would fail to reformat" if check else "failed to reformat"
        summary += f", {failed} file{'s' if failed > 1 else ''} {tense}"
    output = f"All done!\n\x1b[1m{summary}.\x1b[0m\n"

    issues = parse_black_output(output)

    assert_that(issues).is_length(2)
    assert_that([issue.file for issue in issues]).is_equal_to(["<unknown>"] * 2)
    assert_that(black_report_parse_failures(output, issues)).is_equal_to(2)
    per_file = ("would reformat" if check else "reformatted") + " a.py\n"
    partial_output = per_file + output
    assert_that(
        black_report_parse_failures(partial_output, parse_black_output(partial_output)),
    ).is_equal_to(1)


@pytest.mark.parametrize(
    "filename",
    [
        "2 files would be reformatted.py",
        "2 files reformatted.py",
        "src/2 files would be reformatted.py",
        "2 files would be reformatted, 1 file would be left unchanged.py",
        "2 files reformatted, 1 file failed to reformat.py",
    ],
)
@pytest.mark.parametrize("check", [True, False])
def test_summary_like_filenames_do_not_override_native_count(
    filename: str,
    check: bool,
) -> None:
    """A filename's apparent count cannot invalidate a fully parsed report."""
    diagnostic = "would reformat" if check else "reformatted"
    summary = "would be reformatted" if check else "reformatted"
    output = f"{diagnostic} {filename}\n1 file {summary}.\n"

    issues = parse_black_output(output)

    assert_that([issue.file for issue in issues]).is_equal_to([filename])
    assert_that(black_report_parse_failures(output, issues)).is_zero()
    assert_that(parse_black_output(filename)).is_empty()
    assert_that(
        parse_black_output(f"error: cannot format {filename}: invalid"),
    ).is_empty()


@pytest.mark.parametrize("prefix", [" ", "+", "-"], ids=["context", "added", "deleted"])
@pytest.mark.parametrize("color", [False, True], ids=["plain", "ansi"])
@pytest.mark.parametrize(
    "separator",
    ["", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"],
    ids=["none", "vt", "ff", "fs", "gs", "rs", "nel", "ls", "ps"],
)
@pytest.mark.parametrize(
    ("report", "expected_files", "failures"),
    [
        ("", [], 0),
        (
            "would reformat actual.py\n1 file would be reformatted.\n",
            ["actual.py"],
            0,
        ),
        ("1 file would be reformatted.\n", ["<unknown>"], 1),
    ],
    ids=["no-report", "identified", "summary-only"],
)
def test_diff_rows_cannot_supply_native_findings_or_summary_counts(
    prefix: str,
    color: bool,
    separator: str,
    report: str,
    expected_files: list[str],
    failures: int,
) -> None:
    """Source separators cannot detach pseudo-records from their diff prefix."""
    payload = [
        "reformatted phantom.py",
        "would reformat ghost.py",
        "9 files would be reformatted.",
        "8 files reformatted, 1 file left unchanged.",
    ]
    start = f'message = """a{separator}' if separator else ""
    rows = "\n".join(prefix + start + line for line in payload)
    if color:
        rows = "\x1b[32m" + rows + "\x1b[0m"
    output = f"--- actual.py\n+++ actual.py\n@@ -1,4 +1,4 @@\n{rows}\n{report}"

    issues = parse_black_output(output)

    assert_that([issue.file for issue in issues]).is_equal_to(expected_files)
    assert_that(black_report_parse_failures(output, issues)).is_equal_to(failures)


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"], ids=["lf", "crlf", "cr"])
@pytest.mark.parametrize("check", [True, False], ids=["preview", "applied"])
@pytest.mark.parametrize("color", [False, True], ids=["plain", "ansi"])
@pytest.mark.parametrize("identified", [True, False], ids=["partial", "summary-only"])
def test_native_row_endings_preserve_records_and_missing_summary_entries(
    ending: str,
    check: bool,
    color: bool,
    identified: bool,
) -> None:
    """Real row boundaries preserve native records and fail closed on lost paths."""
    record = "would reformat" if check else "reformatted"
    summary = "would be reformatted" if check else "reformatted"
    lines = ([f"{record} actual.py"] if identified else []) + [
        "All done!",
        f"2 files {summary}.",
    ]
    if color:
        lines = [f"\x1b[1m{line}\x1b[0m" for line in lines]
    output = ending.join(lines) + ending

    issues = parse_black_output(output)

    expected = ["actual.py"] if identified else ["<unknown>", "<unknown>"]
    assert_that([issue.file for issue in issues]).is_equal_to(expected)
    assert_that(black_report_parse_failures(output, issues)).is_equal_to(
        1 if identified else 2,
    )


@pytest.mark.parametrize("indent", ["  ", "\t"], ids=["spaces", "tab"])
def test_intentionally_indented_pseudo_records_are_not_native_reports(
    indent: str,
) -> None:
    """Black emits native records at column zero, even outside a unified diff."""
    output = (
        f"{indent}would reformat ghost.py\n"
        f"{indent}reformatted phantom.py\n"
        f"{indent}9 files would be reformatted.\n"
        f"{indent}8 files reformatted.\n"
    )

    assert_that(parse_black_output(output)).is_empty()
    assert_that(black_report_parse_failures(output, [])).is_zero()


@pytest.mark.parametrize(
    ("reported", "failures"),
    [
        ("pkg/mod.py", 0),
        ("./pkg/mod.py", 0),
        ("pkg/../pkg/mod.py", 0),
        ("{root}/pkg/mod.py", 0),
        ("pkg/mo", 1),
        ("other.py", 1),
    ],
    ids=["exact", "dot", "parent", "absolute", "truncated", "foreign"],
)
def test_reported_names_must_match_an_input(
    tmp_path: Path,
    reported: str,
    failures: int,
) -> None:
    """Only names that spell a Black input count as identified findings."""
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text("x=1\n", encoding="utf-8")
    output = f"would reformat {reported.format(root=tmp_path)}\n"
    issues = parse_black_output(output)

    assert_that(
        black_report_parse_failures(
            output,
            issues,
            files=["pkg/mod.py"],
            cwd=str(tmp_path),
        ),
    ).is_equal_to(failures)
    assert_that(black_report_parse_failures(output, issues)).is_zero()
