"""``max_target_bytes`` leaves files over the limit out of the scan (#3650).

Semgrep applies ``--max-target-bytes`` only to files it discovers in a
directory; lintro names every file, so it applies the limit itself, with
Semgrep's size grammar, and names the skipped files in a note.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.enums.action import Action
from lintro.models.core.tool_result import ToolResult
from lintro.plugins.subprocess_executor import SubprocessResult
from lintro.tools.semgrep.definition import SemgrepPlugin
from lintro.tools.semgrep.size_limit import (
    drop_oversized_files,
    parse_size,
    size_note,
)
from lintro.utils.json_output import serialize_tool_result
from lintro.utils.summary_tables import print_summary_table
from lintro.utils.tool_metadata import ToolNote, tool_notes


# Every case was run through the pinned ``semgrep scan --max-target-bytes``:
# the accepted values scan, the rejected ones exit 2 (or 1 for infinity)
# before or while selecting targets.
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (2000, 2000),
        ("2000", 2000),
        ("1_000", 1000),
        ("+100", 100),
        ("00", 0),
        ("0", 0),
        (0, 0),
        ("-1", -1),
        (-5, -5),
        (" 100 ", 100),
        ("1.5MB", 1_500_000),
        ("1.5mb", 1_500_000),
        ("1.5kB", 1500),
        ("1.5B", 1),
        ("1 b", 1),
        ("512KiB", 524_288),
        ("1Mib", 2**20),
        ("2 GiB", 2 * 2**30),
        ("1  MB", 1_000_000),
        ("1TB", 10**12),
        ("1e3KB", 1_000_000),
        ("1.5E+3kb", 1_500_000),
        ("1e-3KB", 1),
        (".5KB", 500),
        ("5.KB", 5000),
        ("-.5KB", -500),
        ("1_0KB", 10_000),
        ("1.95KiB", 1996),
        ("-1MB", -1_000_000),
        (2**62 - 257, 2**62 - 257),
    ],
    ids=[
        "int",
        "digits",
        "underscore",
        "plus_sign",
        "leading_zero",
        "zero_string",
        "zero_int",
        "negative_string",
        "negative_int",
        "surrounding_space_stripped",
        "decimal_unit",
        "lowercase_unit",
        "mixed_case_unit",
        "fraction_of_a_byte_truncated",
        "space_and_lowercase_b",
        "binary_unit",
        "binary_unit_lowercase_ib",
        "space_before_unit",
        "two_spaces_before_unit",
        "terabytes",
        "exponent_with_unit",
        "signed_exponent_with_unit",
        "negative_exponent_with_unit",
        "leading_point",
        "trailing_point",
        "negative_fraction",
        "underscore_with_unit",
        "binary_fraction_truncated",
        "negative_with_unit",
        "largest_accepted",
    ],
)
def test_parse_size_reads_what_semgrep_accepts(value: int | str, expected: int) -> None:
    """Read every form the pinned semgrep executable accepts, as it does.

    Args:
        value: Option value.
        expected: Bytes Semgrep reads it as.
    """
    assert_that(parse_size(value)).is_equal_to(expected)


@pytest.mark.parametrize(
    "value",
    [
        "1.5",
        "1.0",
        "1e6",
        "1E6",
        "-1.5",
        "1e3",
        "0x10",
        "0b1",
        "_1",
        "1__0",
        "1_",
        "1.5_KB",
        "1._5KB",
        ".KB",
        "1.5.5KB",
        "1\tKB",
        "1k",
        "1M",
        "1KBB",
        "5 MB B",
        "MB",
        "1.5XB",
        "1K\u0131B",
        "1K\u0130B",
        "1\u212aB",
        "infKB",
        "nanMB",
        "1e400MB",
        "1e20MB",
        "9e18B",
        str(2**62 - 1),
        10**350,
        "",
        True,
        1.5,
    ],
    ids=[
        "unitless_fraction",
        "unitless_point_zero",
        "unitless_exponent",
        "unitless_upper_exponent",
        "unitless_negative_fraction",
        "unitless_small_exponent",
        "hex",
        "binary_literal",
        "leading_underscore",
        "double_underscore",
        "trailing_underscore",
        "underscore_before_unit",
        "underscore_after_point",
        "point_only",
        "two_points",
        "tab_before_unit",
        "k_without_b",
        "m_without_b",
        "doubled_unit",
        "three_tokens",
        "unit_only",
        "unknown_unit",
        "dotless_i_unit",
        "dotted_upper_i_unit",
        "kelvin_sign_unit",
        "infinity",
        "nan",
        "overflow_to_infinity",
        "past_semgrep_core_limit_with_unit",
        "past_semgrep_core_limit_in_bytes",
        "max_int_rounds_past_the_limit",
        "huge_int",
        "empty",
        "bool",
        "float",
    ],
)
def test_parse_size_rejects_what_semgrep_rejects(value: object) -> None:
    """Reject every value the pinned semgrep executable refuses or fails on.

    Args:
        value: Option value.
    """
    assert_that(parse_size).raises(ValueError).when_called_with(value)


def _sized(tmp_path: Path, sizes: dict[str, int]) -> tuple[list[str], list[str]]:
    """Write files of the given sizes.

    Args:
        tmp_path: Directory for the files.
        sizes: Byte size by file name.

    Returns:
        Absolute and relative paths, index for index.
    """
    for name, size in sizes.items():
        (tmp_path / name).write_bytes(b"#" * size)
    return [str(tmp_path / name) for name in sizes], list(sizes)


@pytest.mark.parametrize(
    ("limit", "kept"),
    [
        (99, ["small.py"]),
        (100, ["small.py", "edge.py"]),
        ("0.1KB", ["small.py", "edge.py"]),
        ("0.05KiB", ["small.py"]),
        (0, ["small.py", "edge.py", "big.py"]),
        (-1, ["small.py", "edge.py", "big.py"]),
        ("-1MB", ["small.py", "edge.py", "big.py"]),
        (None, ["small.py", "edge.py", "big.py"]),
    ],
    ids=[
        "below_edge",
        "exactly_the_limit_is_kept",
        "unit_at_edge",
        "binary_unit",
        "zero_disables",
        "negative_disables",
        "negative_size_disables",
        "unset_filters_nothing",
    ],
)
def test_filter_skips_only_files_larger_than_the_limit(
    tmp_path: Path,
    limit: int | str | None,
    kept: list[str],
) -> None:
    """Skip a file larger than the limit; keep one of exactly the limit.

    Args:
        tmp_path: Directory for the files.
        limit: The option value.
        kept: Files expected to reach Semgrep, in order.
    """
    files, rel = _sized(tmp_path, {"small.py": 10, "edge.py": 100, "big.py": 300})

    filtered = drop_oversized_files(files, rel, limit)

    assert_that(filtered.rel_files).is_equal_to(kept)
    assert_that(filtered.files).is_equal_to([str(tmp_path / k) for k in kept])
    assert_that(filtered.oversized).is_equal_to([n for n in rel if n not in kept])


def test_note_caps_the_named_files(tmp_path: Path) -> None:
    """Name five skipped files, then count the rest.

    Args:
        tmp_path: Directory for the files.
    """
    files, rel = _sized(tmp_path, {f"f{i}.py": 50 for i in range(7)})

    found = size_note(drop_oversized_files(files, rel, 10))
    assert_that(found).is_not_none()
    note = cast(ToolNote, found)

    assert_that(note.summary).is_equal_to(
        "skipped for size (over 10 bytes): f0.py, f1.py, f2.py, f3.py, f4.py "
        "and 2 more",
    )
    assert_that(note.message).starts_with(
        "7 file(s) larger than max_target_bytes (10 bytes) not passed to semgrep",
    )


def _scan(
    plugin: SemgrepPlugin,
    root: Path,
) -> tuple[ToolResult, list[list[str]]]:
    """Scan against a scripted Semgrep that reports every handed file.

    Args:
        plugin: Plugin under test.
        root: Project root; Semgrep runs from it.

    Returns:
        The result and the file arguments of every invocation.
    """
    prefix = plugin._build_check_command(files=[], cwd=str(root))
    handed: list[list[str]] = []

    def fake(cmd: list[str], **_kwargs: object) -> SubprocessResult:
        """Record the handed files and report them scanned with no findings.

        Args:
            cmd: Command line lintro ran.
            **_kwargs: Timeout and working directory.

        Returns:
            A clean report.
        """
        files = cmd[len(prefix) :]
        handed.append(files)
        text = json.dumps({"results": [], "errors": [], "paths": {"scanned": files}})
        return SubprocessResult(0, text, "", text)

    with patch.object(plugin, "_run_subprocess_result", side_effect=fake):
        result = plugin.check([str(root)], {})
    return result, handed


def _rendered(result: ToolResult) -> tuple[str, dict[str, object]]:
    """Render a result as the summary table and the JSON output.

    Args:
        result: Result to render.

    Returns:
        The table text and the JSON object.
    """
    lines: list[str] = []
    print_summary_table(
        lambda **payload: lines.append(str(payload.get("text", ""))),
        Action.CHECK,
        [result],
    )
    return "\n".join(lines), serialize_tool_result(result, action=Action.CHECK)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Build a project with one small and one large Python file.

    Args:
        tmp_path: Directory for the project.

    Returns:
        The project root.
    """
    (tmp_path / "pyproject.toml").write_text("")
    (tmp_path / "small.py").write_text("x = 1\n")
    (tmp_path / "big.py").write_text("#" * 4000 + "\n")
    return tmp_path


