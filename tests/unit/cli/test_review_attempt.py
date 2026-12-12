"""Review result file contracts at the CLI and GitHub HTTP boundaries."""

from __future__ import annotations

import json
import multiprocessing
import os
import signal
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from assertpy import assert_that
from click.testing import CliRunner, Result

from lintro import __version__
from lintro.ai.integrations.github_pr import GitHubPRReporter
from lintro.ai.review.already_reviewed import AlreadyReviewed
from lintro.ai.review.attempt import ReviewAttempt
from lintro.ai.review.exceptions import ReviewContextError, ReviewExecutionError
from lintro.ai.review.github_constants import FAILURE_NOTICE_MARKER, STICKY_MARKER
from lintro.ai.review.github_status import post_attempt_notice
from lintro.ai.review.models.convergence_decision import ConvergenceDecision
from lintro.ai.review.models.review_state import ReviewState
from lintro.ai.review.session import NOTHING_REVIEWED_REASON
from lintro.cli import cli
from tests.unit.cli.review_attempt_github import BOT_LOGIN, COMMENT_URL, fake_github
from tests.unit.cli.test_review_command import (
    _empty_result,
    _mock_review_pipeline,
    _partial_result,
)

_ARGS = ["review", "--pr", "7", "--repo", "owner/name", "--output", "json"]
_HEAD = "a" * 40
_COMMAND = "lintro.cli_utils.commands.review"


def _invoke(
    directory: Path,
    *,
    case: str,
    record: bool = True,
    post: bool = True,
) -> Result:
    """Run a scripted provider against the HTTP fake.

    Args:
        directory: Result and API store directory.
        case: Provider or context scenario.
        record: Request the result file.
        post: Request GitHub posting.

    Returns:
        Click invocation result.
    """
    args = list(_ARGS)
    if record:
        args.extend(["--result-file", str(directory / "result.json")])
    if post:
        args.append("--post")
    with ExitStack() as stack:
        stack.enter_context(
            patch.dict(
                os.environ,
                {
                    "GITHUB_TOKEN": "" if case == "no-token" else uuid4().hex,
                    "LINTRO_REVIEW_FORCE": "",
                },
            ),
        )
        stack.enter_context(
            patch(
                "urllib.request.urlopen",
                fake_github(directory / "comments", case=case),
            ),
        )
        # Another test can first import the poster while the client is mocked.
        # Bind the real HTTP client at both call sites for this invocation.
        for module in ("github", "github_status"):
            stack.enter_context(
                patch(f"lintro.ai.review.{module}.GitHubPRReporter", GitHubPRReporter),
            )
        stack.enter_context(
            patch.object(GitHubPRReporter, "fetch_pr_diff_lines", return_value={}),
        )
        stack.enter_context(
            patch(
                "lintro.cli_utils.commands.review.load_prior_review_state",
                return_value=ReviewState(),
            ),
        )
        stack.enter_context(
            patch("lintro.cli_utils.commands.review.persist_review_state"),
        )
        mocks = {
            name: stack.enter_context(target)
            for name, target in _mock_review_pipeline().items()
        }
        mocks["get_config"].return_value.config_path = None
        mocks["collect_review_context"].return_value.head_ref = _HEAD
        mocks["render_review_output"].return_value = "review output"
        if case == "partial":
            mocks["run_review"].return_value = _partial_result(
                stopped_reason="cost cap",
            )
        elif case == "converged":
            stack.enter_context(
                patch(
                    f"{_COMMAND}.evaluate_convergence",
                    return_value=ConvergenceDecision(
                        converged=True,
                        round_number=2,
                        score=1.0,
                        threshold=3.0,
                    ),
                ),
            )
        elif case == "already_reviewed":
            stack.enter_context(
                patch(
                    f"{_COMMAND}.evaluate_already_reviewed",
                    return_value=AlreadyReviewed(
                        head_sha=_HEAD,
                        round=1,
                        files_covered=1,
                        open_findings=0,
                    ),
                ),
            )
            stack.enter_context(
                patch(f"{_COMMAND}.publication_complete", return_value=True),
            )
        elif case in {"diff-too-large", "no-changes"}:
            mocks["collect_review_context"].side_effect = ReviewContextError(
                "private diff",
                code=case,
            )
        elif case.startswith("auth"):
            mocks["get_provider"].side_effect = ReviewExecutionError(
                "HTTP 401 invalid api key private",
            )
        elif case == "provider":
            mocks["run_review"].side_effect = ReviewExecutionError(
                "HTTP 503 service unavailable",
            )
        elif case in {"budget", "empty"}:
            result = _empty_result()
            mocks["run_review"].return_value = replace(
                result,
                metadata=replace(
                    result.metadata,
                    partial=True,
                    stopped_reason=(
                        "PR budget ($5.00) reached"
                        if case == "budget"
                        else NOTHING_REVIEWED_REASON
                    ),
                ),
            )
        return CliRunner().invoke(cli, args, catch_exceptions=False)


