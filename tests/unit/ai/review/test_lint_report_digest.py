"""``--lint-report`` digest resolution for the review prompt (#2571)."""

from __future__ import annotations

import json
from pathlib import Path

from assertpy import assert_that

from lintro.ai.review.models.changed_file import ChangedFile
from lintro.ai.review.models.review_context import ReviewContext
from lintro.ai.review.preparation_resolvers import (
    LINT_FACTS_UNAVAILABLE,
    build_lint_digest_from_report,
)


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


def test_report_digest_is_restricted_to_the_changed_files(tmp_path: Path) -> None:
    """Only findings on the review's changed files reach the prompt."""
    report = tmp_path / "results.json"
    report.write_text(
        json.dumps(
            {
                "results": [
                    {
                        "tool": "ruff",
                        "success": False,
                        "issues": [
                            {
                                "file": "src/main.py",
                                "line": 1,
                                "code": "F401",
                                "message": "in",
                            },
                            {
                                "file": "src/other.py",
                                "line": 2,
                                "code": "E501",
                                "message": "out",
                            },
                        ],
                    },
                    {"tool": "black", "success": True, "issues": []},
                ],
            },
        ),
        encoding="utf-8",
    )

    digest, counts, note = build_lint_digest_from_report(
        context=_context(),
        report_path=report,
    )

    assert_that(digest).is_not_none()
    assert_that(digest).is_not_none().contains("<lint_results>")
    assert_that(digest).is_not_none().contains("src/main.py")
    assert_that(digest).is_not_none().does_not_contain("src/other.py")
    assert_that((counts.ran, counts.incomplete, counts.issues)).is_equal_to((2, 0, 1))
    assert_that(note).is_empty()


def test_report_names_tools_that_did_not_complete(tmp_path: Path) -> None:
    """A refused or timed-out tool in the report is named, never read as clean.

    A tool that failed only on files outside the review stays clean, and a
    refused tool's real finding on a changed file is kept (#3497).
    """
    report = tmp_path / "results.json"
    report.write_text(
        json.dumps(
            {
                "results": [
                    {
                        "tool": "tsc",
                        "success": False,
                        "execution_failed": True,
                        "output": "lintro refused to run tsc: \x1b]0;t\x07bad arg\nmore",
                        "issues": [],
                    },
                    {
                        "tool": "eslint",
                        "success": False,
                        "timed_out": True,
                        "output": "eslint timed out after 30s",
                    },
                    {
                        "tool": "oxlint",
                        "success": False,
                        "execution_failed": True,
                        "output": "lintro cannot trust oxlint's results: cache changed",
                        "issues": [
                            {
                                "file": "src/main.py",
                                "line": 3,
                                "code": "no-x",
                                "message": "kept",
                            },
                        ],
                    },
                    {
                        "tool": "ruff",
                        "success": False,
                        "issues": [
                            {
                                "file": "src/other.py",
                                "line": 2,
                                "code": "E501",
                                "message": "out",
                            },
                        ],
                    },
                ],
            },
        ),
        encoding="utf-8",
    )

    digest, counts, _note = build_lint_digest_from_report(
        context=_context(),
        report_path=report,
    )

    assert_that(digest).is_not_none().contains(
        "Tool: tsc | did not run / incomplete: lintro refused to run tsc: bad arg",
    )
    assert_that(digest).is_not_none().contains(
        "Tool: eslint | did not run / incomplete: timed out",
    )
    assert_that(digest).is_not_none().contains(
        "Tool: oxlint | did not run / incomplete: lintro cannot trust oxlint's",
    )
    assert_that(digest).is_not_none().contains("Code: no-x | Message: kept")
    assert_that(digest).is_not_none().does_not_contain("Tool: ruff")
    assert_that((counts.ran, counts.incomplete, counts.issues)).is_equal_to((1, 3, 1))


def test_unusable_report_yields_a_header_note_not_an_error(tmp_path: Path) -> None:
    """A missing or malformed report degrades to a note; the review still runs."""
    digest, counts, note = build_lint_digest_from_report(
        context=_context(),
        report_path=tmp_path / "absent.json",
    )

    assert_that(digest).is_none()
    assert_that((counts.ran, counts.incomplete, counts.issues)).is_equal_to(
        (0, 0, 0),
    )
    assert_that(note).starts_with(LINT_FACTS_UNAVAILABLE)
    assert_that(note).contains("absent.json")


def test_missing_report_reason_becomes_the_header_note() -> None:
    """``--lint-report-missing`` renders the single header note; blank means none."""
    from lintro.ai.review.preparation_resolvers import (
        LINT_FACTS_UNAVAILABLE,
        lint_facts_missing_note,
    )

    note = lint_facts_missing_note("no linting-json-report for head abc after 600s")

    assert_that(note).is_equal_to(
        f"{LINT_FACTS_UNAVAILABLE}: no linting-json-report for head abc after 600s",
    )
    assert_that(lint_facts_missing_note("   ")).is_empty()
