# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
"""Exercise the daily workflow with recorded and synthetic Actions payloads."""

from __future__ import annotations

import csv
import json
import subprocess  # nosec B404 - construct fixture results only
import sys
import time
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

import pytest
import yaml
from assertpy import assert_that

from scripts.ci.metrics import collect_ci_metrics as collector
from scripts.ci.metrics.actions_api import Actions
from scripts.ci.metrics.workflow_stats import Signatures, percentiles, summarize

# Fields retained from the Sep 5 drain, including a fourth attempt.
_RUN = {
    "id": 33956917523,
    "workflow_id": 282334033,
    "name": "CI - Docker",
    "conclusion": "failure",
    "created_at": "2026-09-05T09:02:59Z",
    "run_started_at": "2026-09-05T11:01:49Z",
    "updated_at": "2026-09-05T11:45:32Z",
    "run_attempt": 4,
}
_JOB = {
    "id": 101295953301,
    "name": "dogfooding-lint / 🛠️ Dogfooding Lint",
    "conclusion": "failure",
    "started_at": "2026-09-05T11:01:54Z",
    "completed_at": "2026-09-05T11:21:37Z",
}
_START = datetime(2026, 9, 5, tzinfo=UTC)


def _archive(**files: str) -> bytes:
    """Create an Actions download in memory."""
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        for name, value in files.items():
            archive.writestr(name, value)
    return stream.getvalue()


