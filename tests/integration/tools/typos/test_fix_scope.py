"""The real typos binary must not rewrite a regex under ``lintro fmt`` (#3581).

typos reports ``vulnerabilit`` inside ``vulnerabilit(?:y|ies)`` and its
``--write-changes`` turns the pattern into ``vulnerability(?:y|ies)``, which no
longer matches "vulnerability". Source files are report-only by default.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli_utils.commands.format import format_command
from tests.integration._tools import require_tool

if TYPE_CHECKING:
    from lintro.plugins.base import BaseToolPlugin

pytestmark = require_tool("typos")

_REGEX_SOURCE = (
    'import re\n\n_PATTERN = re.compile(r"(\\d+) vulnerabilit(?:y|ies) found")\n'
)


def test_fix_reports_but_does_not_rewrite_a_regex(
    get_plugin: Callable[[str], BaseToolPlugin],
    tmp_path: Path,
) -> None:
    """The reproduction file stays byte-identical and its finding remains.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        tmp_path: Pytest temporary directory fixture.
    """
    source = tmp_path / "repro.py"
    source.write_text(_REGEX_SOURCE, encoding="utf-8")
    plugin = get_plugin("typos")

    result = plugin.fix([str(source)], {})

    assert_that(source.read_bytes()).is_equal_to(_REGEX_SOURCE.encode())
    assert_that(result.success).is_false()
    assert_that(result.fixed_issues_count).is_equal_to(0)
    assert_that(result.remaining_issues_count).is_equal_to(1)
    assert_that([getattr(i, "typo", None) for i in result.issues or []]).is_equal_to(
        ["vulnerabilit"],
    )


def test_fmt_writes_prose_keeps_the_regex_and_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``lintro fmt`` corrects Markdown, keeps the regex and exits non-zero.

    Args:
        tmp_path: Pytest temporary directory fixture.
        monkeypatch: Pytest monkeypatch fixture used to isolate the cwd.
    """
    monkeypatch.chdir(tmp_path)
    Path("repro.py").write_text(_REGEX_SOURCE, encoding="utf-8")
    Path("notes.md").write_text("teh notes\n", encoding="utf-8")

    result = CliRunner().invoke(
        format_command,
        ["--tools", "typos", "repro.py", "notes.md"],
    )

    assert_that(Path("repro.py").read_bytes()).is_equal_to(_REGEX_SOURCE.encode())
    assert_that(Path("notes.md").read_text(encoding="utf-8")).is_equal_to(
        "the notes\n",
    )
    assert_that(result.exit_code).is_equal_to(1)
    assert_that(result.output).contains(
        "1 typo(s) in source code reported, not written",
    )


def test_fmt_fix_code_option_rewrites_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With ``fix_code=True`` typos writes source files, regexes included.

    Args:
        tmp_path: Pytest temporary directory fixture.
        monkeypatch: Pytest monkeypatch fixture used to isolate the cwd.
    """
    monkeypatch.chdir(tmp_path)
    Path("comment.py").write_text("# teh answer\nANSWER = 42\n", encoding="utf-8")

    result = CliRunner().invoke(
        format_command,
        ["--tools", "typos", "--tool-options", "typos:fix_code=True", "comment.py"],
    )

    assert_that(Path("comment.py").read_text(encoding="utf-8")).is_equal_to(
        "# the answer\nANSWER = 42\n",
    )
    assert_that(result.exit_code).is_equal_to(0)


@pytest.mark.parametrize(
    "discovered",
    [False, True],
    ids=["explicit", "discovered"],
)
def test_fmt_never_writes_through_a_prose_named_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    discovered: bool,
) -> None:
    """``alias.md -> repro.py`` must not let typos rewrite the regex.

    Args:
        tmp_path: Pytest temporary directory fixture.
        monkeypatch: Pytest monkeypatch fixture used to isolate the cwd.
        discovered: Pass the directory instead of naming the alias.
    """
    monkeypatch.chdir(tmp_path)
    Path("pkg").mkdir()
    Path("pkg/repro.py").write_text(_REGEX_SOURCE, encoding="utf-8")
    Path("pkg/alias.md").symlink_to("repro.py")
    target = "pkg" if discovered else "pkg/alias.md"

    result = CliRunner().invoke(format_command, ["--tools", "typos", target])

    assert_that(Path("pkg/repro.py").read_bytes()).is_equal_to(
        _REGEX_SOURCE.encode(),
    )
    assert_that(Path("pkg/alias.md").is_symlink()).is_true()
    assert_that(result.exit_code).is_equal_to(1)
    assert_that(result.output).contains("reported, not written")


def test_fix_never_writes_through_a_prose_named_hard_link(
    get_plugin: Callable[[str], BaseToolPlugin],
    tmp_path: Path,
) -> None:
    """A second hard link named ``alias.md`` is reported, not written.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        tmp_path: Pytest temporary directory fixture.
    """
    source = tmp_path / "repro.py"
    source.write_text(_REGEX_SOURCE, encoding="utf-8")
    alias = tmp_path / "alias.md"
    os.link(source, alias)
    plugin = get_plugin("typos")

    result = plugin.fix([str(alias)], {})

    assert_that(source.read_bytes()).is_equal_to(_REGEX_SOURCE.encode())
    assert_that(result.fixed_issues_count).is_equal_to(0)
    assert_that(result.remaining_issues_count).is_equal_to(1)
    assert_that([getattr(i, "typo", None) for i in result.issues or []]).is_equal_to(
        ["vulnerabilit"],
    )


@pytest.mark.parametrize(
    "name",
    ["cmakelists.TXT", "Requirements-dev.txt", "CONSTRAINTS.txt"],
)
def test_fix_never_writes_a_mixed_case_excluded_name(
    get_plugin: Callable[[str], BaseToolPlugin],
    tmp_path: Path,
    name: str,
) -> None:
    """Case variants of the code-like ``.txt`` names stay report-only.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        tmp_path: Pytest temporary directory fixture.
        name: Mixed-case file name.
    """
    sample = tmp_path / name
    sample.write_text("teh-package==1.0\n", encoding="utf-8")
    plugin = get_plugin("typos")

    result = plugin.fix([str(sample)], {})

    assert_that(sample.read_text(encoding="utf-8")).is_equal_to(
        "teh-package==1.0\n",
    )
    assert_that(result.remaining_issues_count).is_equal_to(1)
