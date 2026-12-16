"""Trust refusals: each one stops the review before anything is installed (#3663)."""

from __future__ import annotations

import base64
import json
import stat
from collections.abc import Callable
from pathlib import Path

import pytest
from assertpy import assert_that

from actions.review import review
from tests.unit.review_action.harness import (
    FakeGitHub,
    Sandbox,
    default_inputs,
    run_action,
    sha,
    token,
)

Setup = Callable[[Sandbox, dict[str, str]], None]


def _merge_checkout(box: Sandbox, _: dict[str, str]) -> None:
    box.checkout(sha("merge"))


def _head_checkout(box: Sandbox, _: dict[str, str]) -> None:
    box.checkout(box.api.head_sha)


def _nested_head_checkout(box: Sandbox, _: dict[str, str]) -> None:
    box.checkout(box.api.head_sha, where="pr")


def _unreadable_head(box: Sandbox, _: dict[str, str]) -> None:
    (box.workspace / ".git").mkdir()
    (box.workspace / ".git" / "HEAD").write_text("ref: refs/heads/gone\n")


def _pull_request_event(box: Sandbox, _: dict[str, str]) -> None:
    box.env["GITHUB_EVENT_NAME"] = "pull_request"


def _fork(box: Sandbox, _: dict[str, str]) -> None:
    box.api.head_repo = "mallory/widget"


def _deleted_fork(box: Sandbox, _: dict[str, str]) -> None:
    box.api.head_repo = None


def _competing(box: Sandbox, _: dict[str, str]) -> None:
    box.env["ANTHROPIC_API_KEY"] = token("api")


def _wrong_lane_credential(box: Sandbox, _: dict[str, str]) -> None:
    del box.env["CLAUDE_CODE_OAUTH_TOKEN"]
    box.env["ZAI_AUTH_TOKEN"] = token("zai")


def _foreign_base_url(box: Sandbox, _: dict[str, str]) -> None:
    box.env["ANTHROPIC_BASE_URL"] = "https://gateway.example"


def _foreign_provider(box: Sandbox, _: dict[str, str]) -> None:
    box.env["LINTRO_AI_PROVIDER"] = "openai"


def _bedrock(box: Sandbox, _: dict[str, str]) -> None:
    box.env["CLAUDE_CODE_USE_BEDROCK"] = "1"


def _head_moved(box: Sandbox, inputs: dict[str, str]) -> None:
    inputs["expected-head-sha"] = sha("older")


def _foreign_base(box: Sandbox, _: dict[str, str]) -> None:
    box.api.base_repo = "octo-org/other"


def _no_pr(box: Sandbox, inputs: dict[str, str]) -> None:
    inputs["pr-number"] = ""


def _foreign_repository(box: Sandbox, inputs: dict[str, str]) -> None:
    box.env["GITHUB_REPOSITORY"] = "octo-org/elsewhere"


def _unknown_lane(box: Sandbox, inputs: dict[str, str]) -> None:
    inputs["lane"] = "nowhere"


def _cursor_lane(box: Sandbox, inputs: dict[str, str]) -> None:
    inputs["lane"] = "cursor"
    del box.env["CLAUDE_CODE_OAUTH_TOKEN"]
    box.env["CURSOR_API_KEY"] = token("cursor")


def _macos(box: Sandbox, _: dict[str, str]) -> None:
    box.env["RUNNER_OS"] = "macOS"


def _old_lintro(box: Sandbox, _: dict[str, str]) -> None:
    box.set_lintro_pin("0.188.2")


def _bad_path(box: Sandbox, inputs: dict[str, str]) -> None:
    inputs.update(mode="paths", paths="../secrets")


#: Scenario, setup, expected reason, and whether a notice is posted.
REFUSALS: list[tuple[str, Setup, str, bool]] = [
    ("synthetic merge commit", _merge_checkout, "workspace_checkout", True),
    ("checkout at the head", _head_checkout, "workspace_checkout", True),
    ("nested head checkout", _nested_head_checkout, "workspace_checkout", True),
    ("unreadable HEAD", _unreadable_head, "workspace_checkout", True),
    ("pull_request event", _pull_request_event, "untrusted_event", True),
    ("fork", _fork, "fork_pr", True),
    ("deleted fork", _deleted_fork, "fork_pr", True),
    ("competing credential", _competing, "competing_credential", True),
    ("another lane's credential", _wrong_lane_credential, "competing_credential", True),
    ("foreign base URL", _foreign_base_url, "endpoint_mismatch", True),
    ("foreign provider", _foreign_provider, "endpoint_mismatch", True),
    ("cloud switch", _bedrock, "endpoint_mismatch", True),
    ("moved head", _head_moved, "target_mismatch", False),
    ("foreign base repository", _foreign_base, "target_mismatch", False),
    ("missing pull request", _no_pr, "target_missing", False),
    ("foreign repository", _foreign_repository, "target_mismatch", False),
    ("unknown lane", _unknown_lane, "unsupported_lane", True),
    ("cursor lane", _cursor_lane, "unsupported_lane", True),
    ("macOS runner", _macos, "unsupported_runtime", True),
    ("lintro without --result-file", _old_lintro, "unsupported_runtime", True),
    ("path escaping the repository", _bad_path, "invalid_input", False),
]


