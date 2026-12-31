"""Real ``lintro test`` runs whose exit status the counts alone cannot explain.

A missed coverage gate or a rejected option used to show PASS beside a failing
exit code, and tests that never ran were counted as skipped (#3975).
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - runs this interpreter on a sample project
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.parsers.base_parser import strip_ansi_codes

_REPO_ROOT = Path(__file__).parents[4]
_PASSING = "def test_passes():\n    pass\n\n\n"
_FAILING = "def test_fails():\n    assert 1 == 2\n\n\n"
_SKIPS = (
    "import pytest\n\n\n"
    "@pytest.mark.skip(reason='later')\ndef test_skipped():\n    pass\n\n\n"
    "@pytest.mark.xfail\ndef test_expected():\n    assert 1 == 2\n\n\n"
)
_MANY = (
    "import pytest\n\n\n"
    "@pytest.mark.parametrize('number', range(35))\n"
    "def test_many(number):\n    pass\n\n\n"
)
_UNTESTED = "def _untested():\n    a = 1\n    b = 2\n    return a + b\n\n\n"


@dataclass(frozen=True)
class _Case:
    """One sample suite and what Lintro must report for it.

    Attributes:
        source: Content of the only test file.
        counts: Expected passed, failed, skipped and total.
        options: Extra tool options.
        addopts: Extra ``PYTEST_ADDOPTS``.
        reason: Expected wording of pytest's exit status; empty for a pass.
        quote: Text of pytest's own output that must be shown.
        no_outcome: Collected tests expected to have no outcome.
    """

    source: str
    counts: tuple[int, int, int, int]
    options: str = "workers=0"
    addopts: str = ""
    reason: str = ""
    quote: str = ""
    no_outcome: int = 0


_CASES = {
    "passing": _Case(_PASSING + _SKIPS, (1, 0, 1, 3)),
    "passing-xdist": _Case(_PASSING + _SKIPS, (1, 0, 1, 3), "workers=2"),
    "failing": _Case(
        _PASSING + _FAILING,
        (1, 1, 0, 2),
        reason="pytest exited 1 (tests failed)",
        quote="> FAILED tests/test_sample.py::test_fails",
    ),
    "coverage-gate-missed": _Case(
        _UNTESTED + _PASSING,
        (1, 0, 0, 1),
        options="workers=0,pytest:coverage_threshold=95",
        reason="pytest exited 1 (no test was reported as failed)",
        quote="> FAIL Required test coverage of 95% not reached.",
    ),
    "coverage-gate-missed-before-a-long-summary": _Case(
        _UNTESTED + _MANY,
        (35, 0, 0, 35),
        options="workers=0,pytest:coverage_threshold=95",
        addopts="-rA --color=yes",
        reason="pytest exited 1 (no test was reported as failed)",
        quote="> FAIL Required test coverage of 95% not reached.",
    ),
    "missing-plugin": _Case(
        _PASSING + _FAILING,
        (0, 0, 0, 2),
        options="workers=0,pytest:json_report=True",
        addopts="-p no:pytest_jsonreport",
        reason="pytest exited 4 (usage error)",
        quote="unrecognized arguments: --json-report",
        no_outcome=2,
    ),
    "no-tests": _Case(
        _PASSING,
        (0, 0, 0, 0),
        addopts="-k nothing_matches",
        reason="pytest exited 5 (no tests collected)",
        quote="1 deselected",
    ),
    "interrupted": _Case(
        _PASSING + "def test_stops():\n    raise KeyboardInterrupt\n\n\n" + _FAILING,
        (1, 0, 0, 3),
        reason="pytest exited 2 (interrupted)",
        quote="KeyboardInterrupt",
        no_outcome=2,
    ),
    "stopped-early": _Case(
        _FAILING + _PASSING,
        (0, 1, 0, 2),
        options="workers=0,pytest:maxfail=1",
        reason="pytest exited 1 (tests failed)",
        quote="stopping after 1 failures",
        no_outcome=1,
    ),
}


def _lintro_test(
    root: Path,
    case: _Case,
    *extra: str,
) -> subprocess.CompletedProcess[str]:
    """Run ``lintro test`` on a sample suite.

    Args:
        root: Empty directory for the sample project.
        case: The suite and its options.
        *extra: Extra command-line arguments.

    Returns:
        The finished process.
    """
    test_file = root / "tests" / "test_sample.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text(case.source, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COV", "PYTEST"))}
    env["PYTHONPATH"] = str(_REPO_ROOT)
    env["PYTEST_ADDOPTS"] = f"-p no:randomly {case.addopts}"
    return subprocess.run(  # nosec B603 - fixed argv list; no shell
        [
            *(sys.executable, "-m", "lintro", "test", "tests", *extra),
            *("--tool-options", f"pytest:{case.options}"),
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.mark.parametrize("case", _CASES.values(), ids=_CASES)
def test_table_and_json_report_the_same_verdict(case: _Case, tmp_path: Path) -> None:
    """Status, counts, reason and pytest's own words agree in both outputs.

    Args:
        case: The suite and its expected report.
        tmp_path: Directory for the sample projects.
    """
    passes = not case.reason

    table = _lintro_test(tmp_path / "table", case)
    text = strip_ansi_codes(table.stdout)
    row = next(line for line in text.splitlines() if line.startswith("| 🧪 pytest"))
    cells = [cell.strip() for cell in row.strip("|").split("|")]
    header = next(line for line in text.splitlines() if line.startswith("| Tool"))
    names = [name.strip() for name in header.strip("|").split("|")]
    columns = [names.index(n) for n in ("Passed", "Failed", "Skipped", "Total")]
    assert_that(table.returncode == 0).is_equal_to(passes)
    assert_that(cells[1]).ends_with("PASS" if passes else "FAIL")
    assert_that(tuple(int(cells[i]) for i in columns)).is_equal_to(case.counts)
    assert_that(cells[-1]).contains(case.reason)
    assert_that(text).contains(case.quote)

    report = _lintro_test(tmp_path / "json", case, "--output-format", "json")
    # The whole of stdout is the document (#3994).
    result = json.loads(report.stdout)["results"][0]
    assert_that(report.stderr).contains("[LINTRO] Tests: ")
    summary = next(
        json.loads(line)
        for line in result["output"].splitlines()
        if line.startswith("{")
    )
    assert_that(report.returncode == 0).is_equal_to(passes)
    assert_that(result["success"]).is_equal_to(passes)
    assert_that(result["issues_count"]).is_equal_to(case.counts[1])
    assert_that(
        tuple(summary[key] for key in ("passed", "failed", "skipped", "total")),
    ).is_equal_to(case.counts)
    assert_that(summary.get("no_outcome", 0)).is_equal_to(case.no_outcome)
    assert_that(result["output"]).contains(case.reason, case.quote)


@pytest.mark.parametrize(
    ("output_format", "first_line"),
    [("csv", "tool,issues_count,"), ("markdown", "# Lintro Report")],
)
def test_a_document_on_stdout_starts_with_its_own_first_line(
    tmp_path: Path,
    output_format: str,
    first_line: str,
) -> None:
    """The line that describes the run is on stderr (#3994).

    Args:
        tmp_path: Directory for the sample project.
        output_format: Format of the document.
        first_line: Start of its first line.
    """
    run = _lintro_test(
        tmp_path,
        _Case(_PASSING, (1, 0, 0, 1)),
        "--output-format",
        output_format,
    )

    assert_that(run.stdout).starts_with(first_line)
    assert_that(run.stderr).contains("[LINTRO] Tests: 1")
