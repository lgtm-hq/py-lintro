"""Contract over actions/review/action.yml and its finalizer (#3663)."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
import yaml
from assertpy import assert_that

from actions.review import notice, review
from lintro.ai.review.github_constants import FAILURE_NOTICE_MARKER
from lintro.ai.review.github_errors import format_failure_notice
from tests.unit.review_action.harness import (
    ACTION_DIR,
    REPO_ROOT,
    FakeGitHub,
    Sandbox,
    default_inputs,
    run_action,
)

_PR_WORKFLOW = (REPO_ROOT / ".github/workflows/review-action-pr.yml").read_text(
    encoding="utf-8",
)
_PR_JOB = yaml.safe_load(_PR_WORKFLOW)["jobs"]["fault"]

_SCRIPT_STEP = re.compile(
    r'(?:exec )?/usr/bin/python3 -I -S "\$GITHUB_ACTION_PATH/(?:\.\./)?(review|notice)\.py"'
    r" [a-z]+",
)
_SHELL = "/bin/bash --noprofile --norc -eo pipefail {0}"


def _spec(name: str = "action.yml") -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(
        (ACTION_DIR / name).read_text(encoding="utf-8"),
    )
    return data


def _steps(name: str = "action.yml") -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = _spec(name)["runs"]["steps"]
    return steps


def test_inputs_and_outputs() -> None:
    """The public interface is exactly the issue's, with no credential input."""
    spec = _spec()
    assert_that(set(spec["inputs"])).is_equal_to(
        {
            "repository",
            "pr-number",
            "expected-head-sha",
            "lane",
            "model",
            "max-cost-usd",
            "pr-budget-usd",
            "mode",
            "paths",
            "blocking",
            "comment",
            "read-token",
            "post-token",
            "notice-author",
            "timeout-minutes",
            "runtime",
        },
    )
    assert_that(set(spec["outputs"])).is_equal_to(
        {
            "status",
            "reason",
            "exit-code",
            "comment-status",
            "comment-url",
            "result-path",
            "lintro-version",
            "lintro-source",
        },
    )
    for output in spec["outputs"].values():
        assert_that(output["value"]).starts_with("${{ steps.report.outputs.")
    lowered = " ".join(spec["inputs"]).lower()
    for word in ("oauth", "api-key", "auth-json", "credential"):
        assert_that(lowered).does_not_contain(word)


@pytest.mark.parametrize("name", ["action.yml", "finalize/action.yml"])
def test_no_inline_shell_and_pinned_actions(name: str) -> None:
    """Each run step is one absolute, hook-free script call; actions are pinned.

    Neither the shell nor the interpreter is looked up on ``PATH``, so a
    workspace ``bash`` or ``python3`` can never run with the credential.
    """
    for step in _steps(name):
        if "uses" in step:
            assert_that(step["uses"]).matches(r"^[\w.-]+/[\w.-]+@[0-9a-f]{40}$")
            continue
        assert_that(step["shell"]).is_equal_to(_SHELL)
        assert_that(_SCRIPT_STEP.fullmatch(step["run"].strip())).is_not_none()
        assert_that(step["run"]).does_not_contain("${{")
    text = (ACTION_DIR / name).read_text(encoding="utf-8")
    assert_that(text).does_not_contain("pip install")


def test_credentials_reach_only_preflight_and_review() -> None:
    """Every other step blanks every credential name."""
    for step in _steps():
        env = step.get("env") or {}
        if step.get("id") in {"preflight", "run"}:
            for name in review.CREDENTIAL_VARIABLES:
                assert_that(env).does_not_contain_key(name)
            continue
        for name in review.CREDENTIAL_VARIABLES:
            assert_that(env).described_as(step.get("name")).contains_entry({name: ""})


def test_tokens_reach_only_the_steps_that_use_them() -> None:
    """The installer sees no token; the report sees only the post token."""
    steps = {step.get("id"): step.get("env") or {} for step in _steps()}
    for name in ("INPUT_READ_TOKEN", "INPUT_POST_TOKEN"):
        assert_that(steps["install"]).does_not_contain_key(name)
    assert_that(steps["report"]).contains_key("INPUT_POST_TOKEN")
    assert_that(steps["report"]).does_not_contain_key("INPUT_READ_TOKEN")