@pytest.mark.parametrize(
    ("case", "status", "reason", "kind", "code"),
    [
        ("success", "reviewed", "completed", "sticky", 0),
        ("partial", "reviewed", "partial", "sticky", 0),
        ("provider", "no-review", "server_error", "failure_notice", 2),
        ("empty", "no-review", "nothing_reviewed", "sticky", 1),
        ("auth", "no-review", "auth_failed", "failure_notice", 2),
        ("diff-too-large", "skipped", "diff-too-large", "failure_notice", 2),
        ("budget", "skipped", "budget", "sticky", 0),
    ],
)
def test_confirmed_review(
    tmp_path: Path,
    case: str,
    status: str,
    reason: str,
    kind: str,
    code: int,
) -> None:
    """Only acknowledged writes carry a receipt."""
    result = _invoke(tmp_path, case=case)
    data = json.loads((tmp_path / "result.json").read_text())
    assert_that((result.exit_code, data["exit_code"])).is_equal_to((code, code))
    assert_that((data["status"], data["reason"], data["posting"])).is_equal_to(
        (status, reason, "confirmed"),
    )
    assert_that(json.dumps(data)).does_not_contain("private")
    assert_that(data["comment_kind"]).is_equal_to(kind)
    assert_that(data["comment_id"]).is_equal_to(1)
    assert_that(data["comment_url"]).is_equal_to(f"{COMMENT_URL}1")


@pytest.mark.parametrize(
    ("case", "posting", "error", "code"),
    [
        ("reject", "failed", "422", 0),
        ("auth-reject", "failed", "422", 2),
        ("ambiguous", "unknown", "503", 0),
        ("timeout", "unknown", "acknowledgement", 0),
        ("no-token", "failed", "missing_github_token", 0),
    ],
)
def test_unconfirmed_write(
    tmp_path: Path,
    case: str,
    posting: str,
    error: str,
    code: int,
) -> None:
    """Transport failures preserve the review exit and have no receipt."""
    result = _invoke(tmp_path, case=case)
    data = json.loads((tmp_path / "result.json").read_text())
    assert_that((result.exit_code, data["exit_code"])).is_equal_to((code, code))
    assert_that(data["posting"]).is_equal_to(posting)
    assert_that(data["posting_error"]).contains(error).does_not_contain("private")
    assert_that(data["comment_id"]).is_none()
    assert_that(data["comment_url"]).is_none()


@pytest.mark.parametrize("case", ["already_reviewed", "no-changes", "converged"])
def test_skipped_without_board_write(tmp_path: Path, case: str) -> None:
    """These skips require no new board when there is no state to render."""
    result = _invoke(tmp_path, case=case)
    data = json.loads((tmp_path / "result.json").read_text())
    assert_that(result.exit_code).is_equal_to(0)
    assert_that((data["status"], data["reason"], data["posting"])).is_equal_to(
        ("skipped", case.replace("-", "_"), "not-attempted"),
    )