@pytest.fixture
def responses(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Fail on unexpected API routes, including jobs of successful runs."""
    routes: dict[str, Any] = {
        "workflows/ci-metrics.yml/runs": {"total_count": 0, "workflow_runs": []},
        "runs": {"total_count": 1, "workflow_runs": [_RUN]},
        "runs/33956917523/jobs": {"total_count": 1, "jobs": [_JOB]},
        "jobs/101295953301/logs": b"HTTP 410",
        "artifacts": {"total_count": 0, "artifacts": []},
    }

    def request(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        path = urlsplit(args[2]).path.removeprefix("repos/org/repo/actions/")
        payload = routes[path]
        if isinstance(payload, bytes) and payload.startswith(b"HTTP "):
            error = b"HTTP/2.0 " + payload[5:] + b" Error\nX-Test: ok\r\n\r\n"
            return subprocess.CompletedProcess(args, 1, error, payload)
        output = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        if "--include" in args:
            output = b"HTTP/2.0 200 OK\nX-Test: ok\r\n\r\n" + output
        return subprocess.CompletedProcess(args, 0, output, b"")

    monkeypatch.setattr(subprocess, "run", request)
    return routes


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ([], (None, None)),
        ([None, 0], (0, 0)),
        ([8, 2], (5, 8)),
        ([8, 2, 4], (4, 8)),
        (list(range(10, 0, -1)), (5.5, 9)),
    ],
)
def test_percentiles(
    values: list[float | None],
    expected: tuple[float | None, ...],
) -> None:
    """The median interpolates and p90 is a measured value even in small samples."""
    assert_that(percentiles(values)).is_equal_to(expected)


def test_failed_runs_only(responses: dict[str, Any]) -> None:
    """Last-attempt wall time and original queue wait use different start points."""
    cancelled = dict(
        _RUN,
        id=1,
        run_attempt=1,
        conclusion="cancelled",
        run_started_at=None,
    )
    success = dict(
        _RUN,
        id=2,
        workflow_id=282334040,
        name="CI - Tests",
        run_attempt=1,
        conclusion="success",
    )
    rows = summarize(Actions("org/repo"), [_RUN, cancelled, success])
    assert_that(rows[0]).is_equal_to(
        {
            "workflow_id": 282334033,
            "workflow": "CI - Docker",
            "runs": 2,
            "failures": 1,
            "cancels": 1,
            "duration_median_s": 2623,
            "duration_p90_s": 2623,
            "queue_median_s": 7130,
            "queue_p90_s": 7130,
            "rerun_share": 0.5,
            "shutdown_kills": 1,
            "cap_timeouts": 0,
            "installation_403s": 0,
            "artifact_failures": 0,
            "missing_logs": 1,
        },
    )
    assert_that(rows[1]["rerun_share"]).is_zero()
    assert_that(rows[1]["failures"]).is_zero()


@pytest.mark.parametrize(
    ("log", "counter"),
    [
        ("Process completed with exit code 143.", "shutdown_kills"),
        ("The runner has received a shutdown signal", "shutdown_kills"),
        ("403 API rate limit exceeded for installation", "installation_403s"),
        ("Unable to download artifact(s)", "artifact_failures"),
    ],
)
def test_signatures_count_once_per_job(log: str, counter: str) -> None:
    """Repeated log lines count once and unrelated errors stay separate."""
    signatures = Signatures()
    signatures.count(dict(_JOB, name="Build"), f"{log}\n{log}")
    assert_that(vars(signatures)[counter]).is_equal_to(1)
    assert_that(sum(vars(signatures).values())).is_equal_to(1)


@pytest.mark.parametrize(
    ("minutes", "conclusion", "expected"),
    [
        (30, "failure", 1),
        (45, "failure", 1),
        (55, "cancelled", 1),
        (15, "timed_out", 1),
        (28, "failure", 0),
    ],
)
def test_ceiling_precedes_shutdown(
    minutes: int,
    conclusion: str,
    expected: int,
) -> None:
    """A cap hit can emit SIGTERM, including on the historical cancelled job."""
    job = dict(
        _JOB,
        conclusion=conclusion,
        started_at=_START.isoformat(),
        completed_at=(_START + timedelta(minutes=minutes, seconds=1)).isoformat(),
    )
    counts = Signatures()
    counts.count(job, "exit 143")
    assert_that(counts.cap_timeouts).is_equal_to(expected)
    assert_that(counts.shutdown_kills).is_equal_to(1 - expected)


def test_busy_window_and_pagination(monkeypatch: pytest.MonkeyPatch) -> None:
    """A capped day splits into disjoint halves and pages each independently."""
    api = Actions("org/repo")

    def get(path: str) -> bytes:
        query = parse_qs(urlsplit(path).query)
        start, end = map(datetime.fromisoformat, query["created"][0].split(".."))
        if end - start > timedelta(hours=12):
            return b'{"total_count": 2500, "workflow_runs": []}'
        page = int(query.get("page", ["1"])[0])
        return json.dumps(
            {
                "total_count": 101,
                "workflow_runs": [[start.hour, end.hour, end.second, page]],
            },
        ).encode()

    monkeypatch.setattr(api, "get", get)
    assert_that(list(api.runs(_START, _START + timedelta(days=1)))).is_equal_to(
        [[0, 11, 59, 1], [0, 11, 59, 2], [12, 23, 59, 1], [12, 23, 59, 2]],
    )


def test_publish_without_timings(
    responses: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Run the actual entry point offline and append the same table to the summary."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["collect_ci_metrics"])
    monkeypatch.setenv("GITHUB_REPOSITORY", "org/repo")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("DEFAULT_BRANCH", "main")
    summary = tmp_path / "summary.md"
    summary.write_text("Earlier step\n")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    collector.main()
    output = tmp_path / "ci-metrics"
    report = json.loads((output / "metrics.json").read_text())
    assert_that(report["windows"][0]).does_not_contain_key("lint_timings")
    table = (output / "metrics.md").read_text()
    assert_that(table).contains(
        "last attempt only",
        "| CI - Docker | 1 | 1 | 0 |",
        "100.0%",
    )
    assert_that(summary.read_text()).is_equal_to("Earlier step\n" + table)
    assert_that((output / "history.csv").read_text()).contains("CI - Docker,1,1,0")


def test_lint_sample_and_history(responses: dict[str, Any]) -> None:
    """Restore a trusted report and show only measured tools from the daily run."""
    responses["workflows/ci-metrics.yml/runs"] = {
        "total_count": 1,
        "workflow_runs": [{"id": 1, "event": "schedule"}],
    }
    responses["runs/1/artifacts"] = {
        "total_count": 1,
        "artifacts": [{"id": 2, "name": "ci-metrics", "expired": False}],
    }
    responses["artifacts/2/zip"] = _archive(
        **{
            "history.csv": "earlier",
            "metrics.json": '{"baseline_collected":true}',
        },
    )
    responses["artifacts"] = {
        "total_count": 1,
        "artifacts": [
            {
                "id": 3,
                "workflow_run": {"id": _RUN["id"]},
                "expired": False,
                "size_in_bytes": 1000,
                "created_at": _RUN["updated_at"],
            },
        ],
    }
    responses["artifacts/3/zip"] = _archive(
        **{
            "lint-timings.json": json.dumps(
                {
                    "results": [
                        {"tool": "ruff", "duration_seconds": 1},
                        {"tool": "mypy", "duration_seconds": 3},
                        {"tool": "other", "duration_seconds": None},
                        {"tool": "bad|name", "duration_seconds": 2},
                    ],
                },
            ),
        },
    )
    api = Actions("org/repo")
    data, previous = api.history("main")
    report = collector.collect(api, date(2026, 9, 6), previous, 1, True)
    assert_that(data).is_equal_to(b"earlier")
    assert_that(report["windows"]).is_length(1)
    assert_that(collector.markdown(report)).contains(
        "mypy (3.00 s)\n- ruff (1.00 s)",
    ).does_not_contain("other").does_not_contain("bad|name")


def test_resume_and_roll_history(
    responses: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A first dispatch preserves Sep 4–5 across pause, retry and rollover."""
    api = Actions("org/repo")
    today = date(2026, 9, 9)
    monkeypatch.setattr(collector, "_BACKFILL_BUDGET", 1)
    first = collector.collect(api, today, {}, 1, True)
    assert_that(first["next_backfill"]).is_equal_to("2026-09-06")
    path = tmp_path / "history.csv"
    collector.write_history(path, b"", first, today)
    monkeypatch.setattr(collector, "_BACKFILL_BUDGET", 500)
    resumed = collector.collect(api, today, first, 1, False)
    assert_that(resumed["next_backfill"]).is_none()
    collector.write_history(path, path.read_bytes(), resumed, today)
    rows = list(csv.DictReader(path.read_text().splitlines()))
    assert_that([row["start"] for row in rows]).is_equal_to(
        ["2026-09-04", "2026-09-06", "2026-09-07", "2026-09-08"],
    )
    assert_that(rows[0]["end"]).is_equal_to("2026-09-06")
    collector.write_history(path, path.read_bytes(), {"windows": []}, date(2027, 9, 8))
    assert_that(path.read_text()).contains("2026-09-04", "2026-09-08").does_not_contain(
        "2026-09-07",
    )


@pytest.mark.parametrize(
    "route",
    ["runs", "runs/33956917523/jobs", "jobs/101295953301/logs"],
)
def test_api_failure_is_not_an_empty_report(
    responses: dict[str, Any],
    route: str,
) -> None:
    """A forbidden request must not publish zero failures or clear history."""
    responses[route] = b"HTTP 403"
    with pytest.raises(RuntimeError) as error:
        collector.collect(Actions("org/repo"), date(2026, 9, 6), {}, 1, False)
    assert_that(str(error.value)).contains(route)


def test_daily_workflow_contract() -> None:
    """Restrict the collector to read-only Actions access and pinned actions."""
    path = Path(__file__).resolve().parents[3] / ".github/workflows/ci-metrics.yml"
    workflow = yaml.safe_load(path.read_text())
    assert_that(workflow["on"]).contains_only("schedule", "workflow_dispatch")
    assert_that(workflow["permissions"]).is_equal_to({"actions": "read"})
    steps = workflow["jobs"]["collect"]["steps"]
    assert_that(steps[0]["with"]["egress-policy"]).is_equal_to("block")
    assert_that(set(steps[0]["with"]["allowed-endpoints"].split())).is_equal_to(
        {
            "api.github.com:443",
            "github.com:443",
            "codeload.github.com:443",
            "objects.githubusercontent.com:443",
            "pipelines.actions.githubusercontent.com:443",
            "results-receiver.actions.githubusercontent.com:443",
            "*.blob.core.windows.net:443",
        },
    )
    for step in steps:
        if "uses" in step:
            assert_that(step["uses"]).matches(r"^.+@[0-9a-f]{40}$")
    assert_that(steps[-1]["with"]["retention-days"]).is_equal_to(90)


def test_gap_and_workflow_identity(responses: dict[str, Any], tmp_path: Path) -> None:
    """Catch up a missed schedule without merging workflows sharing a label."""
    responses["runs"] = {
        "total_count": 2,
        "workflow_runs": [
            dict(_RUN, name="=test|name"),
            dict(_RUN, id=1, workflow_id=2, name="=test|name", conclusion="success"),
        ],
    }
    today = date(2026, 9, 10)
    previous = {"windows": [{"end": "2026-09-08"}]}
    report = collector.collect(Actions("org/repo"), today, previous, 1, False)
    assert_that(report["windows"][1]["start"]).is_equal_to("2026-09-08")
    path = tmp_path / "history.csv"
    collector.write_history(path, b"", report, today)
    rows = list(csv.DictReader(path.read_text().splitlines()))
    assert_that(rows).is_length(4)
    assert_that({row["workflow_id"] for row in rows}).is_equal_to({"2", "282334033"})
    assert_that(rows[0]["workflow"]).is_equal_to("'=test|name")
    assert_that(collector.markdown(report)).contains("=test&#124;name")


def test_requested_lookback_and_empty_samples(responses: dict[str, Any]) -> None:
    """An explicit repeat dispatch covers each requested day exactly once."""
    responses["runs"] = {"total_count": 0, "workflow_runs": []}
    report = collector.collect(
        Actions("org/repo"),
        date(2026, 12, 15),
        {"baseline_collected": True},
        3,
        True,
    )
    assert_that(sorted(item["start"] for item in report["windows"])).is_equal_to(
        ["2026-12-12", "2026-12-13", "2026-12-14"],
    )
    assert_that(report["windows"][0]["workflows"]).is_empty()


def test_scheduled_branch_fallback() -> None:
    """Cron runs can lack repository metadata and run on the default ref."""
    path = Path(__file__).resolve().parents[3] / ".github/workflows/ci-metrics.yml"
    steps = yaml.safe_load(path.read_text())["jobs"]["collect"]["steps"]
    env = next(step["env"] for step in steps if "run" in step)
    assert_that(env["DEFAULT_BRANCH"]).is_equal_to(
        "${{ github.event.repository.default_branch || github.ref_name }}",
    )


def test_empty_branch_stops_before_history(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    responses: dict[str, Any],
) -> None:
    """No branch means no API requests and no replacement CSV."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["collect_ci_metrics"])
    monkeypatch.setenv("GITHUB_REPOSITORY", "org/repo")
    monkeypatch.setenv("DEFAULT_BRANCH", "")
    responses.clear()
    with pytest.raises(SystemExit) as error:
        collector.main()
    assert_that(error.value.code).is_equal_to(2)
    assert_that((tmp_path / "ci-metrics").exists()).is_false()


def test_long_backfill_does_not_duplicate_baseline(responses: dict[str, Any]) -> None:
    """A long lookback keeps Sep 4 and 5 together in the single baseline."""
    report = collector.collect(Actions("org/repo"), date(2026, 9, 9), {}, 14, True)
    assert_that(sorted((w["start"], w["end"]) for w in report["windows"])).is_equal_to(
        [
            ("2026-09-04", "2026-09-06"),
            ("2026-09-06", "2026-09-07"),
            ("2026-09-07", "2026-09-08"),
            ("2026-09-08", "2026-09-09"),
        ],
    )


@pytest.mark.parametrize(
    ("conclusion", "log"),
    [
        ("cancelled", b"The runner has received a shutdown signal. exit 143"),
        ("failure", b"exit 1430"),
        ("failure", b"preexit 143"),
        ("failure", b"exit code: 143x"),
    ],
)
def test_shutdown_false_positives(
    responses: dict[str, Any],
    conclusion: str,
    log: bytes,
) -> None:
    """Ignore cancelled siblings and partial exit codes in a failed run."""
    responses["runs/33956917523/jobs"]["jobs"] = [
        dict(_JOB, name="Build", conclusion=conclusion),
    ]
    responses["jobs/101295953301/logs"] = log
    row = summarize(Actions("org/repo"), [_RUN])[0]
    assert_that(row["shutdown_kills"]).is_zero()


@pytest.mark.parametrize(
    ("status", "header", "message", "delays"),
    [
        (503, b"", b"Unavailable", [1, 2]),
        (403, b"Retry-After: 7\r\n", b"secondary rate limit", [7, 7]),
        (403, b"", b"You have exceeded a secondary rate limit", [60, 120]),
        (429, b"retry-after: 15\r\n", b"Too many requests", [15, 15]),
    ],
)
def test_transient_api_recovery(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    header: bytes,
    message: bytes,
    delays: list[int],
) -> None:
    """Charge retries to the budget and preserve binary payloads after headers."""
    api = Actions("org/repo")
    pauses: list[float] = []
    data = b"PK\x03\x04\r\n\r\n\x00\xff"

    def request(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        if api.calls < 3:
            response = (
                f"HTTP/2.0 {status} Error\n".encode()
                + header
                + b"X-Test: ok\r\n\r\n"
                + message
            )
            return subprocess.CompletedProcess(args, 1, response, b"gh: request failed")
        output = (
            b"HTTP/2.0 200 OK\nX-Test: ok\r\n\r\n" + data
            if "--include" in args
            else data
        )
        return subprocess.CompletedProcess(args, 0, output, b"")

    monkeypatch.setattr(subprocess, "run", request)
    monkeypatch.setattr(time, "sleep", pauses.append)
    assert_that(api.get("artifacts/1/zip")).is_equal_to(data)
    assert_that(pauses).is_equal_to(delays)
    assert_that(api.calls).is_equal_to(3)


def test_api_retry_exhaustion(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop after three attempts without exposing the failed response body."""
    api = Actions("org/repo")
    pauses: list[float] = []

    def unavailable(
        args: list[str],
        **_kwargs: Any,
    ) -> subprocess.CompletedProcess[bytes]:
        if api.calls > 3:
            pytest.fail("retry limit exceeded")
        response = b"HTTP/2.0 502 Bad Gateway\nX-Test: ok\r\n\r\nprivate log data"
        return subprocess.CompletedProcess(args, 1, response, b"gh: HTTP 502")

    monkeypatch.setattr(subprocess, "run", unavailable)
    monkeypatch.setattr(time, "sleep", pauses.append)
    with pytest.raises(RuntimeError) as error:
        api.get("runs")
    assert_that(str(error.value)).contains("502", "runs").does_not_contain(
        "private log data",
    )
    assert_that(pauses).is_equal_to([1, 2])
    assert_that(api.calls).is_equal_to(3)


def _escape_refusing_gh(
    args: list[str],
    **_kwargs: Any,
) -> subprocess.CompletedProcess[bytes]:
    """Mimic gh 2.107: drop a body holding ESC unless explicitly allowed."""
    escape = chr(27)
    body = f"{escape}[36;1mexit code 143{escape}[0m\n".encode()
    headers = b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\r\n"
    if "--allow-escape-sequences" in args:
        return subprocess.CompletedProcess(args, 0, headers + body, b"")
    refusal = b"the response contains terminal escape sequences"
    return subprocess.CompletedProcess(args, 1, headers, refusal)


def test_job_log_with_ansi_colours_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """Coloured job logs reach the signature scan instead of crashing the report."""
    monkeypatch.setattr(subprocess, "run", _escape_refusing_gh)
    monkeypatch.setattr(time, "sleep", lambda _seconds: pytest.fail("no retry"))
    api = Actions("org/repo")
    assert_that(api.log(152216210559)).contains("exit code 143")
    assert_that(api.calls).is_equal_to(1)


def _broken_transfer(
    args: list[str],
    **_kwargs: Any,
) -> subprocess.CompletedProcess[bytes]:
    """GitHub sent 200, but gh lost the body mid-transfer and exited 1."""
    headers = b"HTTP/1.1 200 OK\r\nContent-Type: application/zip\r\n\r\n"
    return subprocess.CompletedProcess(args, 1, headers + b"PK\x03", b"gh: EOF")


def test_gh_failure_after_success_status(monkeypatch: pytest.MonkeyPatch) -> None:
    """After retries an unreadable job log is skipped; required data still raises."""
    pauses: list[float] = []
    monkeypatch.setattr(subprocess, "run", _broken_transfer)
    monkeypatch.setattr(time, "sleep", pauses.append)
    api = Actions("org/repo")
    assert_that(api.log(1)).is_empty()
    assert_that(api.calls).is_equal_to(3)
    with pytest.raises(RuntimeError) as error:
        api.get("runs")
    assert_that(str(error.value)).contains("runs")
    assert_that(str(error.value)).contains("HTTP 200")
    assert_that(str(error.value)).contains("gh exit 1")
    assert_that(api.calls).is_equal_to(6)
    assert_that(pauses).is_equal_to([1, 2, 1, 2])


def test_transfer_blip_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    """One broken transfer must not record a log as permanently missing."""
    pauses: list[float] = []
    api = Actions("org/repo")

    def flaky(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        if api.calls == 1:
            return _broken_transfer(args, **kwargs)
        headers = b"HTTP/1.1 200 OK\r\n\r\n"
        return subprocess.CompletedProcess(args, 0, headers + b"exit code 143", b"")

    monkeypatch.setattr(subprocess, "run", flaky)
    monkeypatch.setattr(time, "sleep", pauses.append)
    assert_that(api.log(7)).is_equal_to("exit code 143")
    assert_that(api.calls).is_equal_to(2)
    assert_that(pauses).is_equal_to([1])


def test_broken_timing_zip_keeps_its_notice(
    responses: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The optional timing zip still raises, so the report says it was skipped."""
    responses["artifacts"] = {
        "total_count": 1,
        "artifacts": [
            {
                "id": 3,
                "workflow_run": {"id": _RUN["id"]},
                "expired": False,
                "size_in_bytes": 1000,
                "created_at": _RUN["updated_at"],
            },
        ],
    }
    fixture = subprocess.run

    def request(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        if args[2].endswith("artifacts/3/zip"):
            return _broken_transfer(args, **kwargs)
        return fixture(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", request)
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
    summary = collector.lint_summary(Actions("org/repo"), {33956917523}, _START)
    assert_that(summary).is_none()
    assert_that(capsys.readouterr().out).contains(
        "Skipping unavailable lint-timings artifact",
    )


@pytest.mark.parametrize("stop", ["budget", "remaining", "primary"])
def test_baseline_resumes_inside_failed_run(
    stop: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fresh process completes the baseline without rereading pages or logs."""
    today = date(2026, 9, 7)
    requested: list[str] = []
    baseline = {"total_count": 1, "workflow_runs": [_RUN]}
    jobs = {"total_count": 2, "jobs": [dict(_JOB, id=1), dict(_JOB, id=2)]}

    def request(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        url = urlsplit(args[2])
        path = url.path.removeprefix("repos/org/repo/actions/")
        if path == "runs" and parse_qs(url.query)["created"][0].startswith(
            "2026-09-06",
        ):
            payload = b'{"total_count":0,"workflow_runs":[]}'
        else:
            requested.append(path)
            payload = {
                "runs": json.dumps(baseline).encode(),
                "runs/33956917523/jobs": json.dumps(jobs).encode(),
                "jobs/1/logs": b"Unable to download artifact",
                "jobs/2/logs": b"API rate limit exceeded for installation",
            }[path]
        if stop == "primary" and path == "jobs/2/logs" and requested.count(path) == 1:
            raw = b"HTTP/2.0 403 Forbidden\nX-RateLimit-Remaining: 0\r\n\r\n{}"
            return subprocess.CompletedProcess(args, 1, raw, b"")
        remaining = 1 if stop == "remaining" and path == "jobs/1/logs" else 900
        headers = f"HTTP/2.0 200 OK\nX-RateLimit-Remaining: {remaining}\r\n\r\n"
        return subprocess.CompletedProcess(args, 0, headers.encode() + payload, b"")

    monkeypatch.setattr(subprocess, "run", request)
    if stop == "budget":
        monkeypatch.setattr(collector, "_BACKFILL_BUDGET", 4)
    partial = collector.collect(Actions("org/repo"), today, {}, 1, True)
    assert_that(partial["baseline_collected"]).is_false()
    assert_that(partial["windows"]).is_length(1)
    saved = json.dumps(partial)
    assert_that(saved).does_not_contain("Unable to download artifact")
    if stop != "primary":
        assert_that(requested).does_not_contain("jobs/2/logs")
    final = collector.collect(Actions("org/repo"), today, json.loads(saved), 1, False)
    assert_that(final["baseline_collected"]).is_true()
    row = final["windows"][1]["workflows"][0]
    assert_that(row["artifact_failures"]).is_equal_to(1)
    assert_that(row["installation_403s"]).is_equal_to(1)
    assert_that(row["shutdown_kills"]).is_equal_to(2)
    assert_that(requested.count("runs")).is_equal_to(1)
    assert_that(requested.count("runs/33956917523/jobs")).is_equal_to(1)
    assert_that(requested.count("jobs/1/logs")).is_equal_to(1)


@pytest.mark.parametrize(
    ("route", "error"),
    [
        ("artifacts", RuntimeError("unavailable")),
        ("artifacts/3/zip", subprocess.TimeoutExpired("gh", 90)),
        ("artifacts/3/zip", OSError("unavailable")),
    ],
)
def test_optional_timing_outage_preserves_publication(
    route: str,
    error: Exception,
    responses: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An unavailable artifact endpoint must not prevent daily history publication."""
    responses["artifacts"] = {
        "total_count": 1,
        "artifacts": [
            {
                "id": 3,
                "workflow_run": {"id": _RUN["id"]},
                "expired": False,
                "size_in_bytes": 1000,
                "created_at": "2099-01-01T00:00:00Z",
            },
        ],
    }
    get = Actions.get

    def unavailable(api: Actions, path: str, **kwargs: Any) -> bytes:
        if path.split("?")[0] == route:
            raise error
        return get(api, path, **kwargs)

    monkeypatch.setattr(Actions, "get", unavailable)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["collect_ci_metrics"])
    monkeypatch.setenv("GITHUB_REPOSITORY", "org/repo")
    monkeypatch.setenv("DEFAULT_BRANCH", "main")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    collector.main()
    output = tmp_path / "ci-metrics"
    report = json.loads((output / "metrics.json").read_text())
    assert_that(report["windows"][0]).does_not_contain_key("lint_timings")
    assert_that((output / "history.csv").read_text()).contains("CI - Docker,1,1,0")
    assert_that(capsys.readouterr().out).contains("::notice::", "lint-timings")


@pytest.mark.parametrize("status", ["queued", "in_progress"])
def test_provisional_day_replaced_after_completion(
    responses: dict[str, Any],
    status: str,
    tmp_path: Path,
) -> None:
    """Refresh unfinished runs until their final verdict and duration reach CSV."""
    responses["runs"]["workflow_runs"] = [dict(_RUN, status=status, conclusion=None)]
    today = date(2026, 9, 10)
    path = tmp_path / "history.csv"
    first = collector.collect(Actions("org/repo"), today, {}, 1, False)
    collector.write_history(path, b"", first, today)
    responses["runs"]["workflow_runs"] = [_RUN]
    tomorrow = today + timedelta(days=1)
    final = collector.collect(Actions("org/repo"), tomorrow, first, 1, False)
    collector.write_history(path, path.read_bytes(), final, tomorrow)
    rows = list(csv.DictReader(path.read_text().splitlines()))
    assert_that(rows).is_length(2)
    assert_that(rows[0]["start"]).is_equal_to("2026-09-09")
    assert_that(rows[0]["failures"]).is_equal_to("1")
    assert_that(rows[0]["duration_median_s"]).is_equal_to("2623.0")
    assert_that(final["unfinished_days"]).is_empty()


@pytest.mark.parametrize("first_dispatch", [False, True])
def test_expired_cursor_starts_at_cutoff(
    first_dispatch: bool,
    responses: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Resuming a stale backfill must spend no requests on expired days."""
    previous = {"baseline_collected": True, "next_backfill": "2026-09-06"}
    monkeypatch.setattr(collector, "_BACKFILL_BUDGET", 10 if first_dispatch else 7)
    report = collector.collect(
        Actions("org/repo"),
        date(2027, 12, 1),
        {} if first_dispatch else previous,
        1,
        first_dispatch,
    )
    assert_that(report["windows"][-1]["start"]).is_equal_to("2026-12-01")
    assert_that(report["next_backfill"]).is_equal_to("2026-12-02")


def test_only_exact_baseline_survives_csv_retention(tmp_path: Path) -> None:
    """Apply the same rolling cutoff to restored and incoming windows."""
    path = tmp_path / "history.csv"
    report = {
        "windows": [
            {
                "start": "2026-09-04",
                "end": "2026-09-06",
                "workflows": [{"workflow": "baseline"}],
            },
            {
                "start": "2026-09-06",
                "end": "2026-09-07",
                "workflows": [{"workflow": "stale"}],
            },
            {
                "start": "2026-12-01",
                "end": "2026-12-02",
                "workflows": [{"workflow": "current"}],
            },
        ],
    }
    previous = b"start,end,workflow\n2026-09-04,2026-09-05,overlap\n"
    collector.write_history(path, previous, report, date(2027, 12, 1))
    rows = list(csv.DictReader(path.read_text().splitlines()))
    assert_that([row["workflow"] for row in rows]).is_equal_to(["baseline", "current"])


@pytest.mark.parametrize("status", ["queued", "in_progress"])
def test_unfinished_baseline_refreshed_before_marking_complete(
    responses: dict[str, Any],
    status: str,
    tmp_path: Path,
) -> None:
    """Recollect an unfinished baseline fresh on the next run instead of sealing it."""
    responses["runs"]["workflow_runs"] = [dict(_RUN, status=status, conclusion=None)]
    today = date(2026, 9, 10)
    path = tmp_path / "history.csv"
    first = collector.collect(Actions("org/repo"), today, {}, 1, True)
    collector.write_history(path, b"", first, today)
    assert_that(first["baseline_collected"]).is_false()
    assert_that(first["baseline_checkpoint"]).is_equal_to({})
    assert_that(first["unfinished_days"]).does_not_contain("2026-09-04")
    responses["runs"]["workflow_runs"] = [_RUN]
    tomorrow = today + timedelta(days=1)
    final = collector.collect(Actions("org/repo"), tomorrow, first, 1, False)
    collector.write_history(path, path.read_bytes(), final, tomorrow)
    assert_that(final["baseline_collected"]).is_true()
    assert_that(final["baseline_checkpoint"]).is_none()
    baseline_rows = [
        row
        for row in csv.DictReader(path.read_text().splitlines())
        if (row["start"], row["end"]) == ("2026-09-04", "2026-09-06")
    ]
    assert_that(baseline_rows).is_length(1)
    assert_that(baseline_rows[0]["failures"]).is_equal_to("1")
    assert_that(baseline_rows[0]["duration_median_s"]).is_equal_to("2623.0")
