"""``runtime: source``, the dogfood review's path through the action (#3883)."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess  # nosec B404 - a two-process shell tree for the supervisor
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest
from assertpy import assert_that

from actions.review import notice, review
from lintro.ai.review.attempt import ReviewAttempt
from tests.unit.review_action.harness import (
    ActionRun,
    Sandbox,
    default_inputs,
    run_action,
    sha,
    token,
)

_CHAIN = ["anthropic", "openai"]

#: Stands in for scripts/ci/run-ai-review.sh: records what it was given, then
#: writes the result the scenario asks for and exits with its status.
_WRAPPER = """#!/usr/bin/env bash
env >"{observed}"
pwd >"{observed}.cwd"
if [[ -n '{result}' ]]; then
	printf '%s' '{result}' >"$LINTRO_REVIEW_RESULT_FILE"
fi
exit {code}
"""


def _result(head: str, *, status: str, reason: str, code: int) -> str:
    return json.dumps(
        {
            "schema": 1,
            "attempt_id": "4242:1",
            "repository": "octo-org/widget",
            "pull_request": 7,
            "head_sha": head,
            "status": status,
            "reason": reason,
            "exit_code": code,
            "posting": "confirmed",
            "comment_kind": None,
            "comment_id": None,
            "comment_url": None,
        },
    )


def _trusted_action(box: Sandbox, *, code: int = 0, result: str = "") -> Path:
    """Put the action inside a workspace checked out at workflow_sha.

    Args:
        box: Sandbox.
        code: The stand-in wrapper's exit status.
        result: The result file it writes, or nothing.

    Returns:
        The action directory, as ``uses: ./actions/review`` resolves it.
    """
    shutil.copytree(box.action_repo, box.workspace, dirs_exist_ok=True)
    box.checkout(sha("base"))
    wrapper = box.workspace / review.SOURCE_WRAPPER
    wrapper.write_text(
        _WRAPPER.format(observed=box.root / "wrapper-env", result=result, code=code),
    )
    return box.workspace / "actions" / "review"


def _run(
    box: Sandbox,
    action: Path,
    *,
    env: dict[str, str] | None = None,
    inputs: dict[str, str] | None = None,
) -> ActionRun:
    return run_action(
        box,
        {**default_inputs(box.api), "runtime": "source", **(inputs or {})},
        action=action,
        env={**box.env, "LINTRO_REVIEW_CHAIN": json.dumps(_CHAIN), **(env or {})},
    )


def _wrapper_env(box: Sandbox) -> dict[str, str]:
    lines = (box.root / "wrapper-env").read_text().splitlines()
    return dict(line.split("=", 1) for line in lines if "=" in line)


def test_the_trusted_checkout_runs_its_own_wrapper(box: Sandbox) -> None:
    """uv.lock is synced outside the workspace and the wrapper gets an allowlist."""
    record = _result(box.api.head_sha, status="reviewed", reason="completed", code=0)
    action = _trusted_action(box, result=record)
    tokens = {"post-token": token("post"), "read-token": token("read")}

    run = _run(
        box,
        action,
        env={
            "CODEX_AUTH_JSON": token("codex"),
            "LINTRO_REVIEW_LANES": "{}",
            "REVIEW_REQUEST_MODE": "full",
            "UNRELATED_SECRET": token("other"),
            "PYTHONPATH": "/nonexistent",
        },
        inputs=tokens,
    )

    assert_that(run.failed).described_as(run.log).is_false()
    assert_that(run.outputs["status"]).is_equal_to("reviewed")
    assert_that(run.outputs).contains_entry(
        {"lintro-source": "source checkout"},
        {"lintro-version": "0.190.0"},
    )
    assert_that(run.summary).contains("Lintro 0.190.0 · source checkout\n")
    assert_that(run.summary).does_not_contain("runtime.json pins")
    sync = json.loads((box.root / "sync-argv.json").read_text())
    assert_that(sync[1:]).is_equal_to(
        ["sync", "--frozen", "--extra", "ai", "--project", str(box.workspace)],
    )
    seen = _wrapper_env(box)
    assert_that(seen["PR_NUMBER"]).is_equal_to("7")
    assert_that(seen["LINTRO_REVIEW_HEAD_SHA"]).is_equal_to(box.api.head_sha)
    assert_that(seen["LINTRO_REVIEW_RESULT_FILE"]).is_equal_to(
        run.outputs["result-path"],
    )
    assert_that(seen["GH_TOKEN"]).is_equal_to(tokens["read-token"])
    assert_that(seen["GITHUB_TOKEN"]).is_equal_to(tokens["post-token"])
    assert_that(seen["REVIEW_REQUEST_MODE"]).is_equal_to("full")
    assert_that(seen["LINTRO_CLI_BARE"]).is_equal_to("never")
    assert_that(seen).contains_key("CLAUDE_CODE_OAUTH_TOKEN", "CODEX_AUTH_JSON")
    assert_that(seen).does_not_contain_key("UNRELATED_SECRET")
    assert_that(seen).does_not_contain_key("PYTHONPATH")
    assert_that(seen["HOME"]).starts_with(str(box.runner_temp))
    assert_that(Path(seen["HOME"]).exists()).is_false()
    assert_that(seen["UV_PROJECT_ENVIRONMENT"]).starts_with(str(box.runner_temp))
    cwd = (box.root / "wrapper-env.cwd").read_text().strip()
    assert_that(cwd).is_equal_to(str(box.workspace.resolve()))
    assert_that(box.installer_env()).does_not_contain_key("CLAUDE_CODE_OAUTH_TOKEN")


@pytest.mark.parametrize(
    ("status", "reason", "code", "red"),
    [
        ("reviewed", "completed", 0, False),
        # A lane verdict or a degraded round: lintro succeeded, the wrapper
        # did not.
        ("reviewed", "completed", 1, True),
        ("no-review", "provider_unavailable", 1, True),
    ],
    ids=["reviewed", "contradicted", "no-review"],
)
def test_the_wrapper_exit_status_colours_the_check(
    box: Sandbox,
    status: str,
    reason: str,
    code: int,
    red: bool,
) -> None:
    """The action never overrides the wrapper's verdict."""
    result = _result(box.api.head_sha, status=status, reason=reason, code=code)

    run = _run(box, _trusted_action(box, code=code, result=result))

    assert_that(run.failed).described_as(run.log).is_equal_to(red)