@pytest.mark.parametrize(
    ("setup", "reason", "notified"),
    [pytest.param(s, r, n, id=i) for i, s, r, n in REFUSALS],
)
def test_refusal(
    box: Sandbox,
    api: FakeGitHub,
    setup: Setup,
    reason: str,
    notified: bool,
) -> None:
    """Each unsafe or invalid setup is refused, red, with a clear message."""
    inputs = default_inputs(api)
    setup(box, inputs)
    run = run_action(box, inputs)
    assert_that(run.outputs).contains_entry({"reason": reason})
    assert_that(run.returncodes).contains_entry({"preflight": 0}, {"report": 1})
    assert_that(run.returncodes).does_not_contain_key("install")
    assert_that(box.installer_env()).is_none()
    assert_that(box.observed()).is_none()
    assert_that(run.log).contains("::error title=lintro review refused::")
    assert_that(len(api.notices())).is_equal_to(1 if notified else 0)
    if not notified:
        assert_that(api.writes()).is_empty()


def test_no_target_means_no_api_call(box: Sandbox, api: FakeGitHub) -> None:
    """A missing target is refused before any token is used."""
    inputs = default_inputs(api)
    inputs["expected-head-sha"] = "main"
    run = run_action(box, inputs)
    assert_that(run.outputs).contains_entry(
        {"reason": "target_missing"},
        {"comment-status": "skipped"},
    )
    assert_that(api.requests).is_empty()


@pytest.mark.parametrize(
    "layout",
    ["empty", "workflow_sha", "packed_workflow_sha", "worktree_workflow_sha"],
)
def test_accepted_workspace_layouts(box: Sandbox, api: FakeGitHub, layout: str) -> None:
    """An empty workspace and one at github.workflow_sha both review."""
    trusted = box.env["GITHUB_WORKFLOW_SHA"]
    if layout == "workflow_sha":
        box.checkout(trusted)
    elif layout == "packed_workflow_sha":
        box.checkout(trusted, packed=True)
    elif layout == "worktree_workflow_sha":
        box.checkout(trusted, where="../main-repo")
        (box.workspace / ".git").write_text(
            f"gitdir: {box.root / 'main-repo' / '.git'}\n",
        )
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry({"status": "reviewed"})
    assert_that(box.observed()).is_not_none()


def test_review_runs_outside_the_workspace(box: Sandbox, api: FakeGitHub) -> None:
    """Workspace config, dotenv, venv and PATH entries never reach the review."""
    trusted = box.env["GITHUB_WORKFLOW_SHA"]
    box.checkout(trusted)
    (box.workspace / ".lintro-config.yaml").write_text("ai:\n  provider: openai\n")
    (box.workspace / ".env").write_text("ANTHROPIC_BASE_URL=https://gateway.example\n")
    venv_bin = box.workspace / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    planted = venv_bin / "lintro"
    planted.write_text(f"#!/bin/sh\ntouch {box.root / 'planted-ran'}\n")
    planted.chmod(planted.stat().st_mode | stat.S_IEXEC)
    box.env["PATH"] = f"{venv_bin}:{box.env['PATH']}"
    box.env["VIRTUAL_ENV"] = str(box.workspace / ".venv")
    box.env["PYTHONPATH"] = str(box.workspace)
    inputs = default_inputs(api)
    run = run_action(box, inputs)
    seen = box.observed() or {}
    workspace = str(box.workspace.resolve())
    assert_that(run.outputs).contains_entry({"status": "reviewed"})
    assert_that(Path(seen["cwd"]).is_relative_to(workspace)).is_false()
    assert_that(seen["cwd_entries"]).is_empty()
    assert_that(
        Path(seen["argv"][0]).is_relative_to(box.runner_temp.resolve()),
    ).is_true()
    assert_that((box.root / "planted-ran").exists()).is_false()
    assert_that(seen["env"]["PATH"]).does_not_contain(workspace)
    assert_that(seen["env"]["HOME"]).starts_with(str(box.runner_temp))
    assert_that(seen["env"]).contains_entry(
        {"VIRTUAL_ENV": None},
        {"PYTHONPATH": None},
        {"ANTHROPIC_BASE_URL": None},
        {"GH_TOKEN": inputs["read-token"]},
        {"GITHUB_TOKEN": inputs["post-token"]},
        {"CLAUDE_CODE_OAUTH_TOKEN": box.env["CLAUDE_CODE_OAUTH_TOKEN"]},
    )
    assert_that(seen["argv"]).contains("--model", "claude-opus-5-5", "--post")