def test_oversized_file_is_not_handed_and_is_noted(
    semgrep_plugin: SemgrepPlugin,
    project: Path,
) -> None:
    """Leave the large file out and name it in the table and the JSON.

    Args:
        semgrep_plugin: Plugin under test.
        project: Project with a small and a large file.
    """
    semgrep_plugin.set_options(max_target_bytes="1KB")

    result, handed = _scan(semgrep_plugin, project)
    table, wire = _rendered(result)
    summary = "skipped for size (over 1000 bytes): big.py"

    assert_that(handed).is_equal_to([["small.py"]])
    assert_that([n["summary"] for n in tool_notes(result.metadata)]).contains(
        summary,
    )
    assert_that(table).contains(summary)
    assert_that(json.dumps(wire)).contains(summary)
    assert_that(result.success).is_true()


@pytest.mark.parametrize("limit", [0, -1, "0MB"], ids=["zero", "negative", "0MB"])
def test_zero_or_negative_limit_scans_every_file(
    semgrep_plugin: SemgrepPlugin,
    project: Path,
    limit: int | str,
) -> None:
    """Hand every file to Semgrep when the limit is disabled.

    Args:
        semgrep_plugin: Plugin under test.
        project: Project with a small and a large file.
        limit: A disabling value.
    """
    semgrep_plugin.set_options(max_target_bytes=limit)

    result, handed = _scan(semgrep_plugin, project)

    assert_that(sorted(handed[0])).is_equal_to(["big.py", "small.py"])
    assert_that(json.dumps(tool_notes(result.metadata))).does_not_contain(
        "skipped for size",
    )


