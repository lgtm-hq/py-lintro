#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
"""Publish dogfood tool timings from the current run's linting-json-report.

Keep the report's results[].tool and duration_seconds fields, including nulls,
without retaining lint output for 90 days. The report ranks tools before rounding
and sums their times before rounding, so use its summary for both operations.
"""

from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path
from typing import Any

_REPORT = Path(".lintro/artifacts/json/results.json")
_ARTIFACT = Path("lint-timings.json")


def _seconds(value: object) -> float:
    """Validate a measured duration from the JSON report."""
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError("invalid duration")
    return float(value)


def _durations(results: list[dict[str, Any]]) -> dict[str, float | None]:
    """Collect every tool, restricting names to plain identifiers for Markdown."""
    durations: dict[str, float | None] = {}
    for result in results:
        tool = result["tool"]
        if not re.fullmatch(r"[a-zA-Z0-9_.-]+", tool) or tool in durations:
            raise ValueError("invalid tool name")
        value = result["duration_seconds"]
        durations[tool] = None if value is None else _seconds(value)
    return durations


def _table(summary: dict[str, Any], durations: dict[str, float | None]) -> str:
    """Render the reported ranking as a share of cumulative parallel tool time."""
    slowest = summary["slowest_tools"]
    measured = sum(value is not None for value in durations.values())
    if not isinstance(slowest, list) or len(slowest) != min(5, measured):
        raise ValueError("invalid ranking")
    if not slowest:
        return ""
    total = _seconds(summary["cumulative_tool_seconds"])
    lines = [
        "\n## Slowest lint tools\n",
        "| Tool | Seconds | Share of total tool time |",
        "| --- | ---: | ---: |",
    ]
    for tool, value in slowest:
        seconds = _seconds(value)
        if durations[tool] != seconds:
            raise ValueError("ranking disagrees with results")
        share = seconds / total if total else 0.0
        lines.append(f"| {tool} | {seconds:.2f} | {share:.1%} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    """Publish best-effort evidence independently of the lint exit code."""
    try:
        report = json.loads(_REPORT.read_text(encoding="utf-8"))
        results = report["results"]
        if not isinstance(results, list):
            raise ValueError("invalid results")
        if not results:
            print("::notice::Skipping lint timings: empty report.")
            return
        durations = _durations(results)
        table = _table(report["summary"], durations)
    except FileNotFoundError:
        print(f"::notice::Skipping lint timings: missing {_REPORT}.")
        return
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        print(f"::notice::Skipping lint timings: malformed or unreadable {_REPORT}.")
        return

    rows = [
        {"tool": tool, "duration_seconds": seconds}
        for tool, seconds in durations.items()
    ]
    try:
        _ARTIFACT.write_text(
            json.dumps({"results": rows}, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError:
        print(f"::notice::Could not write {_ARTIFACT}.")

    if table and (path := os.environ.get("GITHUB_STEP_SUMMARY")):
        try:
            with Path(path).open("a", encoding="utf-8") as summary:
                summary.write(table)
        except OSError:
            print("::notice::Could not append lint timings to the job summary.")


if __name__ == "__main__":
    main()