def test_review_schema_and_opt_in(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Opting in preserves stdout, stderr and the command exit."""
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    before = _invoke(tmp_path, case="success", post=False, record=False)
    path = tmp_path / "result.json"
    assert_that(path.exists()).is_false()
    after = _invoke(tmp_path, case="success", post=False)
    assert_that((after.stdout_bytes, after.stderr_bytes, after.exit_code)).is_equal_to(
        (before.stdout_bytes, before.stderr_bytes, before.exit_code),
    )
    data = json.loads(path.read_text())
    assert_that(path.stat().st_mode & 0o777).is_equal_to(0o644)
    assert_that(len(data.pop("attempt_id"))).is_equal_to(32)
    assert_that(
        datetime.fromisoformat(data.pop("finished_at")),
    ).is_greater_than_or_equal_to(datetime.fromisoformat(data.pop("started_at")))
    assert_that(data).is_equal_to(
        {
            "schema": 1,
            "repository": "owner/name",
            "pull_request": 7,
            "head_sha": _HEAD,
            "status": "reviewed",
            "reason": "completed",
            "reason_text": "Review completed.",
            "exit_code": 0,
            "lintro_version": __version__,
            "posting": "disabled",
            "comment_kind": None,
            "comment_id": None,
            "comment_url": None,
            "posting_error": None,
            "notice_author": None,
            "notice_lookup": None,
        },
    )


def test_review_start_precedes_config(tmp_path: Path) -> None:
    """An interruption during configuration leaves complete start JSON."""
    path = tmp_path / "result.json"
    path.write_text(json.dumps({"attempt_id": "stale", "status": "reviewed"}))
    with patch(
        "lintro.cli_utils.commands.review.get_config",
        side_effect=KeyboardInterrupt,
    ):
        CliRunner().invoke(cli, [*_ARGS, "--post", "--result-file", str(path)])
    data = json.loads(path.read_text())
    assert_that(data["status"]).is_equal_to("started")
    assert_that(data["posting"]).is_equal_to("unknown")
    assert_that(data["exit_code"]).is_none()
    assert_that(data["finished_at"]).is_none()


def _killed_review(directory: Path) -> None:
    """Kill the isolated CLI process immediately before finalization.

    Args:
        directory: Shared result and comment files.
    """
    with patch.object(
        ReviewAttempt,
        "finish",
        side_effect=lambda **_: os.kill(os.getpid(), signal.SIGKILL),
    ):
        _invoke(directory, case="auth")


@pytest.mark.skipif(os.name == "nt", reason="Requires SIGKILL")
def test_fallback_updates_only_own_attempt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Recovery after an acknowledged write edits exactly one matching notice."""
    monkeypatch.setenv("GITHUB_RUN_ID", "314")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    path = tmp_path / "comments"
    prefix = f"{FAILURE_NOTICE_MARKER}\n<!-- attempt_id: 314:2 -->"
    unrelated = [
        {"id": 1, "body": prefix, "user": {"login": "other"}},
        {"id": 2, "body": f"quoted {prefix}", "user": {"login": BOT_LOGIN}},
    ]
    path.write_text(json.dumps(unrelated))
    child = multiprocessing.get_context("spawn").Process(
        target=_killed_review,
        args=(tmp_path,),
    )
    child.start()
    child.join(timeout=30)
    if child.is_alive():
        child.terminate()
        child.join()
        pytest.fail("Review child timed out before finalization")
    assert_that(child.exitcode).is_equal_to(-signal.SIGKILL)
    data = json.loads((tmp_path / "result.json").read_text())
    assert_that(data["status"]).is_equal_to("started")
    assert_that(data["attempt_id"]).is_equal_to("314:2")
    assert_that(json.loads(path.read_text())[2]["body"]).starts_with(prefix)
    with patch("urllib.request.urlopen", fake_github(path)):
        posted = post_attempt_notice(
            reporter=GitHubPRReporter(
                repo="owner/name",
                pr_number=7,
                token=uuid4().hex,
            ),
            attempt_id=data["attempt_id"],
            body=f"{FAILURE_NOTICE_MARKER}\nRecovered",
        )
    assert_that(posted).is_true()
    assert_that(json.loads(path.read_text())).is_equal_to(
        [
            *unrelated,
            {
                "id": 3,
                "html_url": f"{COMMENT_URL}3",
                "body": f"{prefix}\nRecovered",
                "user": {"login": BOT_LOGIN},
            },
        ],
    )


@pytest.mark.parametrize(
    ("case", "target", "code"),
    [
        ("auth", "github.post_review_error_to_github", 2),
        ("converged", "github.post_review_converged_to_github", 0),
        ("no-changes", "github_status.post_review_no_changes_to_github", 0),
    ],
)
def test_notice_exception_preserves_error_output(
    tmp_path: Path,
    case: str,
    target: str,
    code: int,
) -> None:
    """A posting exception is recorded without exposing its text to the caller."""
    with patch(
        f"lintro.ai.review.{target}",
        side_effect=RuntimeError("secret from client"),
    ):
        before = _invoke(tmp_path, case=case, record=False)
        after = _invoke(tmp_path, case=case)
    assert_that(after.exit_code).is_equal_to(code)
    assert_that(after.stdout_bytes).is_equal_to(before.stdout_bytes)
    assert_that(after.stderr_bytes).is_equal_to(before.stderr_bytes)
    data = json.loads((tmp_path / "result.json").read_text())
    assert_that(data["posting"]).is_equal_to("failed")
    assert_that(data["posting_error"]).contains("RuntimeError").does_not_contain(
        "secret",
    )


@pytest.mark.parametrize(
    ("case", "configured", "method"),
    [
        ("auth", "", "viewer"),
        ("auth-refused", BOT_LOGIN, "environment"),
        ("auth-refused", "", "marker"),
    ],
)
def test_bot_notice_retries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    configured: str,
    method: str,
) -> None:
    """A refused viewer still permits creating and editing a single notice."""
    monkeypatch.setenv("LINTRO_NOTICE_AUTHOR", configured)
    monkeypatch.setenv("GITHUB_RUN_ID", "314")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    for _ in range(2):
        _invoke(tmp_path, case=case)
        data = json.loads((tmp_path / "result.json").read_text())
        assert_that(data["notice_lookup"]).is_equal_to(method)
        assert_that(data["notice_author"]).is_equal_to(BOT_LOGIN)
        assert_that(data["comment_url"]).is_equal_to(
            f"{COMMENT_URL}{data['comment_id']}",
        )
    assert_that(json.loads((tmp_path / "comments").read_text())).is_length(1)


