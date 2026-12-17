# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
"""Read paginated GitHub Actions data through the runner's authenticated gh CLI."""

from __future__ import annotations

import json
import re
import subprocess  # nosec B404 - fixed gh executable and read-only routes
import time
from collections.abc import Iterator
from datetime import datetime, timedelta
from io import BytesIO
from typing import Any
from urllib.parse import urlencode
from zipfile import ZipFile

Payload = dict[str, Any]
_SECOND = timedelta(seconds=1)
_ATTEMPTS = 3
_RESERVE = 10
_FIELDS = {
    "workflow_runs": {
        "id",
        "workflow_id",
        "name",
        "path",
        "conclusion",
        "run_attempt",
        "created_at",
        "run_started_at",
        "updated_at",
    },
    "jobs": {"id", "name", "conclusion", "started_at", "completed_at"},
}


class BudgetExhaustedError(RuntimeError):
    """Defer historical work without publishing a partial window."""


def _retry_delay(status: int, headers: bytes, body: bytes, attempt: int) -> int | None:
    """GitHub specifies Retry-After in seconds and a minute for unhinted limits."""
    retry = re.search(rb"^retry-after:[ \t]*(\d+)\s*$", headers, re.I | re.M)
    limited = status == 429 or (
        status == 403 and (retry is not None or b"secondary rate limit" in body.lower())
    )
    if not limited and not 500 <= status < 600:
        return None
    if retry:
        seconds = int(retry[1])
        # Fail instead of retrying early or consuming the entire job timeout.
        return seconds if seconds <= 300 else None
    return (60 if limited else 1) * int(2**attempt)


