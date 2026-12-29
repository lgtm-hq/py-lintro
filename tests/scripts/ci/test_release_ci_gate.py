# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
"""Replay real and altered CI history through the release CI gate (#3907).

``tests/fixtures/release-ci-gate/history.json`` holds the main push runs of
three released commits, read from the GitHub API and trimmed. ``History``
serves them as the API would have looked at a given moment.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

from tests.module_helpers import load_fresh_module

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "ci" / "release-gate" / "require_ci_green.py"
HISTORY = ROOT / "tests" / "fixtures" / "release-ci-gate" / "history.json"
REPO = "lgtm-hq/py-lintro"
GREEN_TAG = "v0.195.0"
#: Both CI runs of ``GREEN_TAG`` had finished by then.
AFTER_CI = "2026-12-26T16:00:00Z"


with pytest.MonkeyPatch.context() as _patch:
    MODULE = load_fresh_module(_patch, path=SCRIPT, name="require_ci_green")


class History:
    """A fake GitHub API and clock over one recorded release.

    Tests may alter ``release``. ``sleep`` advances ``now`` and adds to
    ``waited`` instead of sleeping.
    """

    def __init__(self, tag: str, *, at: str) -> None:
        """Load one release and set the clock.

        Args:
            tag: Recorded release tag.
            at: Moment the gate starts.
        """
        self.tag = tag
        self.release = json.loads(HISTORY.read_text(encoding="utf-8"))[tag]
        self.now = datetime.fromisoformat(at)
        self.waited = 0.0

    def run(self, workflow: str) -> dict[str, Any]:
        """Return the recorded run of a workflow, for a test to alter."""
        runs: list[dict[str, Any]] = self.release["runs"]
        return next(run for run in runs if run["name"] == workflow)

    def sleep(self, seconds: float) -> None:
        """Advance the clock."""
        self.waited += seconds
        self.now += timedelta(seconds=seconds)

    def _view(self, run: dict[str, Any]) -> dict[str, Any]:
        """Return a run object as the API showed it at ``now``."""
        started = [
            attempt
            for attempt in run["attempts"]
            if datetime.fromisoformat(attempt["run_started_at"]) <= self.now
        ]
        attempt = started[-1]
        done = datetime.fromisoformat(attempt["updated_at"]) <= self.now
        return {
            **{key: value for key, value in run.items() if key != "attempts"},
            "run_attempt": len(started),
            "run_started_at": attempt["run_started_at"],
            "status": "completed" if done else "in_progress",
            "conclusion": attempt["conclusion"] if done else None,
        }

    def fetch(self, endpoint: str) -> Any:
        """Answer the four endpoints the gate reads."""
        path = endpoint.removeprefix(f"repos/{REPO}/")
        if path == f"git/ref/tags/{self.tag}":
            return {"object": {"type": "tag", "sha": self.release["tag_object"]}}
        if path == f"git/tags/{self.release['tag_object']}":
            return {"object": {"type": "commit", "sha": self.release["commit"]}}
        views = [self._view(run) for run in self.release["runs"]]
        if path.startswith("actions/workflows/"):
            # Unfiltered on purpose: the gate must not trust the query alone.
            return {"workflow_runs": views, "total_count": len(views)}
        return next(run for run in views if path == f"actions/runs/{run['id']}")


def _gate(
    history: History,
    *,
    wait_minutes: int = 2,
    built_sha: str | None = None,
    fetch: Callable[[str], Any] | None = None,
) -> str:
    """Run the gate and return ``green`` or the reason it blocked."""
    try:
        MODULE.require_green(
            repo=REPO,
            tag=history.tag,
            built_sha=built_sha,
            wait_seconds=wait_minutes * 60,
            fetch=fetch or history.fetch,
            clock=lambda: history.now.timestamp(),
            sleep=history.sleep,
        )
    except MODULE.GateBlockedError as exc:
        return str(exc)
    return "green"


@pytest.mark.parametrize(
    ("tag", "at", "wait_minutes", "expected", "waited"),
    [
        pytest.param(
            "v0.192.0",
            "2026-12-21T19:50:00Z",
            120,
            "CI - Docker: failure (attempt 1, "
            "https://github.com/lgtm-hq/py-lintro/actions/runs/50879136782)",
            (0, 0),
            id="v0.192.0-docker-integration-failed",
        ),
        pytest.param(
            "v0.194.0",
            "2026-12-26T03:07:20Z",
            120,
            "CI - Tests: failure (attempt 1, "
            "https://github.com/lgtm-hq/py-lintro/actions/runs/51884966911)",
            (0, 0),
            id="v0.194.0-tests-failed",
        ),
        pytest.param(
            "v0.194.0",
            "2026-12-26T03:12:00Z",
            2,
            "no verdict after 90s: CI - Tests: in_progress (attempt 2, "
            "https://github.com/lgtm-hq/py-lintro/actions/runs/51884966911)",
            (90, 90),
            id="v0.194.0-upload-during-the-rerun",
        ),
        pytest.param(
            "v0.194.0",
            "2026-12-26T03:46:00Z",
            2,
            "green",
            (0, 0),
            id="v0.194.0-after-the-green-rerun",
        ),
        pytest.param(
            "v0.195.0",
            "2026-12-26T15:48:53Z",
            120,
            "green",
            (240, 300),
            id="v0.195.0-builds-finish-before-tests",
        ),
        pytest.param(
            "v0.195.0",
            AFTER_CI,
            120,
            "green",
            (0, 0),
            id="v0.195.0-no-delay-once-green",
        ),
    ],
)
def test_replayed_release(
    tag: str,
    at: str,
    wait_minutes: int,
    expected: str,
    waited: tuple[int, int],
) -> None:
    """Each recorded release gets the verdict its CI had at that moment."""
    history = History(tag, at=at)

    verdict = _gate(history, wait_minutes=wait_minutes)

    assert_that(verdict).ends_with(expected)
    assert_that(history.waited).is_between(*waited)


def test_newer_failing_attempt_overrides_an_earlier_success() -> None:
    """A pass at the gate does not carry over to the next publisher."""
    history = History(GREEN_TAG, at=AFTER_CI)
    assert_that(_gate(history)).is_equal_to("green")
    history.run("CI - Docker")["attempts"].append(
        {
            "conclusion": "failure",
            "run_started_at": "2026-12-26T16:05:00Z",
            "updated_at": "2026-12-26T16:10:00Z",
        },
    )

    history.now = datetime.fromisoformat("2026-12-26T16:11:00Z")

    assert_that(_gate(history)).starts_with("CI - Docker: failure (attempt 2, ")


def test_newest_of_two_runs_on_one_commit_decides() -> None:
    """A second push run of the same commit replaces the first one."""
    history = History(GREEN_TAG, at=AFTER_CI)
    second = copy.deepcopy(history.run("CI - Tests"))
    second["id"] += 1
    second["run_number"] += 1
    second["attempts"] = [
        {
            "conclusion": "failure",
            "run_started_at": "2026-12-26T15:55:00Z",
            "updated_at": "2026-12-26T15:58:00Z",
        },
    ]
    history.release["runs"].append(second)

    assert_that(_gate(history)).starts_with("CI - Tests: failure (attempt 1, ")


@pytest.mark.parametrize(
    "change",
    ["truncated", "duplicate", "same-number", "missing-count", "boolean-count"],
)
def test_incomplete_listing_cannot_confirm_green(change: str) -> None:
    """A missing or ambiguous push can hide newer failed CI."""
    history = History(GREEN_TAG, at=AFTER_CI)

    def fetch(endpoint: str) -> Any:
        payload = history.fetch(endpoint)
        if "/test-ci.yml/runs?" not in endpoint:
            return payload
        run = next(r for r in payload["workflow_runs"] if r["name"] == "CI - Tests")
        payload["workflow_runs"] = [run]
        if change == "duplicate":
            payload["workflow_runs"].append(run)
        elif change == "same-number":
            payload["workflow_runs"].append({**run, "id": run["id"] + 1})
        elif change == "missing-count":
            del payload["total_count"]
        elif change == "boolean-count":
            payload["total_count"] = True
        return payload

    verdict = _gate(history, wait_minutes=120, fetch=fetch)

    assert_that(verdict).contains("no verdict", "CI - Tests")
    assert_that(history.waited).is_equal_to(MODULE.UNKNOWN_GRACE_SECONDS)


@pytest.mark.parametrize("outage", ["detail", "listing", "empty", "all"])
def test_failed_detail_keeps_the_listed_attempt_and_link(outage: str) -> None:
    """An outage after seeing a run must leave a pointer to the last attempt."""
    history = History(GREEN_TAG, at=AFTER_CI)
    run = history.run("CI - Tests")

    def fetch(endpoint: str) -> Any:
        if history.waited:
            if outage == "all":
                raise RuntimeError("HTTP 503")
            if "/test-ci.yml/runs?" in endpoint:
                if outage == "empty":
                    return {"workflow_runs": [], "total_count": 0}
                if outage == "listing":
                    raise RuntimeError("HTTP 503")
        if endpoint.endswith(f"/actions/runs/{run['id']}"):
            raise RuntimeError("HTTP 503")
        return history.fetch(endpoint)

    verdict = _gate(history, fetch=fetch)

    assert_that(verdict).contains(
        "CI - Tests",
        "no push run" if outage == "empty" else "HTTP 503",
        "attempt 1",
        run["html_url"],
    )


def test_a_stale_listing_cannot_hide_the_newest_attempt() -> None:
    """The verdict comes from the run itself, not from the run list."""
    history = History(GREEN_TAG, at=AFTER_CI)
    tests_run = history.run("CI - Tests")["id"]

    def fetch(endpoint: str) -> Any:
        payload = history.fetch(endpoint)
        if endpoint.endswith(f"/actions/runs/{tests_run}"):
            return {**payload, "run_attempt": 2, "conclusion": "failure"}
        return payload

    assert_that(_gate(history, fetch=fetch)).starts_with(
        "CI - Tests: failure (attempt 2, ",
    )


@pytest.mark.parametrize(
    "conclusion",
    ["cancelled", "skipped", "timed_out", "neutral", "startup_failure", None],
)
def test_every_other_conclusion_blocks_at_once(conclusion: str | None) -> None:
    """Only ``success`` passes, and a finished run is not waited on."""
    history = History(GREEN_TAG, at=AFTER_CI)
    history.run("CI - Tests")["attempts"][-1]["conclusion"] = conclusion

    verdict = _gate(history, wait_minutes=120)

    assert_that(verdict).starts_with(f"CI - Tests: {conclusion or 'no conclusion'} (")
    assert_that(history.waited).is_zero()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("event", "pull_request"),
        ("head_branch", "feature"),
        ("head_sha", "0" * 40),
        ("path", ".github/workflows/lookalike.yml"),
        ("repository", {"full_name": "someone/py-lintro"}),
        ("head_repository", {"full_name": "someone/py-lintro"}),
    ],
)
def test_a_run_with_another_identity_does_not_count(field: str, value: Any) -> None:
    """A green run with the right name but one wrong field is no evidence."""
    history = History(GREEN_TAG, at=AFTER_CI)
    history.run("CI - Tests")[field] = value

    verdict = _gate(history, wait_minutes=120)

    assert_that(verdict).contains("CI - Tests: no push run on main found for")
    assert_that(history.waited).is_equal_to(MODULE.UNKNOWN_GRACE_SECONDS)


def test_unavailable_api_blocks_within_the_grace_period() -> None:
    """An API outage never passes and never uses up the full CI wait."""
    history = History(GREEN_TAG, at=AFTER_CI)

    def fetch(_endpoint: str) -> Any:
        raise RuntimeError("HTTP 503")

    verdict = _gate(history, wait_minutes=120, fetch=fetch)

    assert_that(verdict).contains("tag v0.195.0: unreadable", "HTTP 503")
    assert_that(history.waited).is_equal_to(MODULE.UNKNOWN_GRACE_SECONDS)


def test_a_short_api_failure_is_ridden_out() -> None:
    """One failed read delays the verdict by one poll."""
    history = History(GREEN_TAG, at=AFTER_CI)

    def fetch(endpoint: str) -> Any:
        if not history.waited and "/actions/" in endpoint:
            raise RuntimeError("HTTP 502")
        return history.fetch(endpoint)

    assert_that(_gate(history, fetch=fetch)).is_equal_to("green")
    assert_that(history.waited).is_equal_to(MODULE.POLL_SECONDS)


def test_an_unfinished_run_is_waited_on_only_up_to_the_bound() -> None:
    """CI that never finishes blocks when the wait is used up."""
    history = History(GREEN_TAG, at=AFTER_CI)
    history.run("CI - Docker")["attempts"][-1]["updated_at"] = "2027-01-01T00:00:00Z"

    verdict = _gate(history, wait_minutes=30)

    assert_that(verdict).starts_with("no verdict after 1770s: CI - Docker: in_progress")
    assert_that(history.waited).is_equal_to(1800 - MODULE.API_TIMEOUT_SECONDS)


def test_a_moved_tag_is_rejected() -> None:
    """Green CI on the tag's new commit says nothing about the built bytes."""
    history = History(GREEN_TAG, at=AFTER_CI)

    verdict = _gate(history, built_sha="0" * 40)

    assert_that(verdict).contains(history.release["commit"], "this run built 0000")