def test_new_attempt_replaces_notice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only a confirmed write retires older notices, leaving the board intact."""
    monkeypatch.setenv("GITHUB_RUN_ID", "314")
    monkeypatch.setenv("LINTRO_NOTICE_AUTHOR", "")
    path = tmp_path / "comments"
    board = {
        "id": 1,
        "body": f"{STICKY_MARKER}\nFindings",
        "user": {"login": BOT_LOGIN},
        "html_url": f"{COMMENT_URL}1",
    }
    path.write_text(json.dumps([board]))
    for number in range(1, 4):
        monkeypatch.setenv("GITHUB_RUN_ATTEMPT", str(number))
        _invoke(tmp_path, case="auth-refused")
        remaining = json.loads(path.read_text())
        assert_that(remaining).is_length(2)
        assert_that(remaining[0]).is_equal_to(board)
        assert_that(remaining[1]["body"]).starts_with(
            f"{FAILURE_NOTICE_MARKER}\n<!-- attempt_id: 314:{number} -->",
        )
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "4")
    before = path.read_text()
    _invoke(tmp_path, case="auth-reject")
    assert_that(path.read_text()).is_equal_to(before)
    _invoke(tmp_path, case="success")
    assert_that(json.loads(path.read_text())).is_length(1)
    assert_that(json.loads(path.read_text())[0]["body"]).contains(STICKY_MARKER)


@pytest.mark.parametrize("destination", ["missing/result.json", "blocked/result.json"])
def test_invalid_destination(tmp_path: Path, destination: str) -> None:
    """A missing parent or a non-directory parent is a usage error."""
    (tmp_path / "blocked").write_text("file")
    result = CliRunner().invoke(
        cli,
        [*_ARGS, "--result-file", str(tmp_path / destination)],
    )
    assert_that(result.exit_code).is_equal_to(2)
    assert_that(result.output).contains("Cannot write review result")


def test_command_error(tmp_path: Path) -> None:
    """Invalid review options after parsing finalize the start record."""
    path = tmp_path / "result.json"
    result = CliRunner().invoke(
        cli,
        [*_ARGS, "--base", "main", "--result-file", str(path)],
        env={"LINTRO_AI_ENABLED": "1", "LINTRO_AI_REVIEW": "1"},
    )
    data = json.loads(path.read_text())
    assert_that(result.exit_code).is_equal_to(2)
    assert_that((data["status"], data["reason"])).is_equal_to(
        ("no-review", "command_error"),
    )


@pytest.mark.parametrize(
    ("case", "posting"),
    [("reject", "failed"), ("ambiguous", "unknown")],
)
def test_unacknowledged_board_edit(tmp_path: Path, case: str, posting: str) -> None:
    """An old board does not confirm delivery after a failed PATCH."""
    path = tmp_path / "comments"
    original = json.dumps([{"id": 15, "body": STICKY_MARKER}])
    path.write_text(original)
    _invoke(tmp_path, case=case)
    data = json.loads((tmp_path / "result.json").read_text())
    assert_that(data["posting"]).is_equal_to(posting)
    assert_that(data["comment_id"]).is_none()
    assert_that(path.read_text()).is_equal_to(original)