class Actions:
    """Read one repository serially, counting calls against the backfill budget."""

    def __init__(self, repository: str) -> None:
        """Scope all requests to the current repository."""
        self.root = f"repos/{repository}/actions"
        self.calls = 0
        self.remaining: int | None = None
        self.checkpoint: Payload | None = None
        self.limit: int | None = None

    def has_budget(self, limit: int) -> bool:
        """Respect both the local request budget and GitHub's shared allowance."""
        return self.calls < limit and (
            self.remaining is None or self.remaining > _RESERVE
        )

    def _record_allowance(self, headers: bytes, status: int) -> None:
        """Account for redirected downloads without GitHub API response headers."""
        quota = re.search(rb"^x-ratelimit-remaining:\s*(\d+)", headers, re.I | re.M)
        if quota:
            self.remaining = int(quota[1])
        elif self.remaining is not None:
            self.remaining = max(0, self.remaining - 1)
        if status in {403, 429} and self.remaining == 0:
            raise BudgetExhaustedError("GitHub Actions API allowance exhausted")

    def get(
        self,
        path: str,
        *,
        optional: bool = False,
        unreadable_ok: bool = False,
    ) -> bytes:
        """Keep logs and signed download URLs out of error messages.

        Args:
            path: Route below the repository's Actions API root.
            optional: Treat a missing (404/410) resource as empty.
            unreadable_ok: Treat a 2xx response whose body gh could not
                deliver, after retries, as empty. Only job logs use this.

        Returns:
            The raw response body.

        Raises:
            BudgetExhaustedError: The request budget or allowance is spent.
            RuntimeError: The request failed and the caller needs the data.
        """
        attempt = 0
        while True:
            if self.limit is not None and not self.has_budget(self.limit):
                raise BudgetExhaustedError("Pausing CI metrics backfill")
            self.calls += 1
            # Job logs carry ANSI colour codes. Without --allow-escape-sequences
            # gh prints the 200 headers, drops the body and exits 1.
            result = subprocess.run(  # nosec B603 B607 - fixed gh subcommand
                [
                    "gh",
                    "api",
                    f"{self.root}/{path}",
                    "--include",
                    "--allow-escape-sequences",
                ],
                capture_output=True,
                timeout=90,
                check=False,
            )
            # gh writes a status line and headers before the raw (possibly ZIP)
            # body. Split only once and never decode or normalize binary data.
            parts = re.split(rb"\r?\n\r?\n", result.stdout, maxsplit=1)
            match = re.match(rb"HTTP/\S+ (\d{3})\b", parts[0])
            if not match or len(parts) != 2:
                raise RuntimeError(f"GitHub Actions API request failed for {path}")
            status = int(match[1])
            headers, body = parts
            self._record_allowance(headers, status)
            if 200 <= status < 300:
                if not result.returncode:
                    return body
                # GitHub answered, but gh failed after the headers, usually a
                # transfer that broke mid-body, so the body is not trustworthy.
                # Retry like a server error; once retries run out, only a job
                # log may go unread, and everything else still raises.
                if attempt < _ATTEMPTS - 1:
                    time.sleep(int(2**attempt))
                    attempt += 1
                    continue
                if unreadable_ok:
                    return b""
                raise RuntimeError(
                    f"GitHub Actions API request failed for {path} "
                    f"(HTTP {status}, gh exit {result.returncode})",
                )
            if optional and status in {404, 410}:
                return b""
            delay = _retry_delay(status, headers, body, attempt)
            if delay is None or attempt == _ATTEMPTS - 1:
                break
            time.sleep(delay)
            attempt += 1
        raise RuntimeError(
            f"GitHub Actions API request failed for {path} (HTTP {status})",
        )

    def _page(self, path: str, key: str) -> Payload:
        """Checkpoint only fields used by the baseline, never full API payloads."""
        if self.checkpoint is None:
            return dict(json.loads(self.get(path)))
        pages = self.checkpoint.setdefault("pages", {})
        if path not in pages:
            data = json.loads(self.get(path))
            pages[path] = {
                "total_count": data["total_count"],
                key: [
                    {k: v for k, v in record.items() if k in _FIELDS[key]}
                    for record in data[key]
                ],
            }
        return dict(pages[path])

    def pages(self, path: str, key: str, **filters: str) -> Iterator[Payload]:
        """Page a listing, also supporting early termination by the caller."""
        page = 1
        while True:
            query = urlencode(dict(filters, page=page, per_page=100))
            data = self._page(f"{path}?{query}", key)
            yield from data[key]
            if page * 100 >= data["total_count"]:
                return
            page += 1

    def runs(self, start: datetime, end: datetime) -> Iterator[Payload]:
        """Split half-open intervals at GitHub's 1,000-result filtered search cap."""
        created = f"{start.isoformat()}..{(end - _SECOND).isoformat()}"
        query = urlencode(
            {"created": created, "per_page": 100, "exclude_pull_requests": "true"},
        )
        path = f"runs?{query}"
        first = self._page(path, "workflow_runs")
        count = first["total_count"]
        if count > 1000:
            middle = start + _SECOND * ((end - start) // _SECOND // 2)
            if middle == start:
                raise RuntimeError("Too many workflow runs in one second")
            yield from self.runs(start, middle)
            yield from self.runs(middle, end)
            return
        yield from first["workflow_runs"]
        for page in range(2, (count + 99) // 100 + 1):
            yield from self._page(f"{path}&page={page}", "workflow_runs")[
                "workflow_runs"
            ]

    def log(self, job_id: int) -> str:
        """Job lists contain step names, while diagnostic messages live in logs."""
        log = self.get(f"jobs/{job_id}/logs", optional=True, unreadable_ok=True)
        return log.decode(errors="replace")

    def history(self, branch: str) -> tuple[bytes, Payload]:
        """Only restore history published by this workflow on the default branch."""
        runs = self.pages(
            "workflows/ci-metrics.yml/runs",
            "workflow_runs",
            branch=branch,
            status="success",
        )
        for run in runs:
            if run["event"] not in {"schedule", "workflow_dispatch"}:
                continue
            for item in self.pages(f"runs/{run['id']}/artifacts", "artifacts"):
                if item["name"] != "ci-metrics" or item["expired"]:
                    continue
                archive = self.get(f"artifacts/{item['id']}/zip")
                with ZipFile(BytesIO(archive)) as bundle:
                    return bundle.read("history.csv"), json.loads(
                        bundle.read("metrics.json"),
                    )
        return b"", {}

    def timings(self, run_ids: set[int], start: datetime) -> tuple[int, bytes] | None:
        """Sample the latest available timing artifact belonging to this window."""
        for item in self.pages("artifacts", "artifacts", name="lint-timings"):
            if datetime.fromisoformat(item["created_at"]) < start:
                break
            run_id = int(item["workflow_run"]["id"])
            if (
                item["expired"]
                or run_id not in run_ids
                or item["size_in_bytes"] > 100_000
            ):
                continue
            data = self.get(f"artifacts/{item['id']}/zip", optional=True)
            if data:
                with (
                    ZipFile(BytesIO(data)) as bundle,
                    bundle.open("lint-timings.json") as report,
                ):
                    return run_id, report.read(100_000)
        return None
