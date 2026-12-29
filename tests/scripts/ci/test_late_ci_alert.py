# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
"""Exercise the independent release alert without a network or a publisher."""

from __future__ import annotations

import io
import json
import subprocess  # nosec B404 - construct a fake CLI result only
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from assertpy import assert_that

from tests.module_helpers import load_fresh_module

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts/ci/release-gate/late_ci_alert.py"
REPO = "lgtm-hq/py-lintro"
TAG = "v0.195.0"
RELEASE = json.loads(
    (ROOT / "tests/fixtures/release-ci-gate/history.json").read_text(),
)[TAG]
SHA = RELEASE["commit"]
FILES = {"lintro-0.195.0.tar.gz": "a" * 64, "lintro-0.195.0-py3-none-any.whl": "b" * 64}
with pytest.MonkeyPatch.context() as _patch:
    MODULE = load_fresh_module(_patch, path=SCRIPT, name="late_ci_alert")


@pytest.fixture
def replay(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """Prepare a failed second attempt on a release with a verified manifest.

    Args:
        monkeypatch: Replace network calls and workflow environment.
        tmp_path: Temporary event and summary location.

    Returns:
        Mutable API and event fixtures.
    """
    publish = {
        "event": "push",
        "status": "in_progress",
        "path": ".github/workflows/publish-pypi-on-tag.yml",
        "head_sha": SHA,
        "head_branch": TAG,
        "repository": {"full_name": REPO},
        "head_repository": {"full_name": REPO},
        "id": 1234,
    }
    manifest = {
        "schema": 1,
        "run_id": "1234",
        "tag": TAG,
        "files": {name: {"sha256": digest} for name, digest in FILES.items()},
    }
    data: dict[str, Any] = {
        "manifest": manifest,
        "publish": publish,
        "runs": [publish],
        "jobs": [
            {"name": "Upload to PyPI", "status": "completed", "conclusion": "skipped"},
        ],
        "output": tmp_path / "output",
        "expired": False,
        "files": dict(FILES),
        "tag_sha": SHA,
        "event": tmp_path / "event.json",
        "summary": tmp_path / "summary.md",
    }

    def fetch(endpoint: str) -> Any:
        """Read only the expected workflow, tag and manifest endpoints."""
        path = endpoint.removeprefix(f"repos/{REPO}/")
        jobs_url = "actions/runs/1234/jobs?filter=all&per_page=100"
        if path in {jobs_url, jobs_url + "&page=2"}:
            start = 0 if path == jobs_url else 100
            return {
                "total_count": data.get("total", len(data["jobs"])),
                "jobs": [
                    {"id": index + 1, **job} for index, job in enumerate(data["jobs"])
                ][start : start + 100],
            }
        if path == f"git/ref/tags/{TAG}":
            return {"object": {"type": "commit", "sha": data["tag_sha"]}}
        if path == "actions/runs/1234/artifacts?name=release-manifest&per_page=100":
            current = {
                "name": "release-manifest",
                "id": 56,
                "expired": False,
                "size_in_bytes": 512,
                "workflow_run": {"id": 1234},
            }
            artifacts = [current]
            if data.get("duplicate_manifest"):
                artifacts.append(current)
            if data["expired"]:
                artifacts.insert(0, {**current, "expired": True, "id": 55})
            return {
                "total_count": data.get("count", len(artifacts)),
                "artifacts": artifacts,
            }
        if path == "actions/runs/1233/artifacts?name=release-manifest&per_page=100":
            return {"total_count": 0, "artifacts": []}
        if (
            path
            == f"actions/workflows/publish-pypi-on-tag.yml/runs?head_sha={SHA}&per_page=100"
        ):
            if data.get("outages"):
                data["outages"] -= 1
                raise RuntimeError("untrusted response")
            return {
                "workflow_runs": data["runs"],
                "total_count": data.get("runs_count", len(data["runs"])),
            }
        run = data["latest"]
        if path == f"actions/runs/{run['id']}":
            return run
        if path.startswith(f"actions/workflows/{Path(run['path']).name}/runs?"):
            rows = data.get("ci_runs", [data.get("listing", run)])
            return {"workflow_runs": rows, "total_count": len(rows)}
        raise AssertionError(endpoint)

    def download(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        """Serve the matching artifact as a zip stream."""
        assert_that(args).is_equal_to(
            ["gh", "api", f"repos/{REPO}/actions/artifacts/56/zip"],
        )
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("release-manifest.json", json.dumps(manifest))
        return subprocess.CompletedProcess(args, 0, stdout=stream.getvalue())

    monkeypatch.setattr(MODULE.time, "sleep", lambda seconds: None)
    monkeypatch.setenv("GITHUB_RUN_ID", "8910")
    monkeypatch.setenv("GITHUB_OUTPUT", str(data["output"]))
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(data["event"]))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(data["summary"]))
    monkeypatch.setattr(MODULE.gate, "api_reader", lambda **kw: fetch)
    monkeypatch.setattr(MODULE.pypi, "published_files", lambda version: data["files"])
    monkeypatch.setattr(MODULE.subprocess, "run", download)
    return data


