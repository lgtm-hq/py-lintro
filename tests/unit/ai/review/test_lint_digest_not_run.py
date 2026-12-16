"""The review digest names tools that checked no file and never counts them (#3579).

A tool whose file discovery matched nothing, or that declined, is NOT RUN. The
lint digest gives it a line saying why, and it is not counted among the tools
that ran, both for a saved ``--lint-report`` and for a live ``--with-lint``
run.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.ai.review import preparation_resolvers
from lintro.ai.review.lint_report_entry import report_tool_result
from lintro.ai.review.models.changed_file import ChangedFile
from lintro.ai.review.models.review_context import ReviewContext
from lintro.ai.review.preparation_resolvers import (
    build_lint_digest,
    build_lint_digest_from_report,
)
from lintro.config.lintro_config import LintroConfig
from lintro.enums.action import Action
from lintro.models.core.tool_outcome import (
    Checked,
    NoFiles,
    ToolOutcome,
    matched_no_files,
)
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.base_issue import BaseIssue
from lintro.utils.json_output import create_json_output

_DECLINE = "No import-linter configuration found; skipping."


def _context() -> ReviewContext:
    """Build a review context over one changed file.

    Returns:
        A context whose only changed file is ``src/main.py``.
    """
    return ReviewContext(
        base_ref="main",
        head_ref="abc123",
        changed_files=[
            ChangedFile(
                path="src/main.py",
                status="modified",
                additions=1,
                deletions=0,
            ),
        ],
        unified_diff="",
    )


def _results() -> list[ToolResult]:
    """Return one tool that checked a file and two that checked none.

    Returns:
        A clean ruff, a yamllint that matched no files, and an
        import-linter that declined.
    """
    return [
        ToolResult(name="ruff", success=True, inspected_files=True),
        ToolResult.from_outcome(
            ToolOutcome(execution=NoFiles()),
            name="yamllint",
            output="No files to check.",
        ),
        ToolResult.from_outcome(
            ToolOutcome(execution=Checked(success=True, inspected_files=False)),
            name="import_linter",
            output=_DECLINE,
        ),
    ]


def _assert_digest(digest: str | None, ran: int) -> None:
    """Check the digest names both NOT RUN tools and only ruff ran.

    Args:
        digest: The prompt digest.
        ran: The ``ran`` count the builder returned.
    """
    assert_that(ran).is_equal_to(1)
    assert_that(digest).is_not_none().contains(
        "Tool: yamllint | did not run: no files matched",
        f"Tool: import_linter | did not run: {_DECLINE}",
    )
    assert_that(digest).is_not_none().does_not_contain("Tool: ruff")


def test_saved_report_digest_names_not_run_tools(tmp_path: Path) -> None:
    """A saved report's NOT RUN entries are named and not counted as ran.

    Args:
        tmp_path: Directory for the report.
    """
    report = tmp_path / "results.json"
    document = create_json_output(
        action=Action.CHECK,
        results=_results(),
        total_issues=0,
        total_fixed=0,
        total_remaining=0,
        exit_code=0,
    )
    report.write_text(json.dumps(document), encoding="utf-8")

    digest, counts, note = build_lint_digest_from_report(
        context=_context(),
        report_path=report,
    )

    _assert_digest(digest, counts.ran)
    assert_that(counts.incomplete).is_zero()
    assert_that(note).is_empty()


def test_live_digest_names_not_run_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    """A live ``--with-lint`` run names NOT RUN tools and does not count them.

    Args:
        monkeypatch: Replaces the lint run with fixed results.
    """
    monkeypatch.setattr(
        preparation_resolvers,
        "run_lint_on_changed_files",
        lambda **_: _results(),
    )

    digest, counts = build_lint_digest(
        context=_context(),
        lintro_config=LintroConfig(),
    )

    _assert_digest(digest, counts.ran)
    assert_that(counts.incomplete).is_zero()


def test_incomplete_no_files_result_is_counted_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A file-less result with a parse failure is incomplete, not NOT RUN.

    Args:
        monkeypatch: Replaces the lint run with a fixed result.
    """
    contradictory = ToolResult(
        name="demo",
        success=True,
        no_files=True,
        parse_failures_count=1,
    )
    monkeypatch.setattr(
        preparation_resolvers,
        "run_lint_on_changed_files",
        lambda **_: [contradictory],
    )

    digest, counts = build_lint_digest(
        context=_context(),
        lintro_config=LintroConfig(),
    )

    assert_that((counts.ran, counts.incomplete)).is_equal_to((0, 1))
    assert_that(digest).is_not_none().contains("Tool: demo | did not run / incomplete:")
    assert_that(digest).is_not_none().does_not_contain("no files matched")


@pytest.mark.parametrize(
    ("accounting", "listed"),
    [
        ({"remaining": 0, "fixed": 1, "net_resolved": 1}, 1),
        ({"remaining": 0, "fixed": 1, "net_resolved": 1}, 2),
        ({"remaining": 0, "fixed": 0, "net_resolved": 0}, 1),
    ],
    ids=["fixed-one-listed", "fixed-two-listed", "listed-only"],
)
def test_saved_not_run_fix_row_with_findings_is_a_contradiction(
    accounting: dict[str, int],
    listed: int,
) -> None:
    """A ``not_run`` fix row listing findings or fix counts is not file-less.

    ``found`` reads only a fix row's ``remaining``, so before this check a row
    with ``remaining: 0`` but listed history or ``fixed: 1`` rebuilt as a
    tool that matched no files.

    Args:
        accounting: The row's fix counts.
        listed: How many issues the row lists.
    """
    issues = [
        BaseIssue(file="src/main.py", line=line, message="fixed")
        for line in range(1, listed + 1)
    ]
    entry = {
        "tool": "ruff",
        "success": True,
        "status": "not_run",
        "issues_count": listed,
        **accounting,
    }

    rebuilt = report_tool_result(
        entry,
        name="ruff",
        issues=issues,
        fix_document=True,
    )

    assert_that(matched_no_files(rebuilt)).is_false()
    assert_that(rebuilt.execution_failed).is_true()
    assert_that(rebuilt.output).contains(
        "has status 'not_run' but lists findings or fix counts",
    )


def test_saved_not_run_contradiction_keeps_incomplete_evidence() -> None:
    """The rejected ``not_run`` row keeps its parse-failure evidence."""
    entry = {
        "tool": "ruff",
        "success": True,
        "status": "not_run",
        "issues_count": 1,
        "parse_failures_count": 2,
        "remaining": 0,
        "fixed": 1,
        "net_resolved": 1,
    }

    rebuilt = report_tool_result(
        entry,
        name="ruff",
        issues=[BaseIssue(file="src/main.py", line=1, message="fixed")],
        fix_document=True,
    )

    assert_that(matched_no_files(rebuilt)).is_false()
    assert_that(rebuilt.parse_failures_count).is_equal_to(2)
    assert_that(rebuilt.success).is_false()


def test_saved_clean_not_run_fix_row_still_reads_as_no_files() -> None:
    """A ``not_run`` fix row with zero counts and no issues stays file-less."""
    entry = {
        "tool": "ruff",
        "success": True,
        "status": "not_run",
        "issues_count": 0,
        "remaining": 0,
        "fixed": 0,
        "net_resolved": 0,
    }

    rebuilt = report_tool_result(entry, name="ruff", issues=[], fix_document=True)

    assert_that(matched_no_files(rebuilt)).is_true()
    assert_that(rebuilt.execution_failed).is_false()
