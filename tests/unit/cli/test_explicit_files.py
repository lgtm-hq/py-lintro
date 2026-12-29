"""Named file targets are checked only by tools that support them."""

import json
from pathlib import Path

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli_utils.commands.check import check_command
from lintro.plugins.file_discovery import discover_files
from lintro.tools import tool_manager
from lintro.utils.path_filtering import walk_files_with_excludes


@pytest.mark.parametrize("tools", ["mypy", "mypy,black"])
def test_explicit_unsupported_file(
    cli_runner: CliRunner,
    tools: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A named tool explains its skip, including when tools run together."""
    monkeypatch.chdir(tmp_path)
    Path("notes.md").write_text("# Notes\n", encoding="utf-8")
    result = cli_runner.invoke(check_command, ["--yes", "--tools", tools, "notes.md"])

    assert_that(result.exit_code).described_as(result.output).is_zero()
    for name in tools.split(","):
        assert_that(result.output).contains(
            f"{name} skipped unsupported file 'notes.md'",
        )


def test_matching_files_are_identical_for_explicit_and_walked_paths(
    tmp_path: Path,
) -> None:
    """Basenames, extensions, exclusions and overrides apply to both inputs."""
    paths = [
        tmp_path / name
        for name in ("notes.md", "main.py", "types.pyi", "omit.py", "Dockerfile")
    ]
    for path in paths:
        path.touch()
    for roots in ([str(tmp_path)], [str(path) for path in paths]):
        files = walk_files_with_excludes(
            paths=roots,
            file_patterns=["*.py", "*.pyi", "Dockerfile"],
            exclude_patterns=["*.py", "!main.py"],
        )
        assert_that(files).contains_only(*(str(paths[i]) for i in (1, 2, 4)))


def test_excluded_file_is_not_unsupported(
    cli_runner: CliRunner,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An exclusion does not get a file type notice."""
    monkeypatch.chdir(tmp_path)
    Path("notes.md").touch()
    result = cli_runner.invoke(
        check_command,
        ["--yes", "--tools", "mypy", "--exclude", "notes.md", "notes.md"],
    )
    assert_that(result.exit_code).described_as(result.output).is_zero()
    assert_that(result.output).does_not_contain("skipped unsupported file")


def test_machine_output_keeps_notice_on_stderr(
    cli_runner: CliRunner,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A skip notice must leave JSON output parseable."""
    monkeypatch.chdir(tmp_path)
    Path("notes.md").touch()
    result = cli_runner.invoke(
        check_command,
        ["--yes", "--tools", "mypy", "--output-format", "json", "notes.md"],
    )
    assert_that(result.exit_code).described_as(result.output).is_zero()
    assert_that(json.loads(result.stdout)).is_instance_of(dict)
    assert_that(result.stderr).contains("mypy skipped unsupported file 'notes.md'")


def test_only_explicit_mismatches_are_reported(tmp_path: Path) -> None:
    """A mixed scan keeps its matching paths and ignores directory mismatches."""
    source = tmp_path / "source.py"
    notes = tmp_path / "notes.md"
    other = tmp_path / "other"
    other.mkdir()
    for path in (source, notes, other / "hidden.md"):
        path.touch()
    rejected: set[str] = set()
    files = discover_files(
        paths=[str(source), str(notes), str(other)],
        definition=tool_manager.get_tool("mypy").definition,
        exclude_patterns=[],
        unsupported_files=rejected,
    )
    assert_that(files).is_equal_to([str(source)])
    assert_that(rejected).is_equal_to({str(notes)})