def _fail(data: dict[str, Any], workflow: str = "CI - Tests") -> None:
    """Replay the recorded main run with a new failing attempt.

    Args:
        data: Fixture backing the API reader and event file.
        workflow: The main push workflow to replay.
    """
    recorded = next(run for run in RELEASE["runs"] if run["name"] == workflow)
    run = {
        **recorded,
        "run_number": 10,
        "run_attempt": 2,
        "status": "completed",
        "conclusion": "failure",
    }
    data["latest"] = run
    data["event"].write_text(json.dumps({"workflow_run": run}))


@pytest.mark.parametrize("workflow", ["CI - Tests", "CI - Docker"])
def test_only_a_published_release_needs_an_alert(
    replay: dict[str, Any],
    workflow: str,
) -> None:
    """The same red attempt matters only once PyPI holds the verified files."""
    _fail(replay, workflow)
    replay["files"] = None
    MODULE.main()
    assert_that(replay["output"].exists()).is_false()
    assert_that(replay["summary"].exists()).is_false()
    replay["files"] = FILES
    MODULE.main()
    (line,) = replay["output"].read_text().splitlines()
    assert_that(json.loads(line.removeprefix("notice="))).is_equal_to(
        replay["summary"].read_text().strip(),
    )
    assert_that(replay["summary"].read_text()).contains(
        workflow,
        TAG,
        SHA,
        "attempt 2",
        replay["latest"]["html_url"] + "/attempts/2",
        "/actions/runs/1234",
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("event", "pull_request"),
        ("head_branch", "feature"),
        ("path", ".github/workflows/other.yml"),
        ("head_repository", {"full_name": "other/repo"}),
    ],
)
def test_unrelated_event_is_ignored(
    replay: dict[str, Any],
    field: str,
    value: object,
) -> None:
    """Neither an untrusted source nor a matching display name can trigger an alert."""
    _fail(replay)
    event = {**replay["latest"], field: value}
    replay["event"].write_text(json.dumps({"workflow_run": event}))
    MODULE.main()
    assert_that(replay["output"].exists()).is_false()


@pytest.mark.parametrize(
    "change",
    [
        {"head_sha": "f" * 40},
        {"path": ".github/workflows/other.yml"},
        {"head_repository": {"full_name": "other/repo"}},
        {"head_branch": "main"},
        {"event": "pull_request"},
    ],
)
def test_foreign_publish_is_ignored(
    replay: dict[str, Any],
    change: dict[str, Any],
) -> None:
    """A red main push must match an actual release on that commit."""
    _fail(replay)
    replay["publish"].update(change)
    MODULE.main()
    assert_that(replay["output"].exists()).is_false()
    assert_that(replay["summary"].exists()).is_false()


def test_a_newer_success_supersedes_the_notification(replay: dict[str, Any]) -> None:
    """A delayed event cannot announce a failure already superseded by green."""
    _fail(replay)
    replay["latest"].update(run_attempt=3, conclusion="success")
    MODULE.main()
    assert_that(replay["output"].exists()).is_false()
    assert_that(replay["summary"].exists()).is_false()