def _run_main(
    history: History,
    *,
    monkeypatch: pytest.MonkeyPatch,
    summary: Path,
) -> int:
    """Run the command line entry against recorded history."""
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("RELEASE_TAG", history.tag)
    monkeypatch.setenv("GITHUB_REF", f"refs/tags/{history.tag}")
    monkeypatch.setenv("GITHUB_SHA", history.release["commit"])
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr(
        MODULE,
        "gh_json",
        lambda endpoint, timeout: history.fetch(endpoint),
    )
    return int(MODULE.main(["--wait-minutes", "0"]))


def test_main_reports_workflow_attempt_and_link_when_blocked(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A blocked publication exits 1 with an annotation and a summary."""
    history = History("v0.192.0", at="2026-12-21T19:50:00Z")
    summary = tmp_path / "summary.md"

    code = _run_main(history, monkeypatch=monkeypatch, summary=summary)

    reason = (
        "CI - Docker: failure (attempt 1, "
        "https://github.com/lgtm-hq/py-lintro/actions/runs/50879136782)"
    )
    assert_that(code).is_equal_to(1)
    assert_that(capsys.readouterr().out).contains(
        f"::error title=Release CI gate::{reason}",
    )
    assert_that(summary.read_text(encoding="utf-8")).contains(
        "`v0.192.0` is blocked",
        reason,
    )


def test_main_reports_the_evidence_when_green(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A pass records which attempts it relied on."""
    summary = tmp_path / "summary.md"

    code = _run_main(
        History("v0.194.0", at="2026-12-26T03:46:00Z"),
        monkeypatch=monkeypatch,
        summary=summary,
    )

    assert_that(code).is_zero()
    assert_that(summary.read_text(encoding="utf-8")).contains(
        "- CI - Tests: success (attempt 2, ",
        "- CI - Docker: success (attempt 1, ",
    )


def test_main_blocks_without_a_tag(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A miswired caller fails closed."""
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.delenv("RELEASE_TAG", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    assert_that(MODULE.main([])).is_equal_to(1)
    assert_that(capsys.readouterr().out).contains("RELEASE_TAG")


@pytest.mark.parametrize(
    ("listed", "detail"),
    [
        pytest.param({"run_attempt": 2, "conclusion": "failure"}, {}, id="older-pass"),
        pytest.param({"conclusion": "failure"}, {}, id="same-attempt-conflict"),
        pytest.param({"status": "queued", "conclusion": None}, {}, id="pending"),
        pytest.param({}, {"id": 123}, id="wrong-run"),
        pytest.param({}, {"run_attempt": 0}, id="zero-attempt"),
        pytest.param({}, {"run_attempt": True}, id="boolean-attempt"),
        pytest.param({"run_attempt": None}, {}, id="missing-list-attempt"),
    ],
)
def test_inconsistent_green_detail_cannot_authorize_publication(
    listed: dict[str, Any],
    detail: dict[str, Any],
) -> None:
    """A stale or malformed green detail cannot overrule newer evidence."""
    history = History(GREEN_TAG, at=AFTER_CI)
    tests_run = history.run("CI - Tests")["id"]

    def fetch(endpoint: str) -> Any:
        payload = history.fetch(endpoint)
        if endpoint.endswith(f"/actions/runs/{tests_run}"):
            return {**payload, **detail}
        for run in payload.get("workflow_runs", []):
            if run["id"] == tests_run:
                run.update(listed)
        return payload

    verdict = _gate(history, fetch=fetch)

    assert_that(verdict).contains("CI - Tests", str(tests_run))


def test_a_tag_move_while_waiting_invalidates_the_verdict() -> None:
    """The commit that went green must still be the target of the tag."""
    history = History(GREEN_TAG, at="2026-12-26T15:52:30Z")

    def fetch(endpoint: str) -> Any:
        if history.waited and "/git/tags/" in endpoint:
            return {"object": {"type": "commit", "sha": "0" * 40}}
        return history.fetch(endpoint)

    verdict = _gate(history, fetch=fetch)

    assert_that(verdict).contains(history.release["commit"], "0000000")


def test_a_late_success_does_not_extend_the_wait() -> None:
    """API latency counts against the time available for the gate."""
    history = History(GREEN_TAG, at=AFTER_CI)

    def fetch(endpoint: str) -> Any:
        history.sleep(25)
        return history.fetch(endpoint)

    verdict = _gate(history, fetch=fetch)

    assert_that(verdict).contains("no verdict")


def test_a_tag_move_during_the_final_api_reads_blocks_publication() -> None:
    """Bind the final verdict to the tag that was checked at the start."""
    history = History(GREEN_TAG, at=AFTER_CI)
    original = history.release["commit"]

    def fetch(endpoint: str) -> Any:
        payload = history.fetch(endpoint)
        if "/actions/" in endpoint:
            history.release["commit"] = "0" * 40
        return payload

    assert_that(_gate(history, fetch=fetch)).contains(original, "0000000")


@pytest.mark.parametrize(
    "source",
    ["listing", "detail", "both", "new-push", "truncated", "no-url", "overlap"],
)
def test_a_stale_poll_cannot_erase_a_newer_run_or_attempt(source: str) -> None:
    """A later green snapshot must cover every attempt already observed."""
    history = History(GREEN_TAG, at=AFTER_CI)
    tests_run = history.run("CI - Tests")["id"]

    def fetch(endpoint: str) -> Any:
        payload = history.fetch(endpoint)
        if history.waited:
            return payload
        detail = endpoint.endswith(f"/actions/runs/{tests_run}")
        if source == "truncated" and "workflow_runs" in payload:
            payload["total_count"] += 1
        if source == "overlap" and "workflow_runs" in payload:
            run = next(r for r in payload["workflow_runs"] if r["id"] == tests_run)
            payload["workflow_runs"].append({**run, "run_attempt": 2})
            payload["total_count"] += 1
            return payload
        if (detail and source in {"listing", "truncated"}) or (
            not detail and source in {"detail", "no-url"}
        ):
            return payload
        if source == "no-url":
            del payload["html_url"]
        for run in [payload] if detail else payload.get("workflow_runs", []):
            if run["id"] == tests_run:
                run.update(status="queued", conclusion=None)
                if source == "new-push":
                    run["run_number"] += 1
                else:
                    run["run_attempt"] += 1
        return payload

    assert_that(_gate(history, fetch=fetch)).contains("no verdict", "CI - Tests")


def test_unknown_grace_includes_slow_final_lookup() -> None:
    """An outage followed by a late response cannot extend the grace period."""
    history = History(GREEN_TAG, at=AFTER_CI)

    def fetch(endpoint: str) -> Any:
        if history.waited < 240:
            raise RuntimeError("unavailable")
        history.sleep(10)
        return history.fetch(endpoint)

    assert_that(_gate(history, wait_minutes=120, fetch=fetch)).contains("no verdict")


@pytest.mark.parametrize(
    ("ref", "sha"),
    [("refs/heads/main", "0" * 40), ("refs/tags/v0.195.0", "")],
)
def test_main_requires_a_tag_build(
    monkeypatch: pytest.MonkeyPatch,
    ref: str,
    sha: str,
) -> None:
    """Refuse to authorize a different ref or an unknown build commit."""
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("RELEASE_TAG", GREEN_TAG)
    monkeypatch.setenv("GITHUB_REF", ref)
    monkeypatch.setenv("GITHUB_SHA", sha)
    assert_that(MODULE.main(["--wait-minutes", "0"])).is_equal_to(1)


@pytest.mark.parametrize(
    ("upload", "published", "expected"),
    [
        ("true", False, 1),
        ("false", True, 0),
        (None, True, 0),
        (None, False, 1),
        ("", True, 1),
    ],
)
def test_red_ci_blocks_before_upload_and_warns_after_verification(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    upload: str | None,
    published: bool,
    expected: int,
) -> None:
    """The same failed CI run must not strand verified, published bytes."""
    history = History("v0.192.0", at="2026-12-21T19:50:00Z")
    monkeypatch.setattr(
        MODULE,
        "already_published",
        lambda *_args, **_kwargs: published,
    )
    if upload is None:
        monkeypatch.delenv("PYPI_UPLOAD", raising=False)
    else:
        monkeypatch.setenv("PYPI_UPLOAD", upload)
    summary = tmp_path / "summary"
    assert_that(
        _run_main(history, monkeypatch=monkeypatch, summary=summary),
    ).is_equal_to(expected)
    if not expected:
        assert_that(capsys.readouterr().out).contains("::warning", "50879136782")
        assert_that(summary.read_text(encoding="utf-8")).contains(
            "CI - Docker",
            history.release["commit"],
            "50879136782",
        )


def test_confirmed_pypi_does_not_authorize_a_moved_tag(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Release identity is mandatory even after distribution."""
    history = History(GREEN_TAG, at=AFTER_CI)
    original = history.fetch

    def moved(endpoint: str) -> Any:
        if "/git/tags/" in endpoint:
            return {"object": {"type": "commit", "sha": "0" * 40}}
        return original(endpoint)

    monkeypatch.setenv("PYPI_UPLOAD", "false")
    monkeypatch.setattr(history, "fetch", moved)
    assert_that(
        _run_main(history, monkeypatch=monkeypatch, summary=tmp_path / "summary"),
    ).is_equal_to(1)


def test_pending_ci_after_publication_reports_the_missing_verdict(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A pending run is not evidence that CI changed after the upload."""
    history = History(GREEN_TAG, at="2026-12-26T15:48:53Z")
    monkeypatch.setenv("PYPI_UPLOAD", "false")
    summary = tmp_path / "summary.md"

    code = _run_main(history, monkeypatch=monkeypatch, summary=summary)

    assert_that(code).is_zero()
    assert_that(capsys.readouterr().out).contains("::warning", "in_progress")
    assert_that(summary.read_text(encoding="utf-8")).contains(
        "Continuing verified release",
        GREEN_TAG,
        history.release["commit"],
        "no verdict",
    )
