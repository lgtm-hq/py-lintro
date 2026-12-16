"""Fault injection: every way a review fails ends with one current notice (#3663)."""

from __future__ import annotations

import json
import os
import signal
import time

import pytest
from assertpy import assert_that

from actions.review import notice, review
from tests.unit.review_action.harness import (
    MARKER,
    POSTER,
    STICKY,
    FakeGitHub,
    Sandbox,
    default_inputs,
    run_action,
)


def _attempt_lines(api: FakeGitHub) -> list[str]:
    return [c["body"].splitlines()[1] for c in api.notices()]


def test_no_credential_posts_one_notice_and_goes_red(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """Without the lane's credential nothing installs and the notice says why."""
    del box.env["CLAUDE_CODE_OAUTH_TOKEN"]
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry(
        {"status": "no-review"},
        {"reason": "no_credential"},
        {"comment-status": "posted"},
    )
    assert_that(run.returncodes).contains_entry({"report": 1})
    assert_that(run.returncodes).does_not_contain_key("install")
    assert_that(box.installer_env()).is_none()
    assert_that(api.notices()).is_length(1)
    assert_that(api.notices()[0]["body"]).contains(
        "CLAUDE_CODE_OAUTH_TOKEN",
        "## Latest review attempt did not complete",
    )
    assert_that(run.summary).contains("| Reason | no_credential |", "| Check | red |")


@pytest.mark.parametrize(("blocking", "code"), [("false", 0), ("true", 1)])
def test_install_failure_is_neutral_unless_blocking(
    box: Sandbox,
    api: FakeGitHub,
    blocking: str,
    code: int,
) -> None:
    """A failed install never runs lintro; blocking decides the colour."""
    box.scenario["uv"] = "fail"
    box.write_scenario()
    run = run_action(box, {**default_inputs(api), "blocking": blocking})
    assert_that(run.outputs).contains_entry(
        {"reason": "install_failed"},
        {"comment-status": "posted"},
    )
    assert_that(run.returncodes).contains_entry({"report": code})
    assert_that(run.returncodes).does_not_contain_key("run")
    assert_that(box.observed()).is_none()
    assert_that(api.notices()).is_length(1)
    assert_that(api.notices()[0]["body"]).contains("uv exited 1.")
    assert_that(run.summary).contains("| Reason | install_failed |")


def test_installers_never_see_a_credential(box: Sandbox, api: FakeGitHub) -> None:
    """Uv runs with an allowlisted environment and every credential blanked."""
    run = run_action(box, default_inputs(api))
    seen = box.installer_env() or {}
    for name in review.CREDENTIAL_VARIABLES:
        assert_that(seen.get(name)).described_as(name).is_none()
        assert_that(run.step_env["install"][name]).described_as(name).is_empty()
    assert_that(seen).does_not_contain_key("INPUT_READ_TOKEN")
    assert_that(seen["HOME"]).starts_with(str(box.runner_temp))


def test_cli_crash_posts_one_notice(box: Sandbox, api: FakeGitHub) -> None:
    """A crash leaves the result at started; the fallback step reports it."""
    box.scenario["lintro"] = "crash"
    box.write_scenario()
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry(
        {"status": "no-review"},
        {"reason": "cli_crashed"},
        {"exit-code": "1"},
        {"comment-status": "posted"},
    )
    assert_that(api.notices()).is_length(1)
    assert_that(api.notices()[0]["body"]).contains(
        "lintro exited without recording an outcome.",
        "<!-- attempt_id: 4242:1 -->",
        "/octo-org/widget/actions/runs/4242",
    )
    assert_that(run.returncodes).contains_entry({"report": 0})


def test_cli_timeout_stops_the_review_and_posts_one_notice(
    box: Sandbox,
    api: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The deadline kills a hung review in time for the notice to be posted."""
    first = run_action(box, {**default_inputs(api), "timeout-minutes": "1"})
    work = box.runner_temp / "lintro-review-action"
    state = json.loads((work / "state.json").read_text())
    state.update(outcome="installed", phase="install", returncode=None)
    (work / "state.json").write_text(json.dumps(state))
    box.scenario["lintro"] = "hang"
    box.write_scenario()
    # The review step again, in process, with a one-second "minute".
    monkeypatch.setattr(review, "SECONDS_PER_MINUTE", 1)
    monkeypatch.setattr(review, "_KILL_GRACE_SECONDS", 2)
    handler = signal.getsignal(signal.SIGTERM)
    started = time.monotonic()
    assert_that(review.run(first.step_env["run"])).is_zero()
    assert_that(time.monotonic() - started).is_less_than(20)
    assert_that(signal.getsignal(signal.SIGTERM)).is_equal_to(handler)
    pid = int((box.root / "lintro.pid").read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    report_env = {**first.step_env["report"], "GITHUB_OUTPUT": str(box.root / "out")}
    assert_that(notice.report(report_env)).is_zero()
    outputs = (box.root / "out").read_text()
    assert_that(outputs).contains("reason=cli_timeout", "comment-status=posted")
    assert_that(api.notices()).is_length(1)
    assert_that(api.notices()[0]["body"]).contains("within 1 minutes")


def test_api_rejecting_the_post_turns_the_check_red(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """When GitHub refuses the notice the job is red and the summary says so."""
    box.scenario["lintro"] = "crash"
    box.write_scenario()
    api.reject_posts = 403
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"comment-status": "failed"})
    assert_that(run.returncodes).contains_entry({"report": 1})
    assert_that(api.notices()).is_empty()
    assert_that(run.summary).contains("| Notice | failed |", "| Check | red |")


def test_later_success_clears_the_notice_and_keeps_the_board(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """A rerun that delivers the board removes the failure notice it owns."""
    board = api.add_comment(f"{STICKY}\nboard from round 1")
    box.scenario["lintro"] = "crash"
    box.write_scenario()
    run_action(box, default_inputs(api))
    assert_that(api.notices()).is_length(1)
    box.scenario.update(lintro="review", board=False)
    box.write_scenario()
    box.env["GITHUB_RUN_ATTEMPT"] = "2"
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry(
        {"status": "reviewed"},
        {"comment-status": "not-owed"},
    )
    assert_that(api.notices()).is_empty()
    sticky = [c for c in api.comments if c["id"] == board]
    assert_that(sticky[0]["body"]).is_equal_to(f"{STICKY}\nboard from round 1")
    touched = [r.path for r in api.writes() if r.method in {"PATCH", "DELETE"}]
    assert_that(touched).does_not_contain(
        f"/repos/octo-org/widget/issues/comments/{board}",
    )


def test_cli_notice_is_not_duplicated(box: Sandbox, api: FakeGitHub) -> None:
    """A notice the CLI confirmed is left alone by the fallback step."""
    box.scenario["lintro"] = "notice"
    box.write_scenario()
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry(
        {"comment-status": "cli"},
        {"reason": "auth_failed"},
    )
    assert_that(api.notices()).is_length(1)
    assert_that(run.returncodes).contains_entry({"report": 1})


def test_cli_notice_then_crash_is_reconciled(box: Sandbox, api: FakeGitHub) -> None:
    """An unconfirmed CLI notice for this attempt is kept, not doubled."""
    box.scenario["lintro"] = "notice-then-crash"
    box.write_scenario()
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"comment-status": "reconciled"})
    assert_that(api.notices()).is_length(1)
    assert_that(api.notices()[0]["body"]).ends_with("> cli")


def test_older_attempt_notices_are_replaced(box: Sandbox, api: FakeGitHub) -> None:
    """Only the current attempt's notice survives; others' notices stay."""
    api.add_comment(f"{MARKER}\n<!-- attempt_id: 4000:1 -->\nold")
    foreign = api.add_comment(
        f"{MARKER}\n<!-- attempt_id: 4242:1 -->\ncopied",
        "mallory",
    )
    box.scenario["lintro"] = "crash"
    box.write_scenario()
    run_action(box, default_inputs(api))
    mine = [c for c in api.notices() if c["user"]["login"] == POSTER]
    assert_that(mine).is_length(1)
    assert_that(mine[0]["body"].splitlines()[1]).is_equal_to(
        "<!-- attempt_id: 4242:1 -->",
    )
    assert_that([c["id"] for c in api.notices()]).contains(foreign)


def test_unknown_author_creates_first_then_cleans_up(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """Without a known login the notice is created and the reply names it."""
    api.viewer = None
    api.add_comment(f"{MARKER}\n<!-- attempt_id: 4000:1 -->\nold")
    box.scenario["lintro"] = "crash"
    box.write_scenario()
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"comment-status": "posted"})
    assert_that(_attempt_lines(api)).is_equal_to(["<!-- attempt_id: 4242:1 -->"])


def test_comment_false_never_writes(box: Sandbox, api: FakeGitHub) -> None:
    """With comment off the action posts nothing and still reports."""
    box.scenario["lintro"] = "crash"
    box.write_scenario()
    run = run_action(box, {**default_inputs(api), "comment": "false", "post-token": ""})
    assert_that(run.outputs).contains_entry(
        {"comment-status": "disabled"},
        {"reason": "cli_crashed"},
    )
    assert_that(api.writes()).is_empty()
    assert_that((box.observed() or {})["argv"]).does_not_contain("--post")


@pytest.mark.parametrize(
    ("outcome", "status", "code", "comment"),
    [
        (["reviewed", "completed", 1], "reviewed", 0, "not-owed"),
        (["skipped", "converged", 0], "skipped", 0, "not-owed"),
        (["reviewed", "partial", 0], "reviewed", 1, "not-owed"),
        (["no-review", "nothing_reviewed", 2], "no-review", 1, "not-owed"),
    ],
)
def test_existing_policy_is_kept(
    box: Sandbox,
    api: FakeGitHub,
    outcome: list[object],
    status: str,
    code: int,
    comment: str,
) -> None:
    """P1 findings and quiet skips stay green; incomplete coverage is red."""
    box.scenario["outcome"] = outcome
    box.write_scenario()
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry(
        {"status": status},
        {"comment-status": comment},
        {"exit-code": str(outcome[2])},
    )
    assert_that(run.returncodes).contains_entry({"report": code})
    assert_that(api.notices()).is_empty()


def test_undelivered_review_owes_a_delivery_notice(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """A review the CLI could not post gets the delivery wording."""
    verdict = notice.decide(
        {"outcome": "finished", "phase": "run", "returncode": 0},
        {
            "status": "reviewed",
            "reason": "completed",
            "exit_code": 0,
            "posting": "failed",
        },
        blocking=False,
    )
    assert_that(verdict.owed).is_true()
    assert_that(verdict.red).is_false()
    assert_that(verdict.detail).contains("could not be posted")
    assert_that(api.requests).is_empty()
    assert_that(box.observed()).is_none()
