"""Round 2 trust boundaries: interpreter, tools, target verification, HOME (#3663)."""

from __future__ import annotations

import base64
import json
import stat
from pathlib import Path

import pytest
from assertpy import assert_that

from actions.review import notice, review
from tests.unit.review_action.harness import (
    MARKER,
    FakeGitHub,
    Sandbox,
    default_inputs,
    run_action,
    sha,
    token,
)


def _plant(directory: Path, name: str, marker: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    planted = directory / name
    planted.write_text(f"#!/bin/sh\ntouch {marker}\nexit 0\n")
    planted.chmod(planted.stat().st_mode | stat.S_IEXEC)


def test_workspace_interpreter_and_shell_never_run(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """A workspace python3 and bash first on PATH never execute (r4941053326)."""
    marker = box.root / "planted-ran"
    planted = box.workspace / "bin"
    for name in ("python3", "bash", "sh"):
        _plant(planted, name, marker)
    box.env["PATH"] = f"{planted}:{box.env['PATH']}"
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"status": "reviewed"})
    assert_that(marker.exists()).is_false()


def test_tool_symlinked_back_into_the_workspace_is_refused(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """A PATH entry outside the workspace cannot link a tool back into it."""
    marker = box.root / "planted-ran"
    _plant(box.workspace / "tools", "gh", marker)
    outside = box.root / "linked-bin"
    outside.mkdir()
    (outside / "gh").symlink_to(box.workspace / "tools" / "gh")
    box.env["PATH"] = f"{outside}:{box.env['PATH']}"
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"reason": "workspace_tool"})
    assert_that(run.returncodes).contains_entry({"report": 1})
    assert_that(box.observed()).is_none()
    assert_that(marker.exists()).is_false()


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("moved", "target_mismatch"),
        ("issue", "target_unreadable"),
        ("null-head", "target_unreadable"),
        ("redirect", "target_unreadable"),
    ],
)
def test_target_is_verified_before_any_refusal_notice(
    box: Sandbox,
    api: FakeGitHub,
    change: str,
    reason: str,
) -> None:
    """With the old runtime pin, an unverified target still gets no notice."""
    box.set_lintro_pin("0.188.2")
    inputs = default_inputs(api)
    if change == "moved":
        inputs["expected-head-sha"] = sha("older")
    elif change == "issue":
        api.pull_status = 404
    elif change == "null-head":
        api.null_head = True
    else:
        api.redirect_pulls = True
    run = run_action(box, inputs)
    assert_that(run.outputs).contains_entry(
        {"reason": reason},
        {"comment-status": "skipped"},
    )
    assert_that(api.writes()).is_empty()
    assert_that([r.path for r in api.requests]).does_not_contain("/capture")


def test_head_moving_after_preflight_supersedes_the_run(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """A head that moves during install is caught before the credential binds."""
    api.move_after = 1
    api.moved_sha = sha("newer")
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry(
        {"status": "skipped"},
        {"reason": "superseded"},
        {"comment-status": "superseded"},
    )
    assert_that(box.observed()).is_none()
    assert_that(api.writes()).is_empty()
    assert_that(run.returncodes).contains_entry({"report": 0})


def test_head_moving_before_report_leaves_the_new_notice(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """The report step re-reads the head before it clears or posts anything."""
    newer = api.add_comment(f"{MARKER}\n<!-- attempt_id: 4243:1 -->\nnewer head")
    api.move_after = 2
    api.moved_sha = sha("newer")
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"comment-status": "superseded"})
    assert_that([c["id"] for c in api.notices()]).contains(newer)
    assert_that(api.writes()).is_empty()


@pytest.mark.parametrize("play", ["head-moved", "other-head"])
def test_result_for_another_head_is_superseded(
    box: Sandbox,
    api: FakeGitHub,
    play: str,
) -> None:
    """The CLI's moved-head refusal and a foreign result head both write nothing."""
    if play == "head-moved":
        box.scenario["lintro"] = "head-moved"
    else:
        box.scenario["head"] = sha("other")
    box.write_scenario()
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry(
        {"reason": "superseded"},
        {"comment-status": "superseded"},
    )
    assert_that(api.notices()).is_empty()
    assert_that((box.observed() or {})["argv"]).contains(
        "--expect-head-sha",
        api.head_sha,
    )


