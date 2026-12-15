"""``max_target_bytes`` leaves files over the limit out of the scan (#3650).

Semgrep applies ``--max-target-bytes`` only to files it discovers in a
directory; lintro names every file, so it applies the limit itself, with
Semgrep's size grammar, and names the skipped files in a note.
"""

from __future__ import annotations

import json
from pathlib import Path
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
from lintro.utils.tool_metadata import tool_notes


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (2000, 2000),
        ("2000", 2000),
        ("1.5MB", 1_500_000),
        ("1.5mb", 1_500_000),
        ("512KiB", 524_288),
        ("2 GiB", 2 * 2**30),
        ("1TB", 10**12),
        ("100B", 100),
        ("1e6", 1_000_000),
        ("1_000", 1000),
        ("+100", 100),
        ("0", 0),
        (0, 0),
        ("-1", -1),
        (-5, -5),
        ("1.9", 1),
    ],
    ids=[
        "int",
        "digits",
        "decimal_unit",
        "lowercase_unit",
        "binary_unit",
        "space_before_unit",
        "terabytes",
        "bytes_unit",
        "exponent_is_a_number",
        "underscore",
        "plus_sign",
        "zero_string",
        "zero_int",
        "negative_string",
        "negative_int",
        "fraction_truncated",
    ],
)
def test_parse_size_matches_semgrep_grammar(value: int | str, expected: int) -> None:
    """Read every form the pinned Semgrep's ``parse_size`` accepts, as it does.

    Args:
        value: Option value.
        expected: Bytes Semgrep reads it as.
    """
    assert_that(parse_size(value)).is_equal_to(expected)


@pytest.mark.parametrize(
    "value",
    ["1.5XB", "MB", "5 MB B", "", "infMB", "nan", True],
    ids=["unknown_unit", "unit_only", "three_tokens", "empty", "inf", "nan", "bool"],
)
def test_parse_size_rejects_what_semgrep_rejects(value: int | str) -> None:
    """Reject a value Semgrep refuses or cannot turn into bytes.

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

    note = size_note(drop_oversized_files(files, rel, 10))

    assert_that(note).is_not_none()
    assert note is not None  # narrows for mypy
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