@pytest.mark.parametrize(
    "change",
    ["moved", "partial", "digest", "foreign", "unreadable"],
)
def test_inconclusive_is_not_a_verified_release(
    replay: dict[str, Any],
    change: str,
) -> None:
    """Keep unknown release state visible without claiming a verified match."""
    _fail(replay)
    if change == "moved":
        replay["tag_sha"] = "e" * 40
    elif change == "partial":
        replay["files"].popitem()
    elif change == "digest":
        replay["files"]["lintro-0.195.0.tar.gz"] = "d" * 64
    elif change == "foreign":
        replay["manifest"]["run_id"] = "77"
    else:
        del replay["manifest"]["files"]
    MODULE.main()
    assert_that(replay["summary"].read_text()).contains(
        "Could not verify",
        TAG,
        SHA,
        "/actions/runs/1234",
    ).does_not_contain("did not pass for published")


@pytest.mark.parametrize("conclusion", ["success", None])
def test_cached_absence_never_clears_a_possible_upload(
    replay: dict[str, Any],
    conclusion: str | None,
) -> None:
    """A missing PyPI version during or after upload is inconclusive."""
    _fail(replay)
    job = {
        "name": "Upload to PyPI",
        "status": "completed" if conclusion else "in_progress",
        "conclusion": conclusion,
        "steps": (
            [{"name": "Upload to PyPI", "status": "in_progress", "conclusion": None}]
            if not conclusion
            else []
        ),
    }
    replay.update(
        files=None,
        jobs=[job, {"name": "Upload to PyPI", "status": "waiting", "conclusion": None}],
    )
    MODULE.main()
    assert_that(replay["summary"].read_text()).contains(
        "Could not verify",
        TAG,
        SHA,
        "/actions/runs/1234",
    )


def test_a_manual_publish_survives_other_incomplete_attempts(
    replay: dict[str, Any],
) -> None:
    """A missing manifest and an expired artifact cannot hide a valid retry."""
    _fail(replay)
    replay["runs"].insert(0, {**replay["publish"], "id": 1233})
    replay["publish"]["event"] = "workflow_dispatch"
    replay["expired"] = True
    MODULE.main()
    assert_that(replay["summary"].read_text()).contains(
        "did not pass for published",
        "/actions/runs/1234",
    ).does_not_contain("Could not verify").does_not_contain("/actions/runs/1233")


@pytest.mark.parametrize("attempt", [2, 3])
def test_pending_snapshot_must_be_newer_to_supersede_the_event(
    replay: dict[str, Any],
    attempt: int,
) -> None:
    """Only a genuinely newer attempt can make the notification stale."""
    _fail(replay)
    replay["latest"].update(run_attempt=attempt, status="in_progress", conclusion=None)
    MODULE.main()
    assert_that(replay["output"].exists()).is_equal_to(attempt == 2)
    assert_that(replay["summary"].exists()).is_equal_to(attempt == 2)


def test_alert_is_read_only_and_independent() -> None:
    """The observer cannot retry a publish or check out the failed commit."""
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/release-ci-alert.yml").read_text(),
    )
    assert_that(workflow["on"]["workflow_run"]).is_equal_to(
        {
            "workflows": ["CI - Tests", "CI - Docker"],
            "branches": ["main"],
            "types": ["completed"],
        },
    )
    job = workflow["jobs"]["check-release"]
    assert_that(job["permissions"]).is_equal_to({"actions": "read", "contents": "read"})
    assert_that(job["if"]).contains(
        "github.event.workflow_run.event == 'push'",
        "github.event.workflow_run.head_repository.full_name == github.repository",
    )
    assert_that(job["steps"][-1]).does_not_contain_key("continue-on-error")
    assert_that(job["if"]).contains("github.event.workflow_run.conclusion != 'success'")
    notify = workflow["jobs"]["notify"]
    assert_that(notify["concurrency"]).is_equal_to(
        {
            "group": "release-ci-alert-${{ github.event.workflow_run.name }}",
            "queue": "max",
            "cancel-in-progress": False,
        },
    )
    assert_that(notify["steps"][-1]["env"]["WORKFLOW"]).is_equal_to(
        "${{ github.event.workflow_run.name }}",
    )
    assert_that(notify["permissions"]).is_equal_to({"issues": "write"})
    assert_that(notify["steps"][0]["with"]["egress-policy"]).is_equal_to("block")
    assert_that(notify["timeout-minutes"]).is_equal_to(5)
    assert_that(job["timeout-minutes"]).is_equal_to(5)
    assert_that(notify["needs"]).is_equal_to("check-release")
    assert_that(notify["if"]).is_equal_to("needs.check-release.outputs.notice != ''")
    assert_that(notify["steps"][-1]["env"]["NOTICE"]).contains(
        "fromJSON(needs.check-release.outputs.notice)",
    )
    assert_that(notify["steps"][-1]["run"]).does_not_contain("${{")
    checkout = next(
        step
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/checkout@")
    )
    assert_that(checkout["with"]).does_not_contain_key("ref")
    assert_that(checkout["with"]["persist-credentials"]).is_false()


