# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
"""Statistics and fixed-string diagnostics for CI efficiency reports."""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import datetime
from statistics import median

from scripts.ci.metrics.actions_api import Actions, Payload

_SHUTDOWN = "The runner has received a shutdown signal"
_EXIT_143 = re.compile(r"\bexit(?: code:?)? 143\b")
_RATE_LIMIT = "API rate limit exceeded for installation"
_DOWNLOAD = "Unable to download artifact"
# Changed-files lint, full lint, and the original September drain-window cap.
_LINT_CAPS = (30, 45, 55)


@dataclass
class Signatures:
    """Count each signature at most once per failed job."""

    shutdown_kills: int = 0
    cap_timeouts: int = 0
    installation_403s: int = 0
    artifact_failures: int = 0
    missing_logs: int = 0

    def count(self, job: Payload, log: str) -> None:
        """Prefer a cap hit to a shutdown, as timeouts can also emit SIGTERM."""
        seconds = elapsed(job, "started_at", "completed_at")
        failed = job["conclusion"] == "failure"
        lint = "dogfooding lint" in job["name"].lower()
        at_cap = (
            lint
            and seconds is not None
            and any(abs(seconds - cap * 60) <= 10 for cap in _LINT_CAPS)
        )
        if job["conclusion"] == "timed_out" or at_cap:
            self.cap_timeouts += 1
        elif failed and (
            _SHUTDOWN in log
            or _EXIT_143.search(log)
            or (lint and seconds is not None and 660 <= seconds <= 1200)
        ):
            self.shutdown_kills += 1
        self.installation_403s += _RATE_LIMIT in log
        self.artifact_failures += _DOWNLOAD in log
        self.missing_logs += not log


def elapsed(record: Payload, start: str, end: str) -> float | None:
    """Omit unmeasurable intervals, including cancellations before runner start."""
    if not record.get(start) or not record.get(end):
        return None
    delta = datetime.fromisoformat(record[end]) - datetime.fromisoformat(record[start])
    return delta.total_seconds() if delta.total_seconds() >= 0 else None


def percentiles(values: Iterable[float | None]) -> tuple[float | None, float | None]:
    """Use the ordinary median and nearest-rank p90, in seconds."""
    sample = sorted(value for value in values if value is not None)
    if not sample:
        return None, None
    return median(sample), sample[math.ceil(len(sample) * 0.9) - 1]


def _signatures(api: Actions, failed: list[Payload]) -> Counter[str]:
    """Replay completed job counts without downloading or persisting their logs."""
    totals = Counter(asdict(Signatures()))
    saved = (
        api.checkpoint.setdefault("counts", {}) if api.checkpoint is not None else {}
    )
    for run in failed:
        for job in api.pages(f"runs/{run['id']}/jobs", "jobs"):
            if job["conclusion"] not in {"failure", "cancelled", "timed_out"}:
                continue
            key = str(job["id"])
            if key not in saved:
                counts = Signatures()
                counts.count(job, api.log(job["id"]))
                saved[key] = asdict(counts)
            totals.update(saved[key])
    return totals


def summarize(api: Actions, runs: Iterable[Payload]) -> list[Payload]:
    """Group by workflow and read jobs and diagnostic logs only for failed runs."""
    groups: dict[int, list[Payload]] = defaultdict(list)
    for run in runs:
        groups[run["workflow_id"]].append(run)
    rows = []
    for workflow_id, group in groups.items():
        latest = max(group, key=lambda run: run["created_at"])
        failed = [run for run in group if run["conclusion"] in {"failure", "timed_out"}]
        duration, duration_p90 = percentiles(
            elapsed(run, "run_started_at", "updated_at")
            for run in group
            if run["conclusion"]
        )
        queue, queue_p90 = percentiles(
            elapsed(run, "created_at", "run_started_at") for run in group
        )
        rows.append(
            {
                "workflow_id": workflow_id,
                "workflow": latest["name"] or latest["path"],
                "runs": len(group),
                "failures": len(failed),
                "cancels": sum(run["conclusion"] == "cancelled" for run in group),
                "duration_median_s": duration,
                "duration_p90_s": duration_p90,
                "queue_median_s": queue,
                "queue_p90_s": queue_p90,
                "rerun_share": sum(run["run_attempt"] > 1 for run in group)
                / len(group),
                **_signatures(api, failed),
            },
        )
    return sorted(rows, key=lambda row: row["workflow"])