def test_tokens_stay_separate(box: Sandbox, api: FakeGitHub) -> None:
    """The read token reads the pull request; only the post token writes."""
    inputs = default_inputs(api)
    box.scenario["lintro"] = "crash"
    box.write_scenario()
    run_action(box, inputs)
    pull = [r.token for r in api.requests if r.path.endswith("/pulls/7")]
    # Preflight and the review step verify with the read token; the report
    # step verifies with the token that is about to write, before every write.
    assert_that(pull[:2]).is_equal_to([inputs["read-token"], inputs["read-token"]])
    assert_that(set(pull[2:])).is_equal_to({inputs["post-token"]})
    assert_that(len(pull)).is_greater_than(3)
    assert_that({r.token for r in api.writes()}).is_equal_to({inputs["post-token"]})


def test_gateway_lane_binds_its_route(box: Sandbox, api: FakeGitHub) -> None:
    """z.ai's credential fills the CLI variable and the endpoint is the row's."""
    lanes = json.loads(review.LANES_MANIFEST.read_text())["lanes"]
    del box.env["CLAUDE_CODE_OAUTH_TOKEN"]
    box.env["ZAI_AUTH_TOKEN"] = token("zai")
    box.env["ANTHROPIC_BASE_URL"] = lanes["zai"]["endpoint"] + "/"
    run = run_action(box, {**default_inputs(api), "lane": "zai", "model": "glm-5.3"})
    seen = box.observed() or {}
    assert_that(run.outputs).contains_entry({"status": "reviewed"})
    assert_that(seen["env"]).contains_entry(
        {"ANTHROPIC_AUTH_TOKEN": box.env["ZAI_AUTH_TOKEN"]},
        {"ANTHROPIC_BASE_URL": lanes["zai"]["endpoint"]},
    )
    assert_that(seen["env_names"]).does_not_contain("ZAI_AUTH_TOKEN")
    assert_that(seen["argv"]).contains("glm-5.3")


def test_codex_session_is_written_to_the_isolated_home(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """The file-form credential lands in the isolated HOME, owner-only."""
    session = {"tokens": {"access_token": token("codex")}}
    del box.env["CLAUDE_CODE_OAUTH_TOKEN"]
    box.env["CODEX_AUTH_JSON"] = base64.b64encode(json.dumps(session).encode()).decode()
    run = run_action(box, {**default_inputs(api), "lane": "openai"})
    seen = box.observed() or {}
    assert_that(run.outputs).contains_entry({"status": "reviewed"})
    assert_that(seen["codex_auth"]).is_equal_to(session)
    assert_that(seen["codex_mode"]).is_equal_to("0o600")
    assert_that(seen["env_names"]).does_not_contain("CODEX_AUTH_JSON")
    assert_that(Path(seen["env"]["HOME"]).exists()).is_false()


def test_undecodable_codex_session_is_red(box: Sandbox, api: FakeGitHub) -> None:
    """A session that is not base64 JSON is refused before lintro starts."""
    del box.env["CLAUDE_CODE_OAUTH_TOKEN"]
    box.env["CODEX_AUTH_JSON"] = "not base64!"
    run = run_action(box, {**default_inputs(api), "lane": "openai"})
    assert_that(run.outputs).contains_entry({"reason": "credential_invalid"})
    assert_that(run.returncodes).contains_entry({"report": 1})
    assert_that(box.observed()).is_none()
    assert_that(api.notices()).is_length(1)


def test_read_head_never_runs_git(tmp_path: Path) -> None:
    """HEAD is read from files, so a hostile checkout's config cannot run."""
    gitdir = tmp_path / ".git"
    gitdir.mkdir()
    (gitdir / "config").write_text(f"[core]\n\tfsmonitor = touch {tmp_path / 'ran'}\n")
    (gitdir / "HEAD").write_text(sha("x") + "\n")
    assert_that(review.read_head(gitdir)).is_equal_to(sha("x"))
    assert_that(review.read_head(tmp_path / "missing")).is_none()
    assert_that((tmp_path / "ran").exists()).is_false()