def test_every_file_oversized_is_a_skip(
    semgrep_plugin: SemgrepPlugin,
    project: Path,
) -> None:
    """Run no Semgrep and report SKIP, naming the files, when none fit.

    An empty target list would make Semgrep scan its whole working directory.

    Args:
        semgrep_plugin: Plugin under test.
        project: Project with a small and a large file.
    """
    semgrep_plugin.set_options(max_target_bytes=1)

    result, handed = _scan(semgrep_plugin, project)
    table, wire = _rendered(result)

    assert_that(handed).is_empty()
    assert_that(table).contains("SKIP")
    assert_that(table).does_not_contain("PASS")
    assert_that(wire).contains_entry(
        {
            "skip_reason": "every file to scan is larger than max_target_bytes "
            "(1 bytes); not scanned: big.py, small.py",
        },
    )


def test_link_to_an_oversized_file_reports_its_target_unscanned(
    semgrep_plugin: SemgrepPlugin,
    project: Path,
) -> None:
    """Classify a dropped link against the files Semgrep was really handed.

    Args:
        semgrep_plugin: Plugin under test.
        project: Project with a small and a large file.
    """
    (project / "alias.py").symlink_to("big.py")
    semgrep_plugin.set_options(max_target_bytes=1000)

    result, handed = _scan(semgrep_plugin, project)
    summaries = [note["summary"] for note in tool_notes(result.metadata)]

    assert_that(handed).is_equal_to([["small.py"]])
    assert_that(summaries).contains(
        "skipped for size (over 1000 bytes): big.py",
        "symlinks not passed to semgrep: alias.py; target not scanned: alias.py",
    )


