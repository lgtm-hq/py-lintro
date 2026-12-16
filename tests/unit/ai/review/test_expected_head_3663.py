"""``--expect-head-sha`` binds collection and every GitHub write (#3663)."""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.request import Request

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.ai.integrations import expected_head
from lintro.ai.integrations.github_pr import GitHubPRReporter
from lintro.ai.review.context import collect_review_context
from lintro.ai.review.enums.review_context_error_code import ReviewContextErrorCode
from lintro.ai.review.exceptions import ReviewContextError
from lintro.cli import cli
from lintro.cli_utils.commands.review import _fail_review_command
from tests.unit.cli.review_attempt_github import fake_github

_EXPECTED = "e" * 40
_LIVE = "f" * 40
_REPORTER = "lintro.ai.integrations.github_pr"


@dataclass(frozen=True)
class _Completed:
    """What ``gh pr view`` returned."""

    returncode: int
    stdout: str
    stderr: str = ""


def _gh_view(head: str) -> _Completed:
    payload = {
        "title": "t",
        "body": "b",
        "number": 42,
        "changedFiles": 1,
        "baseRefOid": "a" * 40,
        "headRefOid": head,
        "headRepository": {"nameWithOwner": "owner/name"},
    }
    return _Completed(returncode=0, stdout=json.dumps(payload))


@patch("lintro.ai.review.context.git_ops.subprocess.run")
@patch("lintro.ai.review.context.git_ops.shutil.which", return_value="/usr/bin/gh")
def test_collection_refuses_another_head(
    _which: MagicMock,
    run: MagicMock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A different head ends collection before the diff is even fetched."""
    monkeypatch.chdir(tmp_path)
    run.side_effect = [_gh_view(_LIVE)]
    with expected_head.bound(_EXPECTED), pytest.raises(ReviewContextError) as caught:
        collect_review_context(pr_number=42, repo="owner/name")
    assert_that(caught.value.code).is_equal_to(ReviewContextErrorCode.PR_HEAD_MOVED)
    assert_that(str(caught.value)).contains(_LIVE[:12], _EXPECTED[:12])
    assert_that(expected_head.expected()).is_none()


def _recording_api(head: str) -> tuple[list[str], Any]:
    methods: list[str] = []

    def respond(request: Request, **_: object) -> MagicMock:
        methods.append(request.get_method())
        response = MagicMock(status=200)
        response.__enter__.return_value = response
        if request.full_url.endswith("/pulls/7"):
            payload: Any = {"head": {"sha": head}}
        else:
            payload = {"id": 9, "html_url": "https://github.com/x", "user": {}}
        response.read.return_value = json.dumps(payload).encode()
        return response

    return methods, respond


@pytest.mark.parametrize(("live", "written"), [(_LIVE, False), (_EXPECTED, True)])
def test_reporter_writes_only_while_the_head_matches(live: str, written: bool) -> None:
    """Every write re-reads the head; a moved head writes nothing."""
    methods, respond = _recording_api(live)
    reporter = GitHubPRReporter(
        repo="owner/name",
        pr_number=7,
        token=secrets.token_hex(8),
    )
    with (
        patch("urllib.request.urlopen", respond),
        patch(
            f"{_REPORTER}.open_without_redirects",
            lambda request, **_: respond(request),
        ),
        expected_head.bound(_EXPECTED),
    ):
        created = reporter.create_issue_comment(body="hello")
        status = reporter.api_http_status(
            method="DELETE",
            url="https://api.github.com/repos/owner/name/issues/comments/1",
        )
    assert_that(created is not None).is_equal_to(written)
    assert_that("POST" in methods).is_equal_to(written)
    assert_that("DELETE" in methods).is_equal_to(written)
    assert_that(status is not None).is_equal_to(written)


def test_unbound_reporter_does_not_read_the_head() -> None:
    """Without the flag a write costs no extra request."""
    methods, respond = _recording_api(_LIVE)
    reporter = GitHubPRReporter(
        repo="owner/name",
        pr_number=7,
        token=secrets.token_hex(8),
    )
    with patch("urllib.request.urlopen", respond):
        reporter.create_issue_comment(body="hello")
    assert_that(methods).is_equal_to(["POST"])


@pytest.mark.parametrize(
    "args",
    [["--expect-head-sha", _EXPECTED], ["--pr", "7", "--expect-head-sha", "main"]],
)
def test_cli_requires_pr_and_full_sha(args: list[str]) -> None:
    """The flag is a usage error without --pr or with a ref name."""
    result = CliRunner().invoke(cli, ["review", *args])
    assert_that(result.exit_code).is_equal_to(2)
    assert_that(result.output).contains("--expect-head-sha needs --pr")


def test_moved_head_failure_posts_nothing(tmp_path: Path) -> None:
    """The moved-head refusal never writes the error notice."""
    store = tmp_path / "comments"
    error = ReviewContextError("moved", code=ReviewContextErrorCode.PR_HEAD_MOVED)
    with (
        patch("urllib.request.urlopen", fake_github(store)),
        pytest.raises(SystemExit) as stopped,
    ):
        _fail_review_command(
            error,
            output_format="json",
            provider_label="anthropic",
            post=True,
            resolved_pr=7,
            effective_repo="owner/name",
        )
    assert_that(stopped.value.code).is_equal_to(2)
    assert_that(store.exists()).is_false()