def test_a_wrapper_that_records_nothing_and_fails_posts_one_notice(
    box: Sandbox,
) -> None:
    """A refusal or crash inside the wrapper still reaches the pull request."""
    run = _run(box, _trusted_action(box, code=1))

    assert_that(run.failed).is_true()
    assert_that(run.outputs["reason"]).is_equal_to("cli_crashed")
    assert_that(box.api.notices()).is_length(1)


def test_a_request_the_wrapper_skipped_stays_green_and_silent(box: Sandbox) -> None:
    """A clean exit with no result is a pull request no longer eligible."""
    run = _run(box, _trusted_action(box))

    assert_that(run.failed).described_as(run.log).is_false()
    assert_that(run.outputs["reason"]).is_equal_to("not_eligible")
    assert_that(box.api.writes()).is_empty()


@pytest.mark.parametrize("outcome", ["timeout", "cancelled"])
def test_a_stopped_wrapper_is_red_even_after_a_delivered_review(outcome: str) -> None:
    """A killed job was red; a stopped wrapper has not run its lane verdicts."""
    delivered = {
        "status": "reviewed",
        "reason": "completed",
        "exit_code": 0,
        "posting": "confirmed",
    }
    state = {"runtime": "source", "outcome": outcome, "phase": "run"}

    verdict = notice.decide(state, delivered, blocking=True)

    assert_that(verdict.red).is_true()


