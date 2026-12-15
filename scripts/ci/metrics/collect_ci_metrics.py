# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
"""Publish the last complete UTC day, keeping a resumable rolling CSV."""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
from datetime import UTC, date, datetime, time, timedelta
from html import escape
from pathlib import Path
from zipfile import BadZipFile

from scripts.ci.metrics.actions_api import Actions, Payload
from scripts.ci.metrics.workflow_stats import summarize

_BASELINE = date(2026, 9, 4)
_DAY = timedelta(days=1)
_BASELINE_END = _BASELINE + 2 * _DAY
_HISTORY_DAYS = 365
# Leave room for the rest of the repository's 1,000 requests/hour. Finish a
# window once started so a partial day's counts never replace a complete row.
_BACKFILL_BUDGET = 500
_NOTE = (
    "Durations cover the last attempt only. Queue time starts at run creation. "
    "Times are in seconds. Missing logs make signature counts incomplete."
)
_COLUMNS = (
    "workflow",
    "runs",
    "failures",
    "cancels",
    "duration_median_s",
    "duration_p90_s",
    "queue_median_s",
    "queue_p90_s",
    "rerun_share",
    "shutdown_kills",
    "cap_timeouts",
    "installation_403s",
    "artifact_failures",
    "missing_logs",
)


def lint_summary(api: Actions, run_ids: set[int], start: datetime) -> Payload | None:
    """Keep only validated tool names and durations from one optional PR artifact."""
    try:
        sample = api.timings(run_ids, start)
        if not sample:
            return None
        run_id, data = sample
        tools = {}
        for result in json.loads(data)["results"]:
            name, seconds = result["tool"], result["duration_seconds"]
            if (
                re.fullmatch(r"[a-zA-Z0-9_.-]+", name)
                and isinstance(seconds, (float, int))
                and not isinstance(seconds, bool)
                and math.isfinite(seconds)
                and seconds >= 0
            ):
                tools[name] = seconds
        slowest = sorted(tools.items(), key=lambda item: item[1], reverse=True)[:5]
        return {"run_id": run_id, "slowest_seconds": slowest} if slowest else None
    except (ValueError, KeyError, TypeError, BadZipFile, OverflowError, RecursionError):
        print("::notice::Ignoring malformed lint-timings artifact")
        return None


def window(api: Actions, start: date, end: date, *, timings: bool = False) -> Payload:
    """Report one UTC window, with the end date exclusive."""
    since = datetime.combine(start, time.min, tzinfo=UTC)
    until = datetime.combine(end, time.min, tzinfo=UTC)
    runs = {run["id"]: run for run in api.runs(since, until)}
    report: Payload = {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "workflows": summarize(api, runs.values()),
    }
    if timings and runs and (sample := lint_summary(api, set(runs), since)):
        report["lint_timings"] = sample
    return report


def collect(
    api: Actions,
    today: date,
    previous: Payload,
    days: int,
    dispatch: bool,
) -> Payload:
    """Always publish yesterday first, then advance the oldest pending day."""
    daily = window(api, today - _DAY, today, timings=True)
    windows = [daily]
    pending = previous.get("next_backfill")
    cursor = date.fromisoformat(pending) if pending else today - _DAY
    if previous.get("windows"):
        # A skipped or failed schedule leaves a gap after the last daily report.
        cursor = min(cursor, date.fromisoformat(previous["windows"][0]["end"]))
    if dispatch and not previous.get("baseline_collected"):
        windows.append(window(api, _BASELINE, _BASELINE_END))
        cursor = _BASELINE_END
    cursor = max(_BASELINE_END, min(cursor, today - days * _DAY))
    while cursor < today - _DAY and api.calls < _BACKFILL_BUDGET:
        windows.append(window(api, cursor, cursor + _DAY))
        cursor += _DAY
    return {
        "note": _NOTE,
        "windows": windows,
        "baseline_collected": dispatch or previous.get("baseline_collected", False),
        "next_backfill": cursor.isoformat() if cursor < today - _DAY else None,
    }