def test_unverifiable_head_in_report_writes_nothing(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """A null head at report time fails red and changes no comment."""
    box.scenario["lintro"] = "crash"
    box.write_scenario()
    run_env = run_action(box, default_inputs(api)).step_env["report"]
    api.null_head = True
    api.requests.clear()
    out = box.root / "report-out"
    assert_that(notice.report({**run_env, "GITHUB_OUTPUT": str(out)})).is_equal_to(1)
    assert_that(out.read_text()).contains("comment-status=unverified")
    assert_that(api.writes()).is_empty()


def test_review_home_is_fresh_and_removed(box: Sandbox, api: FakeGitHub) -> None:
    """The review HOME is not the installer's and is gone after the run."""
    run_action(box, default_inputs(api))
    installer_home = (box.installer_env() or {})["HOME"]
    review_home = ((box.observed() or {})["env"])["HOME"]
    assert_that(review_home).is_not_equal_to(installer_home)
    assert_that(Path(review_home).exists()).is_false()
    assert_that(Path(installer_home).exists()).is_true()


def test_spawn_failure_still_removes_the_session(box: Sandbox, api: FakeGitHub) -> None:
    """A missing executable at spawn leaves no credential file behind."""
    session = {"tokens": {"access_token": token("codex")}}
    del box.env["CLAUDE_CODE_OAUTH_TOKEN"]
    box.env["CODEX_AUTH_JSON"] = base64.b64encode(json.dumps(session).encode()).decode()
    inputs = {**default_inputs(api), "lane": "openai"}
    first = run_action(box, inputs)
    work = box.runner_temp / "lintro-review-action"
    state = json.loads((work / "state.json").read_text())
    state.update(outcome="installed", phase="install")
    (work / "state.json").write_text(json.dumps(state))
    (work / "bin" / "lintro").unlink()
    assert_that(review.run(first.step_env["run"])).is_zero()
    recorded = json.loads((work / "state.json").read_text())
    assert_that(recorded["outcome"]).is_equal_to("spawn-failed")
    assert_that(sorted(p.name for p in work.glob("review-home-*"))).is_empty()
    assert_that(list(work.rglob("auth.json"))).is_empty()


def test_home_removal_failure_is_surfaced(tmp_path: Path) -> None:
    """A HOME that cannot be removed marks the state and turns the check red."""
    home = tmp_path / "locked" / "review-home"
    (home / ".codex").mkdir(parents=True)
    (home / ".codex" / "auth.json").write_text("{}")
    (tmp_path / "locked").chmod(0o500)
    state = review.State(nonce="n")
    try:
        review.remove_home(home, state)
    finally:
        (tmp_path / "locked").chmod(0o700)
    assert_that(state.cleanup_error).is_true()
    verdict_env = {
        "RUNNER_TEMP": str(tmp_path),
        "PREFLIGHT_NONCE": "n",
        "GITHUB_OUTPUT": str(tmp_path / "out"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "INPUT_COMMENT": "false",
    }
    work = tmp_path / "lintro-review-action"
    work.mkdir()
    payload = {"nonce": "n", "outcome": "superseded", "cleanup_error": True}
    (work / "state.json").write_text(json.dumps(payload))
    assert_that(notice.report(verdict_env)).is_equal_to(1)
    assert_that((tmp_path / "summary").read_text()).contains(
        "| Credential home removed | no |",
    )


@pytest.mark.parametrize(
    "layout",
    ["depth-four", "node-modules", "symlinked-dir", "symlinked-head", "unreadable"],
)
def test_workspace_layouts_that_cannot_be_verified(
    box: Sandbox,
    api: FakeGitHub,
    layout: str,
) -> None:
    """Deep, hidden, linked and unreadable layouts are refused, not skipped."""
    head = api.head_sha
    locked = box.workspace / "locked"
    if layout == "depth-four":
        box.checkout(head, where="a/b/c/d")
    elif layout == "node-modules":
        box.checkout(head, where="node_modules/pkg")
    elif layout == "symlinked-dir":
        box.checkout(head, where="../elsewhere")
        (box.workspace / "linked").symlink_to(box.root / "elsewhere")
    elif layout == "symlinked-head":
        box.checkout(box.env["GITHUB_WORKFLOW_SHA"])
        real = box.root / "real-head"
        real.write_text(f"{box.env['GITHUB_WORKFLOW_SHA']}\n")
        (box.workspace / ".git" / "HEAD").unlink()
        (box.workspace / ".git" / "HEAD").symlink_to(real)
    else:
        locked.mkdir()
        locked.chmod(0)
    try:
        run = run_action(box, default_inputs(api))
    finally:
        if locked.exists():
            locked.chmod(0o700)
    assert_that(run.outputs).contains_entry({"reason": "workspace_checkout"})
    assert_that(box.observed()).is_none()


@pytest.mark.parametrize("event", ["workflow_dispatch", "pull_request", "push"])
def test_untrusted_events(box: Sandbox, api: FakeGitHub, event: str) -> None:
    """Dispatch can select any ref, so it is refused with the PR-code events."""
    box.env["GITHUB_EVENT_NAME"] = event
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"reason": "untrusted_event"})
    assert_that(box.observed()).is_none()


def test_redirect_never_carries_the_token(box: Sandbox, api: FakeGitHub) -> None:
    """The client refuses redirects, so the Authorization header goes nowhere else."""
    api.redirect_pulls = True
    client = notice.GitHub(env=box.env, token=token("post"))
    target = notice.Target(
        repository="octo-org/widget",
        pr_number=7,
        head_sha=api.head_sha,
        attempt_id="4242:1",
    )
    assert_that(notice.verify_pull(client, target).state).is_equal_to("unverifiable")
    assert_that([r.path for r in api.requests]).does_not_contain("/capture")