@pytest.mark.parametrize(
    "status",
    ["building", "queued", "waiting", "pending", "requested"],
)
def test_before_upload_stays_quiet(replay: dict[str, Any], status: str) -> None:
    """The gate can still be building or awaiting approval when CI fails."""
    _fail(replay)
    jobs: list[dict[str, Any]] = [{"name": "Release gate", "status": "in_progress"}]
    if status != "building":
        jobs.append({"name": "Upload to PyPI", "status": status, "conclusion": None})
    replay.update(files=None, jobs=jobs)
    MODULE.main()
    assert_that(replay["output"].exists()).is_false()
    assert_that(replay["summary"].exists()).is_false()


@pytest.mark.parametrize("outcome", ["skipped", "success", "truncated", "overlap"])
def test_publish_retry_reads_every_page(replay: dict[str, Any], outcome: str) -> None:
    """A two-attempt release can have 112 jobs, including two upload jobs."""
    _fail(replay)
    jobs: list[dict[str, Any]] = [
        {"id": number, "name": "Build"} for number in range(1, 113)
    ]
    for index in (51, 107):
        jobs[index].update(
            name="Upload to PyPI",
            status="completed",
            conclusion="skipped",
        )
    if outcome == "success":
        jobs[107]["conclusion"] = "success"
    elif outcome == "truncated":
        jobs.pop()
    elif outcome == "overlap":
        jobs[107] = jobs[0]
    replay.update(files=None, jobs=jobs, total=112)
    MODULE.main()
    if outcome == "skipped":
        assert_that(replay["output"].exists()).is_false()
    else:
        expected = (
            "cached after upload"
            if outcome == "success"
            else "incomplete upload history"
        )
        assert_that(replay["output"].read_text()).contains(expected)


@pytest.mark.parametrize(
    "status,conclusion,started,expected",
    [
        ("pending", None, None, False),
        ("queued", None, None, False),
        ("completed", "skipped", "2026-12-29T06:00:00Z", False),
        ("in_progress", None, "2026-12-29T06:00:00Z", True),
        ("completed", "success", "2026-12-29T06:00:00Z", True),
        ("completed", "failure", "2026-12-29T06:00:00Z", True),
    ],
)
@pytest.mark.parametrize("unavailable", [False, True])
def test_running_job_is_not_proof_of_upload(
    replay: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    conclusion: str | None,
    started: str | None,
    expected: bool,
    unavailable: bool,
) -> None:
    """Only the transfer step can provide evidence of an unfinished write."""
    _fail(replay)
    if unavailable:

        def offline(version: str) -> None:
            """Simulate PyPI being unavailable while the job runs."""
            raise MODULE.pypi.UnreadableError("untrusted response")

        monkeypatch.setattr(MODULE.pypi, "published_files", offline)
    transfer = {
        "name": "Upload to PyPI",
        "status": status,
        "conclusion": conclusion,
        "started_at": started,
    }
    replay.update(
        files=None,
        jobs=[
            {
                "name": "Upload to PyPI",
                "status": "in_progress",
                "conclusion": None,
                "steps": [
                    {"name": "Prepare PyPI upload", "conclusion": "success"},
                    transfer,
                ],
            },
        ],
    )
    MODULE.main()
    assert_that(replay["output"].exists()).is_equal_to(expected)


