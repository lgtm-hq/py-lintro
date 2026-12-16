"""The caller's finalizer: no checkout, no lintro, one notice (#3663, lgtm-ci#1857)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from assertpy import assert_that

from tests.unit.review_action.harness import (
    ACTION_DIR,
    MARKER,
    REPOSITORY,
    FakeGitHub,
    Sandbox,
    default_inputs,
    run_action,
    sha,
    token,
)

RUN_URL = f"https://github.com/{REPOSITORY}/actions/runs/4242"


def _bare_finalizer(root: Path) -> Path:
    """Copy only what the runner downloads for the finalizer: no lintro, no repo.

    Args:
        root: Empty directory.

    Returns:
        The finalizer action directory.
    """
    action = root / "download" / "finalize"
    action.mkdir(parents=True)
    shutil.copy(ACTION_DIR / "finalize" / "action.yml", action)
    shutil.copy(ACTION_DIR / "notice.py", action.parent)
    return action


def _finalize(
    box: Sandbox,
    api: FakeGitHub,
    job_result: str,
    **extra: str,
) -> tuple[dict[str, str], int]:
    action = _bare_finalizer(box.root)
    env = {
        "PATH": box.env["PATH"],
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_RUN_ID": "4242",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_API_URL": api.url,
        "GITHUB_GRAPHQL_URL": f"{api.url}/graphql",
        "GITHUB_TOKEN": token("post"),
        "GITHUB_WORKSPACE": str(box.workspace),
        "RUNNER_TEMP": str(box.runner_temp),
    }
    inputs = {
        "job-result": job_result,
        "repository": REPOSITORY,
        "pr-number": "7",
        "expected-head-sha": api.head_sha,
        "run-url": RUN_URL,
        **extra,
    }
    run = run_action(box, inputs, action=action, env=env)
    return run.outputs, run.returncodes["finalize"]


@pytest.mark.parametrize("job_result", ["failure", "cancelled"])
def test_job_loss_posts_one_notice(
    box: Sandbox,
    api: FakeGitHub,
    job_result: str,
) -> None:
    """A review job that died before reporting gets the notice, with no checkout."""
    outputs, code = _finalize(box, api, job_result)
    assert_that(code).is_zero()
    assert_that(outputs).contains_entry({"comment-status": "posted"})
    assert_that(api.notices()).is_length(1)
    body = api.notices()[0]["body"]
    assert_that(body.splitlines()[:3]).is_equal_to(
        [
            MARKER,
            "<!-- attempt_id: 4242:1 -->",
            "## Latest review attempt did not complete",
        ],
    )
    assert_that(body).contains(f"`{job_result}`", RUN_URL, api.head_sha)
    assert_that(list((box.workspace).iterdir())).is_empty()


def test_reads_no_pull_request_content(box: Sandbox, api: FakeGitHub) -> None:
    """Only the head SHA, the viewer and this account's comments are read."""
    _finalize(box, api, "failure")
    paths = {(r.method, r.path) for r in api.requests}
    assert_that(paths).is_subset_of(
        {
            ("GET", f"/repos/{REPOSITORY}/pulls/7"),
            ("POST", "/graphql"),
            ("GET", f"/repos/{REPOSITORY}/issues/7/comments"),
            ("POST", f"/repos/{REPOSITORY}/issues/7/comments"),
        },
    )


def test_in_job_notice_is_reconciled_not_doubled(box: Sandbox, api: FakeGitHub) -> None:
    """The fallback step's notice for this attempt satisfies the finalizer."""
    box.scenario["lintro"] = "crash"
    box.write_scenario()
    run_action(box, default_inputs(api))
    outputs, _ = _finalize(box, api, "failure")
    assert_that(outputs).contains_entry({"comment-status": "reconciled"})
    assert_that(api.notices()).is_length(1)
    assert_that(api.notices()[0]["body"]).contains("lintro exited without recording")


@pytest.mark.parametrize(
    ("job_result", "comment_status"),
    [("success", ""), ("skipped", ""), ("failure", "posted"), ("failure", "not-owed")],
)
def test_nothing_owed_means_no_call(
    box: Sandbox,
    api: FakeGitHub,
    job_result: str,
    comment_status: str,
) -> None:
    """A settled or successful job makes no request at all."""
    outputs, code = _finalize(
        box,
        api,
        job_result,
        **{"comment-status": comment_status},
    )
    assert_that(code).is_zero()
    assert_that(outputs).contains_entry({"comment-status": "not-owed"})
    assert_that(api.requests).is_empty()


def test_superseded_run_stays_quiet(box: Sandbox, api: FakeGitHub) -> None:
    """When the head moved, the newer run owns the notice."""
    api.head_sha = sha("newer")
    outputs, code = _finalize(
        box,
        api,
        "cancelled",
        **{"expected-head-sha": sha("head")},
    )
    assert_that(code).is_zero()
    assert_that(outputs).contains_entry({"comment-status": "superseded"})
    assert_that(api.writes()).is_empty()


def test_rejected_post_fails_the_finalizer(box: Sandbox, api: FakeGitHub) -> None:
    """A notice GitHub refused is a red finalizer, not a silent pass."""
    api.reject_posts = 422
    outputs, code = _finalize(box, api, "failure")
    assert_that(code).is_equal_to(1)
    assert_that(outputs).contains_entry({"comment-status": "failed"})


@pytest.mark.parametrize(
    "override",
    [
        {"job-result": "timed_out"},
        {"repository": "octo-org/elsewhere"},
        {"pr-number": "x"},
    ],
)
def test_invalid_inputs_are_refused(
    box: Sandbox,
    api: FakeGitHub,
    override: dict[str, str],
) -> None:
    """Bad inputs exit 2 before any request."""
    job_result = override.pop("job-result", "failure")
    outputs, code = _finalize(box, api, job_result, **override)
    assert_that(code).is_equal_to(2)
    assert_that(outputs).contains_entry({"comment-status": "invalid"})
    assert_that(api.requests).is_empty()


def test_finalizer_imports_nothing_from_lintro() -> None:
    """The finalizer's script is standard library only."""
    source = (ACTION_DIR / "notice.py").read_text(encoding="utf-8")
    imports = [
        line
        for line in source.splitlines()
        if line.startswith(("import ", "from ")) and "__future__" not in line
    ]
    assert_that(" ".join(imports)).does_not_contain("lintro")
    assert_that(imports).is_not_empty()