def test_a_downloaded_action_cannot_use_the_source_runtime(box: Sandbox) -> None:
    """Only the workflow_sha checkout may supply the code that runs."""
    run = _run(box, box.action_repo / "actions" / "review")

    assert_that(run.outputs["reason"]).is_equal_to("unsupported_runtime")
    assert_that((box.root / "sync-argv.json").exists()).is_false()
    assert_that((box.root / "wrapper-env").exists()).is_false()


@pytest.mark.parametrize(
    ("env", "inputs", "reason"),
    [
        ({"KIMI_API_KEY": "other"}, {}, "competing_credential"),
        (dict.fromkeys(["CLAUDE_CODE_OAUTH_TOKEN"], ""), {}, "no_credential"),
        ({"LINTRO_REVIEW_CHAIN": '["openai"]'}, {}, "invalid_input"),
        ({"LINTRO_REVIEW_CHAIN": ""}, {}, "invalid_input"),
        ({}, {"mode": "full"}, "invalid_input"),
        ({}, {"comment": "false"}, "invalid_input"),
        ({}, {"runtime": "head"}, "invalid_input"),
    ],
    ids=[
        "outside-chain",
        "active-lane-absent",
        "chain-led-by-another",
        "no-chain",
        "mode",
        "comment-off",
        "unknown-runtime",
    ],
)
def test_source_runtime_refusals(
    box: Sandbox,
    env: dict[str, str],
    inputs: dict[str, str],
    reason: str,
) -> None:
    """The chain widens which credentials may be present, and nothing else."""
    run = _run(box, _trusted_action(box), env=env, inputs=inputs)

    assert_that(run.outputs["reason"]).described_as(run.log).is_equal_to(reason)
    assert_that((box.root / "wrapper-env").exists()).is_false()


@pytest.mark.skipif(not Path("/bin/ps").exists(), reason="needs /bin/ps")
def test_leader_first_lets_the_wrapper_shut_its_children_down(tmp_path: Path) -> None:
    """The wrapper gets TERM while its child still runs, so it can persist."""
    seen = tmp_path / "child-alive"
    started = tmp_path / "started"
    script = (
        "sleep 30 & child=$!\n"
        f"trap 'kill -0 $child && touch {seen}; kill $child; exit 0' TERM\n"
        f"touch {started}\n"
        "wait $child\n"
    )
    process = subprocess.Popen(  # nosec B603 - fixed script, shell=False
        ["/bin/bash", "-c", script],
        start_new_session=True,
        env={"PATH": os.environ["PATH"]},
    )
    deadline = time.monotonic() + 10
    while not started.exists():
        assert_that(time.monotonic()).is_less_than(deadline)
        time.sleep(0.05)

    review.stop_tree(process, tmp_path, grace=5, leader_first=True)

    assert_that(seen.exists()).is_true()
    assert_that(process.returncode).is_equal_to(0)


#: A wrapper whose behaviour differs per attempt: it logs the head it is
#: bound to, then plays the next entry of the plan (the last one repeats).
_PLAYS = textwrap.dedent(
    """\
    import json, os, sys
    heads, plan = {heads!r}, {plan!r}
    bound = os.environ["LINTRO_REVIEW_HEAD_SHA"]
    with open(heads, "a") as handle:
        handle.write(bound + "\\n")
    play = plan[min(len(open(heads).read().split()), len(plan)) - 1]
    record = {{
        "schema": 1, "attempt_id": "4242:1", "repository": "octo-org/widget",
        "pull_request": 7, "head_sha": bound, "status": "reviewed",
        "reason": "completed", "exit_code": 0, "posting": "confirmed",
        "comment_kind": "sticky", "comment_id": None, "comment_url": None,
    }}
    if play == "moved-at-collection":
        record.update(status="no-review", reason="pr-head-moved", exit_code=2,
                      head_sha="f" * 40, posting="not-attempted", comment_kind=None)
    if play == "post-refused":
        record.update(posting="failed", comment_kind=None)
    if play.startswith("undelivered:"):
        record.update(posting=play.split(":")[1])
    with open(os.environ["LINTRO_REVIEW_RESULT_FILE"], "w") as handle:
        json.dump(record, handle)
    # lintro exits 0 when only the post failed.
    sys.exit(0 if play == "reviewed" or play.startswith("undelivered:") else 1)
    """,
)


