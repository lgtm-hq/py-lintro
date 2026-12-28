"""Tests for the coverage summary parsed from pytest-cov terminal reports.

Coverage.py adds ``Branch`` and ``BrPart`` columns when branch coverage is on
and a trailing ``Missing`` column when ``show_missing`` is set. These tests lock
in that every layout yields a summary, that the percentage is the one coverage.py
printed, and that the summary reaches the console (#3929).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from assertpy import assert_that

from lintro.tools.pytest.coverage_processor import parse_coverage_summary
from lintro.tools.pytest.pytest_output_processor import build_output_with_failures
from lintro.utils.result_formatters import print_tool_result

STATEMENT_HEADER = "Name            Stmts   Miss  Cover"
BRANCH_HEADER = "Name            Stmts   Miss Branch BrPart  Cover"

# All six statements ran, but two of four branch destinations were missed.
BRANCH_REPORT = """\
Name            Stmts   Miss Branch BrPart  Cover   Missing
-----------------------------------------------------------
pkg/alpha.py        3      0      2      1    80%   2->exit
pkg/beta.py         3      0      2      1    80%   2->exit
-----------------------------------------------------------
TOTAL               6      0      4      2    80%
"""


@pytest.mark.parametrize(
    ("header", "rows", "expected"),
    [
        pytest.param(
            STATEMENT_HEADER,
            "a.py  10  2  80%\nb.py  10  0  100%\nTOTAL  20  2  90%",
            (20, 2, 18, 90.0, 2),
            id="statement-integer",
        ),
        pytest.param(
            f"{STATEMENT_HEADER}   Missing",
            "a.py  30  7  76.67%   1-7\nTOTAL  30  7  76.67%",
            (30, 7, 23, 76.67, 1),
            id="statement-decimal-missing",
        ),
        pytest.param(
            BRANCH_HEADER,
            "a.py  69258  4119  22224  1972  93%\nTOTAL 69258 4119 22224 1972 93%",
            (69258, 4119, 65139, 93.0, 1),
            id="branch-integer",
        ),
        pytest.param(
            f"{BRANCH_HEADER}   Missing",
            "a.py  4  0  2  1  83.33%   2->exit\nTOTAL  4  0  2  1  83.33%",
            (4, 0, 4, 83.33, 1),
            id="branch-decimal-missing",
        ),
    ],
)
def test_parse_coverage_summary_supports_every_layout(
    header: str,
    rows: str,
    expected: tuple[int, int, int, float, int],
) -> None:
    """Each coverage.py column layout yields the same summary keys.

    Args:
        header: Column header line.
        rows: File rows followed by the TOTAL row.
        expected: Statements, missing, covered, percentage and file count.
    """
    total, missing, covered, pct, files = expected

    assert_that(parse_coverage_summary(f"{header}\n{rows}")).is_equal_to(
        {
            "total_stmts": total,
            "missing_stmts": missing,
            "covered_stmts": covered,
            "coverage_pct": pct,
            "files_count": files,
        },
    )


@pytest.mark.parametrize(
    "raw_output",
    [
        pytest.param("", id="empty"),
        pytest.param("TOTAL  20  2  90%", id="no-header"),
        pytest.param(f"{BRANCH_HEADER}\na.py  20  2  4  1  90%", id="no-total"),
        pytest.param(f"{STATEMENT_HEADER}\nTOTAL  20  2  90", id="no-percent-sign"),
        pytest.param(f"{STATEMENT_HEADER}\nTOTAL  20  2  90%  7", id="trailing-data"),
        pytest.param(
            f"{STATEMENT_HEADER}\nTOTAL  20  21  90%",
            id="missing-over-total",
        ),
        pytest.param(
            f"{STATEMENT_HEADER}\nTOTAL  20  2  190%",
            id="percentage-over-100",
        ),
        pytest.param(f"{BRANCH_HEADER}\nTOTAL  20  2  90%", id="branch-no-branches"),
        pytest.param(
            f"{BRANCH_HEADER}\nTOTAL  20  2  4  x  90%",
            id="branch-non-numeric",
        ),
    ],
)
def test_parse_coverage_summary_rejects_incomplete_reports(raw_output: str) -> None:
    """A missing header or malformed total must not produce a coverage summary.

    Args:
        raw_output: Incomplete or invalid terminal output.
    """
    assert_that(parse_coverage_summary(raw_output)).is_none()


def test_branch_coverage_summary_reaches_the_console() -> None:
    """The displayed percentage is coverage.py's, not the statement ratio."""
    output = build_output_with_failures(
        summary_data={"passed": 3, "failed": 0},
        all_issues=[],
        raw_output=BRANCH_REPORT,
    )
    texts: list[str] = []

    def record(text: str = "", **_: Any) -> None:
        texts.append(text)

    print_tool_result(
        console_output_func=record,
        success_func=record,
        tool_name="pytest",
        output=output,
        issues_count=0,
    )

    assert_that(json.loads(output)["coverage"]["coverage_pct"]).is_equal_to(80.0)
    assert_that(texts).contains(
        "📊 Coverage Summary",
        "🟢 Coverage: 80.0%",
        "   Lines: 6 / 6 covered",
        "   Missing: 0 lines",
        "   Files: 2",
    )


def test_output_without_coverage_shows_no_coverage_summary() -> None:
    """A run without coverage keeps its summary free of coverage data."""
    output = build_output_with_failures(
        summary_data={"passed": 3, "failed": 0},
        all_issues=[],
        raw_output="===== 3 passed in 0.12s =====",
    )

    assert_that(json.loads(output)).is_equal_to({"passed": 3, "failed": 0})
