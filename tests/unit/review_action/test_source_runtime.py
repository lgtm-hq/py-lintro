"""``runtime: source``, the dogfood review's path through the action (#3883)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404 - a two-process shell tree for the supervisor
import time
from pathlib import Path

import pytest
from assertpy import assert_that

from actions.review import notice, review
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