def _requested(box: Sandbox, mode: str, *plan: str) -> ActionRun:
    """Run a review requested by comment against a wrapper following *plan*."""
    action = _trusted_action(box)
    script = box.root / "plays.py"
    script.write_text(_PLAYS.format(heads=str(box.root / "heads"), plan=list(plan)))
    (box.workspace / review.SOURCE_WRAPPER).write_text(
        f'#!/usr/bin/env bash\nexec "{sys.executable}" "{script}"\n',
    )
    return _run(box, action, env={"REVIEW_REQUEST_MODE": mode})


def _heads(box: Sandbox) -> list[str]:
    path = box.root / "heads"
    return path.read_text().split() if path.exists() else []


def _dropped(box: Sandbox) -> list[str]:
    return [
        comment["body"]
        for comment in box.api.comments
        if comment["body"].startswith(notice.DROPPED_MARKER)
    ]


@pytest.mark.parametrize("mode", ["full", "paths"])
@pytest.mark.parametrize("move_after", [0, 1], ids=["preflight", "before-launch"])
def test_a_requested_review_follows_a_head_that_moved_before_launch(
    box: Sandbox,
    mode: str,
    move_after: int,
) -> None:
    """The requested scope runs on the new head instead of vanishing."""
    box.api.move_after, box.api.moved_sha = move_after, sha("pushed")

    run = _requested(box, mode, "reviewed")

    assert_that(run.failed).described_as(run.log).is_false()
    assert_that(run.outputs["status"]).described_as(run.log).is_equal_to("reviewed")
    assert_that(_heads(box)).is_equal_to([sha("pushed")])
    assert_that(_dropped(box)).is_empty()


@pytest.mark.parametrize("first", ["moved-at-collection", "post-refused"])
def test_a_requested_review_overtaken_while_running_is_run_again(
    box: Sandbox,
    first: str,
) -> None:
    """Nothing is posted for the old head; the next attempt binds the new one."""
    old = box.api.head_sha
    box.api.move_after, box.api.moved_sha = 2, sha("pushed")

    run = _requested(box, "full", first, "reviewed")

    assert_that(run.failed).described_as(run.log).is_false()
    assert_that(run.outputs["status"]).is_equal_to("reviewed")
    assert_that(_heads(box)).is_equal_to([old, sha("pushed")])
    assert_that(box.api.writes()).is_empty()


@pytest.mark.parametrize(
    ("mode", "command"),
    [("full", "`@lintro review`"), ("paths", "`@lintro review <path...>`")],
)
def test_a_head_that_keeps_moving_is_reported_on_the_pull_request(
    box: Sandbox,
    mode: str,
    command: str,
) -> None:
    """The retries are bounded, then the request fails in the open."""
    box.api.move_after, box.api.keeps_moving = 1, True

    run = _requested(box, mode, "moved-at-collection")

    assert_that(run.failed).described_as(run.log).is_true()
    assert_that(run.outputs["reason"]).is_equal_to("request_overtaken")
    assert_that(run.outputs["comment-status"]).is_equal_to("posted")
    assert_that(_heads(box)).is_length(3)
    assert_that(_dropped(box)).is_length(1)
    assert_that(_dropped(box)[0]).contains(command)
    # Not a failure notice, which the push run's board would retire.
    assert_that(box.api.notices()).is_empty()


