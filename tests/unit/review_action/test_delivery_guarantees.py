"""Round 3: confirmed delivery, per-write head checks, verified authors (#3663)."""

from __future__ import annotations

import json
import secrets
import stat
from pathlib import Path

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
    sha,
)
from tests.unit.review_action.test_finalize import _finalize


def _notice(attempt: str, text: str = "seeded") -> str:
    return f"{MARKER}\n<!-- attempt_id: {attempt} -->\n{text}"


def _board(attempt: str) -> str:
    return f"{STICKY}\nboard\n\n<!-- lintro-ai-review-delivered: {attempt} -->"


def _posts(api: FakeGitHub) -> list[str]:
    return [r.path for r in api.writes() if r.method == "POST"]


def test_unreadable_pr_after_delivery_never_leads_to_a_notice(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """A confirmed review whose report cannot re-verify stays a delivery."""
    stale = api.add_comment(_notice("4000:1"))
    box.scenario["board"] = True
    box.write_scenario()
    api.fail_after = 2
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry(
        {"status": "reviewed"},
        {"comment-status": "uncleared"},
    )
    api.fail_after = None
    api.requests.clear()
    outputs, code = _finalize(
        box,
        api,
        "failure",
        **{"comment-status": run.outputs["comment-status"]},
    )
    assert_that((code, outputs["comment-status"])).is_equal_to((0, "not-owed"))
    assert_that(_posts(api)).is_empty()
    assert_that([c["id"] for c in api.notices()]).does_not_contain(stale)


def test_timeout_after_a_finished_review_keeps_the_review() -> None:
    """A deadline that fires after lintro finished does not override it."""
    verdict = notice.decide(
        {"outcome": "timeout", "phase": "run", "timeout_minutes": 1},
        {
            "status": "reviewed",
            "reason": "completed",
            "exit_code": 0,
            "posting": "confirmed",
            "comment_kind": "sticky",
        },
        blocking=True,
    )
    assert_that((verdict.status, verdict.owed, verdict.red)).is_equal_to(
        ("reviewed", False, False),
    )


def test_skip_banner_cleanup_is_verified(box: Sandbox, api: FakeGitHub) -> None:
    """A confirmed skip banner whose cleanup was refused is not "not-owed"."""
    api.add_comment(_notice("4000:1"))
    api.reject_deletes = 403
    box.scenario.update(outcome=["skipped", "converged", 0], board=True)
    box.write_scenario()
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"comment-status": "uncleared"})
    assert_that(run.returncodes).contains_entry({"report": 1})


def test_head_moving_during_finalizer_listing_posts_nothing(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """The head is read again right before the POST."""
    api.move_after = 1
    api.moved_sha = sha("newer")
    outputs, _ = _finalize(box, api, "failure")
    assert_that(outputs).contains_entry({"comment-status": "superseded"})
    assert_that(_posts(api)).is_empty()


def test_head_moving_before_a_cleanup_delete_stops_it(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """Each DELETE is preceded by its own head check."""
    stale = api.add_comment(_notice("4000:1"))
    box.scenario["board"] = True
    box.write_scenario()
    api.move_after = 3
    api.moved_sha = sha("newer")
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"comment-status": "superseded"})
    assert_that([c["id"] for c in api.notices()]).contains(stale)


def test_second_read_without_head_repository_is_a_fork(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """The review step's own read re-applies the fork refusal."""
    api.fork_after = 1
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"reason": "fork_pr"})
    assert_that(box.observed()).is_none()


def test_completed_review_without_a_head_is_refused(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """A finished review that names no head cannot be bound to the target."""
    box.scenario["head"] = None
    box.write_scenario()
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"reason": "result_unverified"})
    assert_that(run.returncodes).contains_entry({"report": 1})


def test_finalizer_honours_comment_false(box: Sandbox, api: FakeGitHub) -> None:
    """With comments off, a lost job still gets no notice."""
    outputs, code = _finalize(box, api, "cancelled", comment="false")
    assert_that((code, outputs["comment-status"])).is_equal_to((0, "disabled"))
    assert_that(api.requests).is_empty()


def test_settle_recognises_supersession_first(box: Sandbox, api: FakeGitHub) -> None:
    """A notice a newer attempt already retired is superseded, not unsettled."""
    api.add_comment(_notice("4242:2", "newer"))
    outputs, code = _finalize(box, api, "failure", **{"comment-status": "unsettled"})
    assert_that((code, outputs["comment-status"])).is_equal_to((0, "superseded"))


def test_finalizer_exports_the_notice_url(box: Sandbox, api: FakeGitHub) -> None:
    """The comment-url output names the notice the finalizer posted."""
    outputs, _ = _finalize(box, api, "failure")
    assert_that(outputs).contains_entry({"comment-status": "posted"})
    assert_that(outputs["comment-url"]).contains("#issuecomment-")


def test_bash_env_is_never_sourced(box: Sandbox, api: FakeGitHub) -> None:
    """An inherited BASH_ENV pointing into the workspace never runs."""
    marker = box.root / "bash-env-ran"
    hook = box.workspace / "hook.sh"
    hook.write_text(f"touch {marker}\n")
    hook.chmod(hook.stat().st_mode | stat.S_IEXEC)
    box.env["BASH_ENV"] = str(hook)
    box.env["ENV"] = str(hook)
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"status": "reviewed"})
    assert_that(marker.exists()).is_false()


