"""Round 2 notice ownership: attempts, cleanup failures and retries (#3663)."""

from __future__ import annotations

import pytest
from assertpy import assert_that

from tests.unit.review_action.harness import (
    MARKER,
    POSTER,
    FakeGitHub,
    Sandbox,
    default_inputs,
    run_action,
)
from tests.unit.review_action.test_finalize import _finalize


def _notice(attempt: str, text: str = "seeded") -> str:
    return f"{MARKER}\n<!-- attempt_id: {attempt} -->\n{text}"


def _attempts(api: FakeGitHub) -> list[str]:
    return [c["body"].splitlines()[1] for c in api.notices()]


def test_older_attempt_never_overwrites_a_newer_one(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """Attempt 2's notice survives a delayed attempt 1 (r4941053358)."""
    newer = api.add_comment(_notice("4242:2", "attempt two"))
    box.scenario["lintro"] = "crash"
    box.write_scenario()
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"comment-status": "superseded"})
    assert_that([c["id"] for c in api.notices()]).is_equal_to([newer])


def test_older_success_never_clears_a_newer_notice(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """A delivered attempt clears its own and older notices only."""
    api.add_comment(_notice("4000:1", "older run"))
    newer = api.add_comment(_notice("4242:2", "newer attempt"))
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"comment-status": "not-owed"})
    assert_that([c["id"] for c in api.notices()]).is_equal_to([newer])


def test_concurrent_newer_notice_wins_the_race(box: Sandbox, api: FakeGitHub) -> None:
    """A newer attempt that reports while this one writes keeps the PR."""
    api.inject_after_post = _notice("4242:2", "raced in")
    box.scenario["lintro"] = "crash"
    box.write_scenario()
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"comment-status": "superseded"})
    assert_that(_attempts(api)).is_equal_to(["<!-- attempt_id: 4242:2 -->"])


def test_refused_cleanup_is_unsettled_then_retried(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """A 403 on DELETE is reported, and the finalizer finishes the cleanup."""
    api.add_comment(_notice("4000:1"))
    box.scenario["lintro"] = "crash"
    box.write_scenario()
    api.reject_deletes = 403
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"comment-status": "unsettled"})
    assert_that(run.returncodes).contains_entry({"report": 1})
    assert_that(api.notices()).is_length(2)
    api.reject_deletes = None
    api.requests.clear()
    outputs, code = _finalize(box, api, "failure", **{"comment-status": "unsettled"})
    assert_that((code, outputs["comment-status"])).is_equal_to((0, "reconciled"))
    assert_that(_attempts(api)).is_equal_to(["<!-- attempt_id: 4242:1 -->"])
    assert_that([r.method for r in api.writes()]).is_equal_to(["DELETE"])


def test_refused_clear_after_delivery_never_posts(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """A delivered review whose clear failed is retried without any notice."""
    stale = api.add_comment(_notice("4000:1"))
    api.reject_deletes = 403
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry(
        {"status": "reviewed"},
        {"comment-status": "uncleared"},
    )
    assert_that(run.returncodes).contains_entry({"report": 1})
    api.reject_deletes = None
    api.requests.clear()
    outputs, code = _finalize(box, api, "success", **{"comment-status": "uncleared"})
    assert_that((code, outputs["comment-status"])).is_equal_to((0, "not-owed"))
    assert_that([c["id"] for c in api.notices()]).does_not_contain(stale)
    assert_that([r.method for r in api.writes()]).does_not_contain("POST")


def test_unknown_author_cannot_clear(box: Sandbox, api: FakeGitHub) -> None:
    """Without a login nothing is deleted, and that is reported, not hidden."""
    api.viewer = None
    stale = api.add_comment(_notice("4000:1"))
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"comment-status": "uncleared"})
    assert_that([c["id"] for c in api.notices()]).is_equal_to([stale])


def test_confirmed_cli_notice_cleanup_is_verified(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """A CLI notice is settled only once the older notices are really gone."""
    api.add_comment(_notice("4000:1"))
    api.reject_deletes = 403
    box.scenario["lintro"] = "notice"
    box.write_scenario()
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"comment-status": "unsettled"})
    assert_that(run.returncodes).contains_entry({"report": 1})


def test_foreign_marker_is_never_touched(box: Sandbox, api: FakeGitHub) -> None:
    """Another account's marked comment survives every path."""
    foreign = api.add_comment(_notice("4000:1", "someone else"), "mallory")
    run_action(box, default_inputs(api))
    box.scenario["lintro"] = "crash"
    box.write_scenario()
    box.env["GITHUB_RUN_ATTEMPT"] = "2"
    run_action(box, default_inputs(api))
    assert_that([c["id"] for c in api.notices()]).contains(foreign)
    assert_that(
        [c["user"]["login"] for c in api.notices() if c["id"] != foreign],
    ).is_equal_to([POSTER])


@pytest.mark.parametrize(
    ("outcome", "blocking", "code"),
    [
        (["reviewed", "completed", 0], "true", 0),
        (["reviewed", "partial", 0], "true", 1),
        (["no-review", "provider_unavailable", 2], "true", 1),
        (["no-review", "provider_unavailable", 2], "false", 0),
    ],
)
def test_comment_off_with_blocking(
    box: Sandbox,
    api: FakeGitHub,
    outcome: list[object],
    blocking: str,
    code: int,
) -> None:
    """``comment: false`` is "disabled", never an undelivered review."""
    box.scenario["outcome"] = outcome
    box.write_scenario()
    inputs = {
        **default_inputs(api),
        "comment": "false",
        "post-token": "",
        "blocking": blocking,
    }
    run = run_action(box, inputs)
    assert_that(run.outputs).contains_entry({"comment-status": "disabled"})
    assert_that(run.returncodes).contains_entry({"report": code})
    assert_that(api.writes()).is_empty()


def test_superseded_is_settled_for_the_finalizer(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """An in-job ``superseded`` needs no finalizer call at all."""
    outputs, code = _finalize(box, api, "failure", **{"comment-status": "superseded"})
    assert_that((code, outputs["comment-status"])).is_equal_to((0, "not-owed"))
    assert_that(api.requests).is_empty()


@pytest.mark.parametrize("fault", ["null-head", "server-error"])
def test_finalizer_writes_nothing_when_unverifiable(
    box: Sandbox,
    api: FakeGitHub,
    fault: str,
) -> None:
    """A null head or a failed read fails the finalizer with no write."""
    if fault == "null-head":
        api.null_head = True
    else:
        api.pull_status = 502
    outputs, code = _finalize(box, api, "failure")
    assert_that((code, outputs["comment-status"])).is_equal_to((1, "unverified"))
    assert_that(api.writes()).is_empty()
