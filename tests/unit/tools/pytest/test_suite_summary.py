"""Lintro reports test results as the runner names them (#3997)."""

from __future__ import annotations

import json
import os
import re
import subprocess  # nosec B404 - runs this interpreter on a sample project
import sys
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.models.core.suite_summary import SuiteSummary
from lintro.parsers.base_parser import strip_ansi_codes
from lintro.parsers.pytest import (
    extract_pytest_summary,
    parse_pytest_text_output,
)
from lintro.parsers.pytest.format_parsers import parse_pytest_junit_xml
from lintro.tools.pytest.formatters import process_test_summary

_REPO_ROOT = Path(__file__).parents[4]
#: One test for each outcome, and one that passes, prints counts and then breaks.
_SUITE = """import os
import sys

import pytest


@pytest.fixture
def broken():
    raise RuntimeError("setup broke")


@pytest.fixture
def breaks_later():
    yield
    raise RuntimeError("teardown broke")


def test_passes():
    pass


def test_fails():
    raise AssertionError("no")


def test_errors(broken):
    pass


def test_passes_then_errors(breaks_later):
    print("9 passed, 8 failed, 7 errors in 6.0s")
    with open(os.dup(sys.__stderr__.fileno()), "w") as stderr:
        stderr.write("91 failed, 92 errors in 3.40s\\n")


@pytest.mark.skip(reason="later")
def test_skipped():
    pass


@pytest.mark.xfail(reason="known")
def test_expected_failure():
    raise AssertionError("known")


@pytest.mark.xfail(reason="known")
def test_unexpected_pass():
    pass


def test_left_out():
    pass
"""
_COLUMNS = {
    "Passed": "passed",
    "Failed": "failed",
    "Error": "error",
    "Skipped": "skipped",
    "XFailed": "xfailed",
    "XPassed": "xpassed",
}


def _run(project: Path, *arguments: str) -> str:
    """Run a module of this environment on the sample suite.

    Args:
        project: Directory with the suite.
        *arguments: Module and its arguments.

    Returns:
        Standard output without colours.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COV", "PYTEST"))}
    env["PYTHONPATH"] = str(_REPO_ROOT)
    env["PYTEST_ADDOPTS"] = (
        "-s -p no:randomly --deselect tests/test_s.py::test_left_out"
    )
    run = subprocess.run(  # nosec B603 - fixed argv list; no shell
        [sys.executable, "-m", *arguments],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    return strip_ansi_codes(run.stdout)


def test_counts_are_those_of_a_plain_pytest_run(tmp_path: Path) -> None:
    """The table and the JSON output agree with pytest on every outcome.

    Args:
        tmp_path: Directory for the sample project.
    """
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_s.py").write_text(_SUITE)
    options = ("--tool-options", "pytest:workers=0")

    closing = _run(tmp_path, "pytest", "-q", "tests").splitlines()[-1]
    said = {
        name.removesuffix("s"): int(number)
        for number, name in re.findall(r"(\d+) ([a-z]+)", closing)
    }
    deselected = said.pop("deselected")
    text = _run(tmp_path, "lintro", "test", "tests", *options)
    names, row = (
        [cell.strip() for cell in line.strip("|").split("|")]
        for line in text.splitlines()
        if line.startswith(("| Tool ", "| 🧪 pytest"))
    )
    report = _run(tmp_path, "lintro", "test", "tests", *options, "--output-format=json")
    result = json.loads(report[report.index("{") :])["results"][0]
    summary = result["test_summary"]

    assert_that(said).is_equal_to(
        {
            "passed": 2,
            "failed": 1,
            "error": 2,
            "skipped": 1,
            "xfailed": 1,
            "xpassed": 1,
        },
    )
    assert_that(
        {key: int(row[names.index(name)]) for name, key in _COLUMNS.items()},
    ).is_equal_to(said)
    assert_that({key: summary[key] for key in said}).is_equal_to(said)
    assert_that(summary["other"]).is_equal_to({"deselected": deselected})
    assert_that(row[-1]).contains("1 deselected")
    assert_that(text).contains("Skipped Tests", "Expected Failures")


@pytest.mark.parametrize(
    ("closing", "expected"),
    [
        ("== 3 passed in 0.10s ==", SuiteSummary(passed=3, duration=0.1)),
        ("2 errors in 1.50s", SuiteSummary(error=2, duration=1.5)),
        ("no tests ran in 0.01s", SuiteSummary(duration=0.01)),
        (
            "= 1 failed, 2 passed, 1 warning in 65.00s (0:01:05) =",
            SuiteSummary(failed=1, passed=2, duration=65.0),
        ),
        (
            "1 passed, 4 subtests passed, 2 rerun, 3 custom-status in 0.20s",
            SuiteSummary(
                passed=1,
                other={"subtests passed": 4, "rerun": 2, "custom-status": 3},
                duration=0.2,
            ),
        ),
    ],
    ids=["passed", "errors", "nothing", "warning", "unknown-outcomes"],
)
def test_only_the_closing_line_counts(closing: str, expected: SuiteSummary) -> None:
    """Text a test printed is not a result, and unknown outcomes keep their name.

    Args:
        closing: pytest's closing line.
        expected: The summary it stands for.
    """
    printed = "9 failed, 8 passed, 7 xfailed in 6.00s\n12 skipped\n"

    assert_that(extract_pytest_summary(printed + closing)).is_equal_to(expected)


def test_without_a_closing_line_parsed_issues_keep_their_outcome() -> None:
    """In pytest's quietest mode, errors are still not counted as failures."""
    xml = (
        "<testsuite><testcase name='a'><failure/></testcase>"
        "<testcase name='b'><error/></testcase>"
        "<testcase name='c'><skipped type='pytest.skip'/></testcase>"
        "<testcase name='d'><skipped type='pytest.xfail'/></testcase></testsuite>"
    )
    issues = parse_pytest_junit_xml(xml)
    summary = process_test_summary("", issues, total_available_tests=4)

    assert_that([issue.test_status for issue in issues]).is_equal_to(
        ["FAILED", "ERROR", "SKIPPED", "XFAILED"],
    )
    assert_that(
        [summary[key] for key in ("failed", "error", "skipped", "xfailed")],
    ).is_equal_to([1, 1, 1, 1])


def test_a_plugins_own_ending_leaves_failures_to_the_parsed_tests() -> None:
    """With pytest-sugar's ending, a printed closing line is not believed."""
    output = (
        "FAILED tests/test_s.py::test_a - AssertionError\n"
        "9 passed, 8 failed in 6.00s\n\n"
        "Results (0.02s):\n       1 failed\n         - tests/test_s.py:1 test_a\n"
    )
    issues = parse_pytest_text_output(output)
    summary = process_test_summary(output, issues, total_available_tests=1)

    assert_that((summary["failed"], summary["error"])).is_equal_to((1, 0))


def test_unknown_outcomes_are_outcomes_but_reruns_are_not() -> None:
    """Of five collected tests, only the one that never ran has no outcome."""
    closing = "2 passed, 1 deselected, 1 quarantined, 3 rerun in 0.10s"
    summary = process_test_summary(closing, [], total_available_tests=5)

    assert_that(summary["no_outcome"]).is_equal_to(1)