@pytest.mark.parametrize(
    ("stamp", "expected", "posts"),
    [("4242:2", "superseded", False), ("4242:1", "not-owed", False)],
)
def test_late_finalizer_respects_delivery(
    box: Sandbox,
    api: FakeGitHub,
    stamp: str,
    expected: str,
    posts: bool,
) -> None:
    """A newer delivery stops a late finalizer; its own delivery means cleanup."""
    api.add_comment(_board(stamp))
    stale = api.add_comment(_notice("4000:1"))
    outputs, _ = _finalize(box, api, "failure")
    assert_that(outputs).contains_entry({"comment-status": expected})
    assert_that(bool(_posts(api))).is_equal_to(posts)
    if expected == "not-owed":
        assert_that([c["id"] for c in api.notices()]).does_not_contain(stale)


@pytest.mark.parametrize(
    ("board", "status"),
    [(False, "uncleared"), (True, "not-owed")],
)
def test_notice_author_alone_never_deletes(
    box: Sandbox,
    api: FakeGitHub,
    board: bool,
    status: str,
) -> None:
    """Only the viewer or a confirmed own comment verifies the posting account."""
    api.viewer = None
    stale = api.add_comment(_notice("4000:1"))
    box.scenario["board"] = board
    box.write_scenario()
    run = run_action(box, {**default_inputs(api), "notice-author": POSTER})
    assert_that(run.outputs).contains_entry({"comment-status": status})
    still_there = stale in [c["id"] for c in api.notices()]
    assert_that(still_there).is_equal_to(not board)


def test_spawn_never_logs_its_arguments(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Only the fixed label is printed, never the argument vector."""
    secret = f"tok-{secrets.token_hex(12)}"
    with (tmp_path / "out").open("wb") as sink:
        review.spawn(
            ["/bin/echo", secret],
            cwd=tmp_path,
            env={"PATH": "/usr/bin:/bin"},
            stdout=sink,
            label="echo",
        ).wait()
    printed = capsys.readouterr().out
    assert_that(printed).contains("Running echo.")
    assert_that(printed).does_not_contain(secret)
    assert_that(json.dumps(printed)).does_not_contain(secret)


def test_settle_after_own_delivery_clears_the_notice(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """A retried cleanup never keeps a failure beside this attempt's own board."""
    api.add_comment(_board("4242:1"))
    api.add_comment(_notice("4242:1", "this attempt"))
    api.add_comment(_notice("4000:1", "older run"))
    outputs, code = _finalize(box, api, "failure", **{"comment-status": "unsettled"})
    assert_that((code, outputs["comment-status"])).is_equal_to((0, "not-owed"))
    assert_that(api.notices()).is_empty()


def test_unsettled_publish_keeps_the_author_evidence(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """The live notice's URL survives a refused cleanup and verifies the author."""
    readme = (box.action_repo / "actions" / "review" / "README.md").read_text()
    assert_that(readme).contains("comment-url: ${{ steps.review.outputs.comment-url }}")
    api.viewer = None
    stale = api.add_comment(_notice("4000:1", "older run"))
    box.scenario["lintro"] = "crash"
    box.write_scenario()
    api.reject_deletes = 503
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"comment-status": "unsettled"})
    assert_that(run.outputs["comment-url"]).contains("#issuecomment-")
    api.reject_deletes = None
    outputs, code = _finalize(
        box,
        api,
        "failure",
        **{
            "comment-status": run.outputs["comment-status"],
            "comment-url": run.outputs["comment-url"],
        },
    )
    assert_that((code, outputs["comment-status"])).is_equal_to((0, "reconciled"))
    assert_that([c["id"] for c in api.notices()]).does_not_contain(stale)
    assert_that(api.notices()).is_length(1)


def test_viewerless_publish_checks_the_hinted_account_first(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """Without a verified login, a newer notice seen via the hint stops the POST."""
    api.viewer = None
    newer = api.add_comment(_notice("4242:2", "newer attempt"))
    box.scenario["lintro"] = "crash"
    box.write_scenario()
    run = run_action(box, {**default_inputs(api), "notice-author": POSTER})
    assert_that(run.outputs).contains_entry({"comment-status": "superseded"})
    assert_that(_posts(api)).is_empty()
    assert_that([c["id"] for c in api.notices()]).is_equal_to([newer])


def test_reused_notice_keeps_its_url_across_a_viewer_transition(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """The report finds its notice via the viewer; the finalizer has no viewer."""
    stale = api.add_comment(_notice("4000:1", "older run"))
    box.scenario["lintro"] = "notice-then-crash"
    box.write_scenario()
    api.reject_deletes = 503
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"comment-status": "unsettled"})
    assert_that(run.outputs["comment-url"]).contains("#issuecomment-")
    api.viewer = None
    api.reject_deletes = None
    outputs, code = _finalize(
        box,
        api,
        "failure",
        **{
            "comment-status": run.outputs["comment-status"],
            "comment-url": run.outputs["comment-url"],
        },
    )
    assert_that((code, outputs["comment-status"])).is_equal_to((0, "reconciled"))
    assert_that([c["id"] for c in api.notices()]).does_not_contain(stale)
    assert_that(api.notices()).is_length(1)