@pytest.mark.parametrize(
    "limit",
    ["1.5", "1e6", "bogus", "1e20MB", "1K\u0131B"],
    ids=[
        "unitless_fraction",
        "unitless_exponent",
        "not_a_size",
        "too_large",
        "dotless_i_unit",
    ],
)
def test_unparseable_size_fails_the_run_instead_of_skipping(
    semgrep_plugin: SemgrepPlugin,
    project: Path,
    limit: str,
) -> None:
    """Fail on a size Semgrep rejects, as Semgrep did; never skip or pass.

    Setting the option keeps the value, so a YAML value is not dropped with
    a warning and scanned with no limit. The run then fails before Semgrep
    starts, and the executor reports the error as a failed tool.

    Args:
        semgrep_plugin: Plugin under test.
        project: Project with a small and a large file.
        limit: A value the pinned semgrep executable rejects.
    """
    semgrep_plugin.set_options(max_target_bytes=limit)
    handed: list[list[str]] = []

    with patch.object(
        semgrep_plugin,
        "_run_subprocess_result",
        side_effect=lambda cmd, **_kwargs: handed.append(cmd),
    ):
        assert_that(semgrep_plugin.check).raises(ValueError).when_called_with(
            [str(project)],
            {},
        ).contains(f"max_target_bytes {limit!r} is not a size Semgrep accepts")

    assert_that(semgrep_plugin.options["max_target_bytes"]).is_equal_to(limit)
    assert_that(handed).is_empty()


def test_skip_row_keeps_the_symlink_coverage(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
) -> None:
    """Name the dropped link in the SKIP row when no regular file fits.

    The summary table shows only a skipped tool's reason, so the link's
    coverage rides in the reason, once, after the size list.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Project root.
    """
    (tmp_path / "pyproject.toml").write_text("")
    (tmp_path / "big.py").write_text("print(111)\n")
    (tmp_path / "alias.py").symlink_to("big.py")
    semgrep_plugin.set_options(max_target_bytes=10)

    result, handed = _scan(semgrep_plugin, tmp_path)
    table, wire = _rendered(result)
    reason = (
        "every file to scan is larger than max_target_bytes (10 bytes); "
        "not scanned: big.py; symlinks not passed to semgrep: alias.py; "
        "target not scanned: alias.py"
    )

    assert_that(handed).is_empty()
    assert_that(wire).contains_entry({"skip_reason": reason})
    assert_that(table).contains("SKIP", "target not scanned: alias.py")
    assert_that(table.count("big.py")).is_equal_to(1)
    assert_that([n["summary"] for n in tool_notes(result.metadata)]).is_equal_to(
        [
            "skipped for size (over 10 bytes): big.py",
            "symlinks not passed to semgrep: alias.py; target not scanned: alias.py",
        ],
    )


@pytest.mark.parametrize(
    "target",
    ["big.py", "alias.py"],
    ids=["every_file_oversized", "only_a_symlink"],
)
def test_option_conflict_fails_before_any_skip(
    semgrep_plugin: SemgrepPlugin,
    project: Path,
    target: str,
) -> None:
    """Fail on metrics=off with auto rules even when nothing would be scanned.

    The conflict is found while the command is built; a skip must not hide it.

    Args:
        semgrep_plugin: Plugin under test.
        project: Project with a small and a large file.
        target: The file scanned: over the limit, or a symlink.
    """
    (project / "alias.py").symlink_to("big.py")
    semgrep_plugin.set_options(config="auto", metrics="off", max_target_bytes=1)
    handed: list[list[str]] = []

    with patch.object(
        semgrep_plugin,
        "_run_subprocess_result",
        side_effect=lambda cmd, **_kwargs: handed.append(cmd),
    ):
        assert_that(semgrep_plugin.check).raises(ValueError).when_called_with(
            [str(project / target)],
            {},
        ).contains("metrics=off cannot be combined with config=auto")

    assert_that(handed).is_empty()