def _posting_after(status: int) -> str:
    """Return what lintro records when GitHub answers the sticky with *status*."""
    attempt = ReviewAttempt(repository=None, pull_request=7, posting="not-attempted")
    attempt.publication(
        kind="sticky",
        comment_id=None,
        comment_url=None,
        status=status,
    )
    return attempt.posting


@pytest.mark.parametrize("status", [422, 503])
@pytest.mark.parametrize(
    ("mode", "command"),
    [
        ("full", "Comment `@lintro review` to request it again."),
        (
            "paths",
            "Comment `@lintro review <path...>` with the same paths to request"
            " it again.",
        ),
    ],
)
def test_a_failed_post_after_retargeting_is_red_and_asks_for_the_command(
    box: Sandbox,
    mode: str,
    command: str,
    status: int,
) -> None:
    """A push cannot restore a requested scope, so the check must not be green."""
    old = box.api.head_sha
    box.api.move_after, box.api.moved_sha = 2, sha("pushed")
    play = f"undelivered:{_posting_after(status)}"

    run = _requested(box, mode, "moved-at-collection", play)

    assert_that(_heads(box)).is_equal_to([old, sha("pushed")])
    assert_that(run.failed).described_as(run.log).is_true()
    assert_that(run.outputs["comment-status"]).is_equal_to("posted")
    assert_that(box.api.notices()).is_length(1)
    body = box.api.notices()[0]["body"]
    assert_that(body).contains(command)
    assert_that(body).does_not_contain("Push a commit")
    assert_that(run.log).contains(command)


@pytest.mark.parametrize("mode", ["", "delta"])
def test_a_delta_round_overtaken_stays_with_the_newer_run(
    box: Sandbox,
    mode: str,
) -> None:
    """A push review and ``@lintro review delta`` are covered by the push run."""
    box.api.move_after, box.api.moved_sha = 1, sha("pushed")

    run = _requested(box, mode, "reviewed")

    assert_that(run.failed).described_as(run.log).is_false()
    assert_that(run.outputs["reason"]).is_equal_to("superseded")
    assert_that(_heads(box)).is_empty()
    assert_that(box.api.writes()).is_empty()


@pytest.mark.parametrize("runtime", ["release", "source"])
@pytest.mark.parametrize("outcome", ["timeout", "cancelled"])
def test_a_moved_head_does_not_turn_a_stopped_review_green(
    runtime: str,
    outcome: str,
) -> None:
    """Superseded never overrides the red of a deadline or a cancellation."""
    moved = {"status": "no-review", "reason": "pr-head-moved", "exit_code": 2}
    state = {"runtime": runtime, "outcome": outcome, "phase": "run"}

    verdict = notice.decide(state, moved, blocking=True)

    assert_that(verdict.red).is_true()
    assert_that(verdict.reason).is_equal_to(f"cli_{outcome}")