def write_history(path: Path, previous: bytes, report: Payload, today: date) -> None:
    """Replace repeated windows and retain a year of daily rows plus the baseline."""
    cutoff = (today - _HISTORY_DAYS * _DAY).isoformat()
    windows = report["windows"]
    replaced = {(item["start"], item["end"]) for item in windows}
    rows = [
        row
        for row in csv.DictReader(previous.decode().splitlines())
        if (row["start"], row["end"]) not in replaced
        and (row["start"] >= cutoff or row["start"] == _BASELINE.isoformat())
    ]
    for item in windows:
        for stats in item["workflows"]:
            row = {"start": item["start"], "end": item["end"], **stats}
            # A workflow name can originate in a pull request. Quote formulas.
            if row["workflow"].lstrip().startswith(("=", "+", "-", "@")):
                row["workflow"] = "'" + row["workflow"]
            rows.append(row)
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=("start", "end", "workflow_id", *_COLUMNS),
        )
        writer.writeheader()
        writer.writerows(sorted(rows, key=lambda row: (row["start"], row["workflow"])))


def markdown(report: Payload) -> str:
    """Render the daily and baseline tables, keeping longer backfills in the CSV."""
    lines = ["## CI efficiency", "", _NOTE, ""]
    for index, item in enumerate(report["windows"]):
        if index and item["start"] != _BASELINE.isoformat():
            continue
        lines.extend(
            [
                f"### {item['start']} to {item['end']} (UTC, end exclusive)",
                "",
                "| Workflow | Runs | Failed | Cancelled | Duration median | p90 | "
                "Queue median | p90 | Rerun | Kills | Caps | Installation 403 | "
                "Artifact failures | Missing logs |",
                "| --- |" + " ---: |" * (len(_COLUMNS) - 1),
            ],
        )
        for row in item["workflows"]:
            cells = ["—" if row[key] is None else str(row[key]) for key in _COLUMNS]
            cells[0] = escape(" ".join(cells[0].splitlines())).replace("|", "&#124;")
            cells[_COLUMNS.index("rerun_share")] = f"{row['rerun_share']:.1%}"
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")
        if sample := item.get("lint_timings"):
            lines.append(f"Slowest lint tools in run {sample['run_id']}")
            lines.extend(
                f"- {name} ({seconds:.2f} s)"
                for name, seconds in sample["slowest_seconds"]
            )
            lines.append("")
    if report["next_backfill"]:
        lines.append(
            f"Backfill resumes on the next run from {report['next_backfill']}.",
        )
    return "\n".join(lines) + "\n"


def main() -> None:
    """Collect and write the three members of the ci-metrics artifact."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--days",
        type=int,
        default=1,
        help="Complete UTC days to collect",
    )
    args = parser.parse_args()
    if not 1 <= args.days <= _HISTORY_DAYS:
        parser.error("--days must be between 1 and 365")
    branch = os.getenv("DEFAULT_BRANCH", "").strip()
    if not branch:
        parser.error("DEFAULT_BRANCH is required to restore CI metrics history")
    api = Actions(os.environ["GITHUB_REPOSITORY"])
    history, previous = api.history(branch)
    today = datetime.now(UTC).date()
    report = collect(
        api,
        today,
        previous,
        args.days,
        os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch",
    )
    output = Path("ci-metrics")
    output.mkdir(exist_ok=True)
    write_history(output / "history.csv", history, report, today)
    (output / "metrics.json").write_text(
        json.dumps(report, indent=2) + "\n",
        encoding="utf-8",
    )
    table = markdown(report)
    (output / "metrics.md").write_text(table, encoding="utf-8")
    if summary := os.getenv("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as stream:
            stream.write(table)


if __name__ == "__main__":
    main()