def test_final_step_always_reports() -> None:
    """The notice step runs last and on every outcome."""
    last = _steps()[-1]
    assert_that(last["id"]).is_equal_to("report")
    assert_that(last["if"]).is_equal_to("always()")
    assert_that(last["run"]).contains('notice.py" report')


def test_credential_names_cover_the_manifest() -> None:
    """Every credential a lane binds is a name the action knows and blanks."""
    lanes = json.loads(review.LANES_MANIFEST.read_text(encoding="utf-8"))["lanes"]
    for row in lanes.values():
        for key in ("credential_secret", "credential_env", "credential_source_env"):
            if row.get(key):
                assert_that(review.CREDENTIAL_VARIABLES).contains(row[key])


def test_finalizer_interface() -> None:
    """The finalizer takes the lgtm-ci contract's inputs and no token input."""
    spec = _spec("finalize/action.yml")
    assert_that(set(spec["inputs"])).is_equal_to(
        {
            "job-result",
            "repository",
            "pr-number",
            "expected-head-sha",
            "run-url",
            "comment-status",
            "notice-author",
            "comment",
            "comment-url",
        },
    )
    assert_that(_steps("finalize/action.yml")[0]["run"]).contains(
        '"$GITHUB_ACTION_PATH/../notice.py" finalize',
    )


def test_notice_wording_matches_the_cli() -> None:
    """Marker, heading and closing line are the CLI's own."""
    cli = format_failure_notice(error=RuntimeError("boom")).splitlines()
    assert_that(notice.MARKER).is_equal_to(FAILURE_NOTICE_MARKER)
    assert_that(cli[1]).is_equal_to(notice.HEADING)
    assert_that(cli[-1]).starts_with(notice.BOARD_NOT_UPDATED)
    target = notice.Target(
        repository="o/r",
        pr_number=1,
        head_sha="a" * 40,
        attempt_id="1:1",
    )
    rendered = notice.render(target=target, detail="d", guidance="g").splitlines()
    assert_that(rendered[0]).is_equal_to(cli[0])
    assert_that(rendered[2]).is_equal_to(cli[1])


def test_readme_documents_ownership_and_hosts() -> None:
    """The README carries the ownership table and the per-lane hosts."""
    readme = (ACTION_DIR / "README.md").read_text(encoding="utf-8")
    assert_that(readme).contains(
        "| CLI (`lintro review`)",
        "| Action's last step",
        "| Caller's finalizer job",
    )
    lanes = json.loads(review.LANES_MANIFEST.read_text(encoding="utf-8"))["lanes"]
    for lane in ("anthropic", "zai", "kimi", "openai"):
        for host in lanes[lane]["egress"]:
            assert_that(readme).contains(host)


def test_pull_request_job_holds_no_secret_and_cannot_write() -> None:
    """The job that runs pull request code is read-only and secret-free."""
    assert_that(_PR_WORKFLOW).does_not_contain("secrets.")
    assert_that(_PR_WORKFLOW).does_not_contain("pull_request_target")
    assert_that(yaml.safe_load(_PR_WORKFLOW)["permissions"]).is_empty()
    assert_that(_PR_JOB["permissions"]).is_equal_to(
        {"contents": "read", "pull-requests": "read"},
    )


@pytest.mark.parametrize(
    "case",
    _PR_JOB["strategy"]["matrix"]["include"],
    ids=lambda case: case["case"],
)
def test_pull_request_job_expectations(
    box: Sandbox,
    api: FakeGitHub,
    case: dict[str, str],
) -> None:
    """Each expected result holds for that event and a token that cannot post."""
    box.env["GITHUB_EVENT_NAME"] = "pull_request"
    box.env["CLAUDE_CODE_OAUTH_TOKEN"] = case["credential"]
    api.reject_posts = 403
    run = run_action(box, {**default_inputs(api), "comment": case["comment"]})
    actual = f"{run.outputs['reason']}/{run.outputs['comment-status']}"
    assert_that(actual).is_equal_to(case["expected"])
    assert_that(run.returncodes).contains_entry({"report": 1})
    assert_that(api.notices()).is_empty()
