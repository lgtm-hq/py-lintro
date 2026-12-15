# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
"""Exercise the Docker dogfood timing publisher and its workflow wiring."""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - fixed local script under test
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from assertpy import assert_that

_ROOT = Path(__file__).resolve().parents[3]
_SCRIPT = _ROOT / "scripts/ci/publish-lint-timings.py"


@pytest.fixture
def report() -> dict[str, Any]:
    """A failed parallel run, with six measured tools and one skipped tool."""
    return {
        "results": [
            {"tool": "ruff", "duration_seconds": 1.0, "output": "diagnostics"},
            {"tool": "black", "duration_seconds": 3.0},
            {"tool": "shellcheck", "duration_seconds": None, "skipped": True},
            {"tool": "mypy", "duration_seconds": 5.0, "success": False},
            {"tool": "bandit", "duration_seconds": 4.0},
            {"tool": "semgrep", "duration_seconds": 6.0},
            {"tool": "typos", "duration_seconds": 2.0},
        ],
        "summary": {
            "wall_seconds": 8.0,
            # The report sums unrounded durations, then rounds the total.
            "cumulative_tool_seconds": 20.99,
            "slowest_tools": [
                ["semgrep", 6.0],
                ["mypy", 5.0],
                ["bandit", 4.0],
                ["black", 3.0],
                ["typos", 2.0],
            ],
        },
    }


def _publish(
    directory: Path,
    source: str | None,
    *,
    summary: Path | None = None,
) -> str:
    """Run the standalone publisher and require a successful exit."""
    if source is not None:
        path = directory / ".lintro/artifacts/json/results.json"
        path.parent.mkdir(parents=True)
        path.write_text(source, encoding="utf-8")
    env = os.environ.copy()
    env.pop("GITHUB_STEP_SUMMARY", None)
    if summary is not None:
        env["GITHUB_STEP_SUMMARY"] = str(summary)
    return subprocess.run(  # nosec B603 - fixed interpreter and script
        [sys.executable, str(_SCRIPT)],
        cwd=directory,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def test_artifact_without_summary(tmp_path: Path, report: dict[str, Any]) -> None:
    """Keep all durations, including nulls, without copying lint diagnostics."""
    _publish(tmp_path, json.dumps(report))
    data = json.loads((tmp_path / "lint-timings.json").read_text())
    assert_that(data["results"]).is_equal_to(
        [
            {"tool": row["tool"], "duration_seconds": row["duration_seconds"]}
            for row in report["results"]
        ],
    )


def test_append_slowest_five(tmp_path: Path, report: dict[str, Any]) -> None:
    """Shares use cumulative time across all tools, even outside the top five."""
    summary = tmp_path / "summary.md"
    summary.write_text("Existing summary\n")
    _publish(tmp_path, json.dumps(report), summary=summary)
    assert_that(summary.read_text()).is_equal_to(
        "Existing summary\n\n## Slowest lint tools\n\n"
        "| Tool | Seconds | Share of total tool time |\n"
        "| --- | ---: | ---: |\n"
        "| semgrep | 6.00 | 28.6% |\n"
        "| mypy | 5.00 | 23.8% |\n"
        "| bandit | 4.00 | 19.1% |\n"
        "| black | 3.00 | 14.3% |\n"
        "| typos | 2.00 | 9.5% |\n",
    )


def test_zero_total(tmp_path: Path) -> None:
    """A measured zero still gets a row and never causes division by zero."""
    report = {
        "results": [{"tool": "ruff", "duration_seconds": 0.0}],
        "summary": {"cumulative_tool_seconds": 0.0, "slowest_tools": [["ruff", 0.0]]},
    }
    summary = tmp_path / "summary.md"
    _publish(tmp_path, json.dumps(report), summary=summary)
    assert_that(summary.read_text()).contains("| ruff | 0.00 | 0.0% |")


def test_only_skipped_tools(tmp_path: Path) -> None:
    """Null durations survive in the artifact without fabricating a ranking."""
    report = {
        "results": [{"tool": "ruff", "duration_seconds": None}],
        "summary": {"cumulative_tool_seconds": None, "slowest_tools": []},
    }
    summary = tmp_path / "summary.md"
    _publish(tmp_path, json.dumps(report), summary=summary)
    data = json.loads((tmp_path / "lint-timings.json").read_text())
    assert_that(data["results"]).is_equal_to(report["results"])
    assert_that(summary.exists()).is_false()


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        (None, "missing"),
        ("{", "malformed"),
        ("[]", "malformed"),
        ('{"results": [], "summary": {}}', "empty"),
        ('{"results": [{"tool": "ruff"}]}', "malformed"),
    ],
)
def test_unusable_report(tmp_path: Path, source: str | None, reason: str) -> None:
    """Missing, empty and invalid reports are notices, never lint failures."""
    summary = tmp_path / "summary.md"
    output = _publish(tmp_path, source, summary=summary)
    assert_that(output).contains("::notice::", reason)
    assert_that((tmp_path / "lint-timings.json").exists()).is_false()
    assert_that(summary.exists()).is_false()


@pytest.mark.parametrize("duration", [-1, True, "1s", float("inf")])
def test_invalid_duration(
    tmp_path: Path,
    report: dict[str, Any],
    duration: object,
) -> None:
    """Reject invalid measurements even outside the displayed ranking."""
    report["results"][0]["duration_seconds"] = duration
    output = _publish(tmp_path, json.dumps(report))
    assert_that(output).contains("::notice::", "malformed")
    assert_that((tmp_path / "lint-timings.json").exists()).is_false()


def test_summary_failure_preserves_artifact(
    tmp_path: Path,
    report: dict[str, Any],
) -> None:
    """An unwritable summary cannot lose the JSON or fail the step."""
    output = _publish(tmp_path, json.dumps(report), summary=tmp_path)
    assert_that(output).contains("::notice::", "summary")
    assert_that((tmp_path / "lint-timings.json").is_file()).is_true()


def test_timings_follow_all_lint_attempts_without_gating() -> None:
    """The job consumes the final upload even when the lint attempt failed."""
    jobs = yaml.safe_load((_ROOT / ".github/workflows/docker-ci.yml").read_text())[
        "jobs"
    ]
    job = jobs["lint-timings"]
    assert_that(job["needs"]).contains(
        "dogfooding-lint",
        "dogfooding-lint-changed",
        "dogfooding_lint_retry",
    )
    assert_that(job["if"]).contains("always()")
    assert_that(job["continue-on-error"]).is_true()
    assert_that(jobs["code-quality-gate"]["needs"]).does_not_contain("lint-timings")
    steps = job["steps"]
    download = next(
        step for step in steps if "download-artifact@" in step.get("uses", "")
    )
    publish = next(step for step in steps if "run" in step)
    upload = next(step for step in steps if "upload-artifact@" in step.get("uses", ""))
    assert_that(download["with"]["name"]).is_equal_to("linting-json-report")
    assert_that(download["with"]["path"]).is_equal_to(".lintro/artifacts/json")
    assert_that(publish["run"]).contains("scripts/ci/publish-lint-timings.py")
    assert_that(upload["continue-on-error"]).is_true()
    assert_that(upload["with"]["name"]).is_equal_to("lint-timings")
    assert_that(upload["with"]["path"]).is_equal_to("lint-timings.json")
    assert_that(upload["with"]["retention-days"]).is_equal_to(90)
