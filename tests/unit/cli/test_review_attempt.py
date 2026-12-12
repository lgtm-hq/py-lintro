"""Review result file contracts at the CLI and GitHub HTTP boundaries."""

from __future__ import annotations

import json
import multiprocessing
import os
import signal
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.error import URLError
from urllib.request import Request
from uuid import uuid4

import pytest
from assertpy import assert_that
from click.testing import CliRunner, Result

from lintro import __version__
from lintro.ai.integrations.github_pr import GitHubPRReporter
from lintro.ai.review.attempt import ReviewAttempt
from lintro.ai.review.exceptions import ReviewContextError, ReviewExecutionError
from lintro.ai.review.github_constants import FAILURE_NOTICE_MARKER, STICKY_MARKER
from lintro.ai.review.github_status import post_attempt_notice
from lintro.ai.review.models.review_state import ReviewState
from lintro.ai.review.session import NOTHING_REVIEWED_REASON
from lintro.cli import cli
from tests.unit.cli.test_review_command import _empty_result, _mock_review_pipeline

_ARGS = ["review", "--pr", "7", "--repo", "owner/name", "--output", "json"]
_HEAD = "a" * 40


def _github(
    path: Path,
    *,
    case: str = "success",
) -> Callable[..., MagicMock]:
    """Persist GitHub responses across a killed child and its fallback.

    Args:
        path: Comment store.
        case: Simulated API behavior.

    Returns:
        Fake HTTP transport.
    """

    def respond(request: Request, **kwargs: Any) -> MagicMock:
        response = MagicMock(status=200)
        response.__enter__.return_value = response
        comments = json.loads(path.read_text()) if path.exists() else []
        if request.full_url.endswith("/graphql"):
            payload: Any = {"data": {"viewer": {"login": "bot"}}}
        elif request.get_method() == "GET":
            payload = comments
        elif case == "timeout":
            raise URLError("private network error")
        elif "reject" in case:
            response.status = 422
            payload = {"message": "private error"}
        else:
            if not isinstance(request.data, bytes):
                raise ValueError("Expected an encoded JSON request")
            body = json.loads(request.data)["body"]
            if request.get_method() == "PATCH":
                key = int(request.full_url.split("/")[-1])
                payload = next(item for item in comments if item["id"] == key)
                payload["body"] = body
            else:
                payload = {
                    "id": len(comments) + 1,
                    "body": body,
                    "user": {"login": "bot"},
                }
                comments.append(payload)
            path.write_text(json.dumps(comments))
        response.read.return_value = json.dumps(payload).encode()
        return response

    return respond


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
        stack.enter_context(patch.dict(os.environ, {"GITHUB_TOKEN": uuid4().hex}))
        stack.enter_context(
            patch(
                "urllib.request.urlopen",
                _github(directory / "comments", case=case),
            ),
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
        if case in {"diff-too-large", "no-changes"}:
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
    ("case", "status", "reason", "posting", "code"),
    [
        ("success", "reviewed", "completed", "confirmed", 0),
        ("reject", "reviewed", "completed", "failed", 0),
        ("timeout", "reviewed", "completed", "unknown", 0),
        ("provider", "no-review", "server_error", "confirmed", 2),
        ("empty", "no-review", "nothing_reviewed", "confirmed", 1),
        ("auth", "no-review", "auth_failed", "confirmed", 2),
        ("auth-reject", "no-review", "auth_failed", "failed", 2),
        ("diff-too-large", "skipped", "diff-too-large", "confirmed", 2),
        ("budget", "skipped", "budget", "confirmed", 0),
        ("no-changes", "skipped", "no_changes", "not-attempted", 0),
    ],
)
def test_review_attempt(
    tmp_path: Path,
    case: str,
    status: str,
    reason: str,
    posting: str,
    code: int,
) -> None:
    """Delivery and review outcomes remain independent."""
    if case == "reject":
        (tmp_path / "comments").write_text(
            json.dumps([{"id": 15, "body": STICKY_MARKER}]),
        )
    result = _invoke(tmp_path, case=case)
    data = json.loads((tmp_path / "result.json").read_text())
    assert_that((result.exit_code, data["exit_code"])).is_equal_to((code, code))
    assert_that((data["status"], data["reason"], data["posting"])).is_equal_to(
        (status, reason, posting),
    )
    assert_that(json.dumps(data)).does_not_contain("private")
    if posting == "failed":
        assert_that(data["posting_error"]).contains("422")
        assert_that(data["comment_id"]).is_none()
    elif posting == "unknown":
        assert_that(data["posting_error"]).is_not_empty()
        assert_that(data["comment_url"]).is_none()
    elif posting == "confirmed":
        assert_that(data["comment_kind"]).is_equal_to(
            "failure_notice" if code == 2 else "sticky",
        )
        assert_that(data["comment_id"]).is_equal_to(1)
        assert_that(data["comment_url"]).is_equal_to(
            "https://github.com/owner/name/pull/7#issuecomment-1",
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
        },
    )


def test_review_start_precedes_config(tmp_path: Path) -> None:
    """An interruption during configuration leaves complete start JSON."""
    path = tmp_path / "result.json"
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
        {"id": 2, "body": prefix.replace("314:2", "314:1"), "user": {"login": "bot"}},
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
    with patch("urllib.request.urlopen", _github(path)):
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
            {"id": 3, "body": f"{prefix}\nRecovered", "user": {"login": "bot"}},
        ],
    )


def test_notice_exception_preserves_error_output(tmp_path: Path) -> None:
    """A posting exception is recorded without exposing its text to the caller."""
    with patch(
        "lintro.ai.review.github.post_review_error_to_github",
        side_effect=RuntimeError("secret from client"),
    ):
        before = _invoke(tmp_path, case="auth", record=False)
        after = _invoke(tmp_path, case="auth")
    assert_that(after.exit_code).is_equal_to(2)
    assert_that(after.stdout_bytes).is_equal_to(before.stdout_bytes)
    assert_that(after.stderr_bytes).is_equal_to(before.stderr_bytes)
    data = json.loads((tmp_path / "result.json").read_text())
    assert_that(data["posting"]).is_equal_to("failed")
    assert_that(data["posting_error"]).contains("RuntimeError").does_not_contain(
        "secret",
    )