@pytest.mark.parametrize(
    "missing",
    [
        "jobs",
        "boolean-id",
        "manifest",
        "duplicate-manifest",
        "publish",
        "duplicate",
        "stale",
        "overlap",
        "malformed",
    ],
)
def test_incomplete_history_has_a_linked_diagnostic(
    replay: dict[str, Any],
    missing: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Partial data cannot silently clear an alert or confirm a release."""
    _fail(replay)
    if missing == "jobs":
        replay.update(files=None, total=2)
    elif missing == "boolean-id":
        replay["files"] = None
        replay["jobs"][0]["id"] = True
    elif missing == "overlap":
        run = replay["latest"]
        replay["ci_runs"] = [run, {**run, "run_attempt": 3}]
    elif missing == "duplicate-manifest":
        replay["duplicate_manifest"] = True
    elif missing == "manifest":
        replay["count"] = 2
    elif missing == "publish":
        replay["runs_count"] = 2
    elif missing == "duplicate":
        replay["runs"].append(replay["publish"])
    elif missing == "stale":
        replay["listing"] = {**replay["latest"], "run_attempt": 1}
    else:

        def malformed(version: str) -> None:
            """Simulate a malformed PyPI entry."""
            raise AttributeError("untrusted response")

        replay["jobs"][0]["conclusion"] = "success"
        monkeypatch.setattr(MODULE.pypi, "published_files", malformed)
    MODULE.main()
    if missing in {"publish", "duplicate"}:
        notice = replay["output"].read_text()
        assert_that(notice).contains(
            "incomplete publish history",
            f"CI - Tests did not pass for published {TAG}",
            SHA,
            "/attempts/2",
        )
        assert_that(notice.count("/actions/runs/1234")).is_equal_to(1)
        return
    assert_that(replay["output"].read_text()).contains(
        "Could not verify",
        TAG,
        SHA,
        "attempt 2",
        "/attempts/2",
    ).does_not_contain("did not pass for published").does_not_contain(
        "untrusted response",
    )


@pytest.mark.parametrize("visible", [True, False])
def test_incomplete_listing_before_upload_stays_local(
    replay: dict[str, Any],
    visible: bool,
) -> None:
    """A missing page alone cannot establish publication activity."""
    _fail(replay)
    replay.update(files=None, runs_count=2)
    if not visible:
        replay["runs"] = []
    MODULE.main()
    assert_that(replay["output"].exists()).is_false()
    assert_that(replay["summary"].read_text()).contains("incomplete publish history")


def _deliver(
    tmp_path: Path,
    *,
    workflow: str = "CI - Tests",
    run: int = 123,
    attempt: int = 2,
    issues: str = "[]",
    comments: str = "[]",
    error: int = 0,
) -> list[str]:
    """Run the workflow step with local paginated reads and capture every write.

    Args:
        tmp_path: Isolated receipt directory.
        workflow: The upstream CI workflow.
        run: Upstream run ID.
        attempt: Upstream attempt.
        issues: Issue pages or an unavailable lookup.
        comments: Comment pages or an unavailable lookup.
        error: Expected exit status.

    Returns:
        Arguments to the write, or an empty list for a quiet replay.
    """
    notify = yaml.safe_load(
        (ROOT / ".github/workflows/release-ci-alert.yml").read_text(),
    )["jobs"]["notify"]
    fake = r"""
    gh() {
      [[ "$1" == api ]] || return 5
      if [[ "$2" == --paginate ]]; then
        case "$3" in
          "repos/$GITHUB_REPOSITORY/issues?creator=github-actions%5Bbot%5D&state=all&per_page=100")
            pages=$ISSUES ;;
          "repos/$GITHUB_REPOSITORY/issues/42/comments?per_page=100")
            pages=$COMMENTS ;;
          *) return 6 ;;
        esac
        [[ "$pages" != unavailable ]] || return 7
        printf '%s\n' "$pages"
      else
        printf '%s\0' "$@" >> receipt
      fi
    }
    """
    receipt = tmp_path / "receipt"
    receipt.unlink(missing_ok=True)
    result = subprocess.run(  # nosec B603 B607 - static step with a local fake
        ["bash", "-c", fake + notify["steps"][-1]["run"]],
        cwd=tmp_path,
        env={
            "GITHUB_REPOSITORY": REPO,
            "NOTICE": f"Investigate {SHA}\n\nhttps://github.com/{REPO}/actions/runs/{run}/attempts/{attempt}",
            "WORKFLOW": workflow,
            "RUN": str(run),
            "ATTEMPT": str(attempt),
            "SINCE": "2026-12-29T07:30:00Z",
            "ISSUES": issues,
            "COMMENTS": comments,
        },
        check=False,
    )
    assert_that(result.returncode).is_equal_to(error)
    if error:
        assert_that(receipt.exists()).is_false()
    return receipt.read_text().split("\0")[:-1] if receipt.exists() else []


def _bot_post(args: list[str]) -> dict[str, Any]:
    """Build the API record from a captured GitHub write."""
    return {
        "user": {"login": "github-actions[bot]"},
        "updated_at": "2026-12-29T09:30:00Z",
        "body": next(
            arg.removeprefix("body=") for arg in args if arg.startswith("body=")
        ),
    }


def test_one_open_tracker_per_workflow(tmp_path: Path) -> None:
    """Different runs and attempts update the original issue, even if renamed."""
    path = f"repos/{REPO}/issues"
    created = _deliver(tmp_path)
    assert_that(created).contains(
        path,
        "labels[]=release",
        "labels[]=ci",
        "labels[]=automation",
    )
    issue = dict(
        _bot_post(created),
        number=42,
        title="Renamed",
        state="open",
        comments=0,
    )
    issue["updated_at"] = "2026-12-01T12:00:00Z"
    pages = "[]\n" + json.dumps([issue])
    assert_that(_deliver(tmp_path, issues=pages)).is_empty()
    other = _deliver(tmp_path, issues=pages, workflow="CI - Docker", run=124)
    assert_that(other).contains(
        path,
        "title=Investigate late release CI failure (CI - Docker)",
    )
    assert_that(_bot_post(other)["body"]).is_not_equal_to(issue["body"])
    for run, attempt in [(123, 3), (456, 1)]:
        update = _deliver(tmp_path, issues=pages, run=run, attempt=attempt)
        assert_that(update).contains(f"{path}/42/comments").does_not_contain(path)
        comment = _bot_post(update)
        assert_that(comment["body"]).contains(SHA, f"/runs/{run}/attempts/{attempt}")
        commented = json.dumps([{**issue, "comments": 1}])
        assert_that(
            _deliver(
                tmp_path,
                issues=commented,
                run=run,
                attempt=attempt,
                comments="[]\n" + json.dumps([comment]),
            ),
        ).is_empty()
        closed = json.dumps(
            [
                {
                    **issue,
                    "state": "closed",
                    "comments": 1,
                    "updated_at": comment["updated_at"],
                },
            ],
        )
        assert_that(
            _deliver(
                tmp_path,
                issues=closed,
                run=run,
                attempt=attempt,
                comments=json.dumps([comment]),
            ),
        ).is_empty()
        assert_that(_deliver(tmp_path, issues=closed, run=789)).contains(path)


def test_tracker_ignores_unrelated_records_and_fails_closed(tmp_path: Path) -> None:
    """A failed lookup cannot create a duplicate or silence a new failure."""
    created = _deliver(tmp_path)
    issue = dict(_bot_post(created), number=42, state="open", comments=1)
    human = {"login": "someone"}
    unrelated = [{**issue, "user": human}, {**issue, "pull_request": {}}]
    assert_that(_deliver(tmp_path, issues=json.dumps(unrelated))).is_equal_to(created)
    old = {**issue, "title": "Investigate release CI for run 123 attempt 2", "body": ""}
    assert_that(_deliver(tmp_path, issues=json.dumps([old]))).is_empty()
    _deliver(tmp_path, issues="unavailable", error=7)
    pages = json.dumps([issue])
    _deliver(tmp_path, issues=pages, comments="unavailable", run=456, error=7)
    quoted = json.dumps([{**_bot_post(_deliver(tmp_path, run=456)), "user": human}])
    assert_that(_deliver(tmp_path, issues=pages, run=456, comments=quoted)).contains(
        f"repos/{REPO}/issues/42/comments",
    )


@pytest.mark.parametrize("outages", [1, 2])
def test_retry_transient_run_lookup(
    replay: dict[str, Any],
    outages: int,
) -> None:
    """One failed lookup on an unrelated commit must not raise an alert."""
    _fail(replay)
    replay.update(runs=[], outages=outages)
    MODULE.main()
    assert_that(replay["output"].exists()).is_false()
    if outages == 1:
        assert_that(replay["summary"].exists()).is_false()
    else:
        assert_that(replay["summary"].read_text()).contains(
            "GitHub API unavailable after retry",
            "/actions/runs/8910",
        ).does_not_contain("untrusted response")


def test_stale_ci_while_upload_is_blocked_is_quiet(replay: dict[str, Any]) -> None:
    """An old listing is immaterial when the gate stopped publication."""
    _fail(replay)
    replay.update(files=None, listing={**replay["latest"], "run_attempt": 1})
    MODULE.main()
    assert_that(replay["output"].exists()).is_false()
    assert_that(replay["summary"].exists()).is_false()


@pytest.mark.parametrize("reason", ["yanked", "disagree"])
def test_unusable_release_is_never_confirmed(
    replay: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
) -> None:
    """Explain a PyPI refusal without leaking the original server response."""
    _fail(replay)

    def refuse(version: str) -> None:
        """Simulate a refusal by the existing PyPI reader."""
        if reason == "yanked":
            raise MODULE.pypi.BlockedError("untrusted response")
        raise MODULE.pypi.InconsistentError("untrusted response")

    monkeypatch.setattr(MODULE.pypi, "published_files", refuse)
    MODULE.main()
    assert_that(replay["output"].read_text()).contains(reason, TAG).does_not_contain(
        "did not pass for published",
    ).does_not_contain("untrusted response")


def test_cancelled_attempt_on_published_release(replay: dict[str, Any]) -> None:
    """A cancelled rerun also needs investigation after publication."""
    _fail(replay)
    replay["latest"]["conclusion"] = "cancelled"
    replay["event"].write_text(json.dumps({"workflow_run": replay["latest"]}))
    MODULE.main()
    assert_that(replay["output"].read_text()).contains(
        "did not pass for published",
        TAG,
    )


def test_upload_identity_matches_the_publish_workflow() -> None:
    """Keep the observed job and transfer names tied to the actual publish action."""
    publish = yaml.safe_load(
        (ROOT / ".github/workflows/publish-pypi-on-tag.yml").read_text(),
    )
    job = publish["jobs"]["pypi-upload"]
    (transfer,) = [
        step
        for step in job["steps"]
        if step.get("uses", "").startswith("pypa/gh-action-pypi-publish@")
    ]
    assert_that(job["name"]).is_equal_to("Upload to PyPI")
    assert_that(transfer["name"]).is_equal_to("Upload to PyPI")


@pytest.mark.parametrize("conclusion", ["cancelled", "failure"])
@pytest.mark.parametrize("missing", [False, True])
@pytest.mark.parametrize("recent", [False, True])
def test_interrupted_upload_uses_the_registry_cache_window(
    replay: dict[str, Any],
    conclusion: str,
    missing: bool,
    recent: bool,
) -> None:
    """A lost runner and a recorded interruption both need time for PyPI to settle."""
    _fail(replay)
    finished = datetime.now(UTC) - timedelta(minutes=1 if recent else 60)
    steps = (
        []
        if missing
        else [
            {
                "name": "Upload to PyPI",
                "status": "completed",
                "conclusion": conclusion,
                "started_at": (finished - timedelta(seconds=10)).isoformat(),
            },
        ]
    )
    replay.update(
        files=None,
        jobs=[
            {
                "name": "Upload to PyPI",
                "status": "completed",
                "conclusion": conclusion,
                "runner_id": 7,
                "completed_at": finished.isoformat(),
                "steps": steps,
            },
        ],
    )
    MODULE.main()
    assert_that(replay["output"].exists()).is_equal_to(recent)