def test_a_cancel_seen_as_the_review_exits_is_not_swallowed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A signal in the same poll tick as the exit still reports a cancellation."""
    process = subprocess.Popen(  # nosec B603 - fixed script, shell=False
        ["/bin/bash", "-c", "exit 0"],
        start_new_session=True,
    )
    wait = process.wait

    def wait_then_cancel(timeout: float | None = None) -> int:
        code = wait(timeout=10)
        signal.raise_signal(signal.SIGTERM)
        return code

    monkeypatch.setattr(process, "wait", wait_then_cancel)

    outcome = review.supervise(process, tmp_path, seconds=60.0)

    assert_that(outcome).is_equal_to("cancelled")
    assert_that(process.returncode).is_equal_to(0)


@pytest.mark.skipif(not Path("/bin/ps").exists(), reason="needs /bin/ps")
@pytest.mark.parametrize("leader_first", [False, True])
@pytest.mark.parametrize(
    "deadline",
    [60.0, 0.2],
    ids=["cancel", "cancel-during-deadline-stop"],
)
def test_a_cancel_stops_the_tree_inside_the_runner_window(
    tmp_path: Path,
    leader_first: bool,
    deadline: float,
) -> None:
    """The 30 s deadline grace never applies to a cancelled step."""
    started = tmp_path / "started"
    process = subprocess.Popen(  # nosec B603 - fixed script, shell=False
        ["/bin/bash", "-c", f"trap '' TERM INT; touch {started}; sleep 60"],
        start_new_session=True,
        env={"PATH": os.environ["PATH"]},
    )
    while not started.exists():
        time.sleep(0.05)
    cancel = threading.Timer(1.0, os.kill, (os.getpid(), signal.SIGTERM))
    cancel.start()
    began = time.monotonic()

    outcome = review.supervise(
        process,
        tmp_path,
        seconds=deadline,
        leader_first=leader_first,
    )

    cancel.join()
    assert_that(outcome).is_equal_to("cancelled")
    assert_that(time.monotonic() - began).is_less_than(8.0)
    assert_that(process.returncode).is_equal_to(-signal.SIGKILL)


def _report_requested(
    box: Sandbox,
    record: str,
    *,
    notify: bool = True,
    comment: str = "true",
) -> tuple[int, str]:
    """Run the report step alone over a requested review's records.

    Args:
        box: Sandbox.
        record: The result file the attempt left.
        notify: Whether preflight allowed a notice.
        comment: The ``comment`` input.

    Returns:
        The report's exit status and its step outputs.
    """
    work = box.runner_temp / "lintro-review-action"
    work.mkdir()
    state = {
        "nonce": "n",
        "runtime": "source",
        "request": "full",
        "outcome": "finished",
        "phase": "run",
        "returncode": 0,
        "notify": notify,
    }
    (work / "state.json").write_text(json.dumps(state))
    (work / "result.json").write_text(record)
    out = box.root / "report-out"
    env = {
        **box.env,
        "PREFLIGHT_NONCE": "n",
        "GITHUB_OUTPUT": str(out),
        "GITHUB_STEP_SUMMARY": str(box.root / "report-summary"),
        "INPUT_REPOSITORY": "octo-org/widget",
        "INPUT_PR_NUMBER": "7",
        "INPUT_EXPECTED_HEAD_SHA": box.api.head_sha,
        "INPUT_COMMENT": comment,
        "INPUT_POST_TOKEN": token("post"),
    }
    return notice.report(env), out.read_text()


@pytest.mark.parametrize(
    ("notify", "comment", "status"),
    [(True, "false", "disabled"), (False, "true", "skipped")],
    ids=["comment-off", "may-not-post"],
)
def test_an_overtaken_request_that_may_not_comment_is_red_and_silent(
    box: Sandbox,
    notify: bool,
    comment: str,
    status: str,
) -> None:
    """The dropped comment obeys the same permission as every other write."""
    record = _result(sha("pushed"), status="reviewed", reason="completed", code=0)

    code, outputs = _report_requested(box, record, notify=notify, comment=comment)

    assert_that(code).is_equal_to(1)
    assert_that(outputs).contains(
        "reason=request_overtaken\n",
        f"comment-status={status}\n",
    )
    assert_that(box.api.requests).is_empty()


def test_a_delivered_request_that_goes_red_does_not_ask_again(
    box: Sandbox,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A refused notice cleanup is not a reason to request another review."""
    box.api.add_comment(f"{notice.MARKER}\n<!-- attempt_id: 4000:1 -->\nstale")
    box.api.reject_deletes = 403
    record = json.loads(
        _result(box.api.head_sha, status="reviewed", reason="completed", code=0),
    )
    record["comment_kind"] = "sticky"

    code, outputs = _report_requested(box, json.dumps(record))

    printed = capsys.readouterr().out
    assert_that(code).is_equal_to(1)
    assert_that(outputs).contains("comment-status=uncleared\n")
    assert_that(printed).contains("::error title=lintro review::")
    assert_that(printed).does_not_contain("`@lintro review`")
