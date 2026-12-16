"""Batched and per-file pydoclint runs must report identical findings (#3689).

Both runners are driven against the real pydoclint binary on the same fixture
tree: files with known violations, a clean file, a file that fails to parse,
and paths with spaces and non-ASCII characters. The batched path is run once
with the default batch size and once forced into several small batches.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import cast

import pytest
from assertpy import assert_that

from lintro.models.core.tool_result import ToolResult
from lintro.parsers.pydoclint.pydoclint_issue import PydoclintIssue
from lintro.parsers.pydoclint.pydoclint_parser import parse_pydoclint_output
from lintro.plugins.base import PreparedExecution
from lintro.tools.core.check_runner import run_batched_check, run_per_file_check
from lintro.tools.pydoclint.definition import (
    PYDOCLINT_CHECK_POLICY,
    PydoclintPlugin,
    pydoclint_crashed,
)
from tests.integration._tools import require_tool

pytestmark = require_tool("pydoclint")

SAMPLE_FILE = Path("test_samples/tools/python/pydoclint/pydoclint_violations.py")

#: pydoclint config the fixture tree is checked under; pydoclint reads it from
#: the working directory, whichever runner launches it.
PYPROJECT = (
    "[tool.pydoclint]\n"
    'style = "google"\n'
    "arg-type-hints-in-docstring = false\n"
    "check-return-types = false\n"
    "skip-checking-short-docstrings = false\n"
)

MISSING_RETURN = '''def add(a: int, b: int) -> int:
    """Add two numbers.

    Args:
        a: First.
        b: Second.
    """
    return a + b
'''

CLEAN = '''def double(value: int) -> int:
    """Double a number.

    Args:
        value: Number to double.

    Returns:
        Twice the value.
    """
    return value * 2
'''

BROKEN = "def oops(:\n    pass\n"

Finding = tuple[str, int, str, str]


@pytest.fixture
def fixture_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Build the fixture tree and run from inside it.

    Args:
        tmp_path: Temporary directory for the tree.
        monkeypatch: Used to switch the working directory.

    Returns:
        Root of the fixture tree.
    """
    shutil.copy(SAMPLE_FILE, tmp_path / "violations.py")
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    (tmp_path / "clean.py").write_text(CLEAN)
    (tmp_path / "broken.py").write_text(BROKEN)
    spaced = tmp_path / "dir with space"
    spaced.mkdir()
    (spaced / "spaced module.py").write_text(MISSING_RETURN)
    (spaced / "also clean.py").write_text(CLEAN)
    unicode_dir = tmp_path / "ünïcödé"
    unicode_dir.mkdir()
    (unicode_dir / "模块.py").write_text(MISSING_RETURN)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _prepare(plugin: PydoclintPlugin, root: Path) -> PreparedExecution:
    """Prepare a pydoclint run over the fixture tree.

    Args:
        plugin: Plugin to prepare.
        root: Root of the fixture tree.

    Returns:
        The prepared execution context.
    """
    ctx = plugin.prepare(paths=[str(root)], options={})
    assert_that(ctx).is_instance_of(PreparedExecution)
    return cast(PreparedExecution, ctx)


def _findings(result: ToolResult) -> list[Finding]:
    """Project a result's issues onto the fields that must match.

    Args:
        result: Result of one runner.

    Returns:
        ``(file, line, code, message)`` for every issue, in reported order.
    """
    return [
        (issue.file, issue.line, issue.code, issue.message)
        for issue in result.issues or []
        if isinstance(issue, PydoclintIssue)
    ]


def _verdict(result: ToolResult) -> tuple[bool, int, bool, bool]:
    """Project a result onto its verdict fields.

    Args:
        result: Result of one runner.

    Returns:
        ``(success, issues_count, execution_failed, timed_out)``.
    """
    return (
        result.success,
        result.issues_count,
        result.execution_failed,
        result.timed_out,
    )


def _per_file(plugin: PydoclintPlugin, ctx: PreparedExecution) -> ToolResult:
    """Run the fixture tree through the per-file runner.

    Args:
        plugin: Plugin supplying the command.
        ctx: Prepared execution context.

    Returns:
        The per-file result.
    """
    prefix = plugin._build_command()
    return run_per_file_check(
        ctx,
        plugin=plugin,
        command=lambda file_path: [*prefix, file_path],
        parse=lambda output: parse_pydoclint_output(output=output),
        policy=PYDOCLINT_CHECK_POLICY,
    )


def test_plugin_check_matches_per_file_findings(fixture_tree: Path) -> None:
    """The production check path reports what one run per file reports.

    Args:
        fixture_tree: Root of the fixture tree.
    """
    plugin = PydoclintPlugin()
    per_file = _per_file(plugin, _prepare(plugin, fixture_tree))

    batched = PydoclintPlugin().check([str(fixture_tree)], {})

    assert_that(_findings(batched)).is_equal_to(_findings(per_file))
    assert_that(_verdict(batched)).is_equal_to(_verdict(per_file))


def test_many_small_batches_match_per_file_findings(fixture_tree: Path) -> None:
    """Splitting the tree across several invocations changes nothing.

    Args:
        fixture_tree: Root of the fixture tree.
    """
    plugin = PydoclintPlugin()
    ctx = _prepare(plugin, fixture_tree)
    per_file = _per_file(plugin, ctx)

    batched = run_batched_check(
        ctx,
        plugin=plugin,
        command_prefix=plugin._build_command(),
        parse=lambda output: parse_pydoclint_output(output=output),
        policy=PYDOCLINT_CHECK_POLICY,
        max_files=2,
        crashed=pydoclint_crashed,
    )

    assert_that(_findings(batched)).is_equal_to(_findings(per_file))
    assert_that(_verdict(batched)).is_equal_to(_verdict(per_file))


def test_fixture_tree_covers_every_case(fixture_tree: Path) -> None:
    """The parity tree really holds findings, clean files and a parse failure.

    Without this, a parity test over a tree pydoclint could not read would
    pass on two empty results.

    Args:
        fixture_tree: Root of the fixture tree.
    """
    plugin = PydoclintPlugin()
    result = plugin.check([str(fixture_tree)], {})
    files_with_findings = {Path(issue.file).name for issue in result.issues or []}
    codes = {
        issue.code for issue in result.issues or [] if isinstance(issue, PydoclintIssue)
    }

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_false()
    assert_that(files_with_findings).contains(
        "violations.py",
        "broken.py",
        "spaced module.py",
        "模块.py",
    )
    (
        assert_that(files_with_findings)
        .does_not_contain("clean.py")
        .does_not_contain("also clean.py")
    )
    assert_that(codes).contains("DOC002", "DOC201")
