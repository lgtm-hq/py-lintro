"""Ownership, cleanup ordering and publication errors for review results."""

from __future__ import annotations

import json
from email.message import Message
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request
from uuid import uuid4

import pytest
from assertpy import assert_that

from lintro.ai.integrations.github_pr import GitHubPRReporter
from lintro.ai.review.github_constants import FAILURE_NOTICE_MARKER
from lintro.ai.review.github_status import post_attempt_notice
from lintro.ai.review.lifecycle.comments import clear_failure_notice
from tests.unit.cli.review_attempt_github import BOT_LOGIN, fake_github
from tests.unit.cli.test_review_attempt import _invoke

_PREFIX = f"{FAILURE_NOTICE_MARKER}\n<!-- attempt_id: 314:2 -->"


@pytest.fixture(autouse=True)
def _attempt_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Use a public attempt ID without a configured author."""
    monkeypatch.setenv("GITHUB_RUN_ID", "314")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    monkeypatch.delenv("LINTRO_NOTICE_AUTHOR", raising=False)


@pytest.mark.parametrize("case", ["auth-refused", "auth-refused-protected"])
def test_copied_marker_cannot_suppress_notice(tmp_path: Path, case: str) -> None:
    """Even a token allowed to edit human comments leaves them intact."""
    path = tmp_path / "comments"
    human = [
        {"id": key, "body": f"{_PREFIX}\nhuman {key}", "user": {"login": "person"}}
        for key in (1, 2)
    ]
    path.write_text(json.dumps(human))
    _invoke(tmp_path, case=case)
    comments = json.loads(path.read_text())
    assert_that(comments[:-1]).is_equal_to(human)
    assert_that(comments[-1]["user"]["login"]).is_equal_to(BOT_LOGIN)
    assert_that(comments[-1]["body"]).starts_with(_PREFIX)
    data = json.loads((tmp_path / "result.json").read_text())
    assert_that((data["posting"], data["notice_author"])).is_equal_to(
        ("confirmed", BOT_LOGIN),
    )


@pytest.mark.parametrize("case", ["auth-deny-edit-403", "auth-deny-edit-404"])
def test_refused_edit_creates_notice(tmp_path: Path, case: str) -> None:
    """A refused candidate is never deleted or treated as delivery."""
    path = tmp_path / "comments"
    original = {"id": 1, "body": _PREFIX, "user": {"login": BOT_LOGIN}}
    path.write_text(json.dumps([original]))
    _invoke(tmp_path, case=case)
    data = json.loads((tmp_path / "result.json").read_text())
    assert_that((data["posting"], data["comment_id"])).is_equal_to(("confirmed", 2))
    assert_that(json.loads(path.read_text())[0]).is_equal_to(original)


def test_missing_create_login_prevents_cleanup(tmp_path: Path) -> None:
    """The configured login alone cannot authorize deletes."""
    path = tmp_path / "comments"
    older = {"id": 1, "body": FAILURE_NOTICE_MARKER, "user": {"login": BOT_LOGIN}}
    path.write_text(json.dumps([older]))
    _invoke(tmp_path, case="auth-no-login")
    assert_that(json.loads(path.read_text())).is_length(2)
    data = json.loads((tmp_path / "result.json").read_text())
    assert_that(data["notice_author"]).is_none()


def _fallback() -> bool:
    """Publish without an active CLI attempt."""
    return post_attempt_notice(
        reporter=GitHubPRReporter(repo="owner/name", pr_number=7, token=uuid4().hex),
        attempt_id="314:2",
        body=f"{FAILURE_NOTICE_MARKER}\nRecovered",
    )


def test_standalone_fallback_keeps_latest_create(tmp_path: Path) -> None:
    """A second marker-mode create retires the first using its REST receipt."""
    path = tmp_path / "comments"
    with patch("urllib.request.urlopen", fake_github(path, case="refused")):
        assert_that(_fallback()).is_true()
        assert_that(_fallback()).is_true()
    assert_that([item["id"] for item in json.loads(path.read_text())]).is_equal_to([2])


def test_interleaved_creates_keep_newest(tmp_path: Path) -> None:
    """B creates 99 before A lists, then A cleans up before B."""
    path = tmp_path / "comments"
    first = fake_github(path, case="refused", create_id=1)
    second = fake_github(path, case="refused", create_id=99)
    pending: list[dict[str, Any]] = []

    def interleave(request: Request, **kwargs: Any) -> MagicMock:
        if request.get_method() == "GET" and path.exists() and not pending:
            with (
                patch("urllib.request.urlopen", second),
                patch(
                    "lintro.ai.review.github_status.clear_failure_notice",
                    side_effect=lambda **args: pending.append(args),
                ),
            ):
                assert_that(_fallback()).is_true()
        return first(request, **kwargs)

    with patch("urllib.request.urlopen", interleave):
        assert_that(_fallback()).is_true()
        for cleanup in pending:
            clear_failure_notice(**cleanup)
    assert_that([item["id"] for item in json.loads(path.read_text())]).is_equal_to([99])


@pytest.mark.parametrize(("code", "posting"), [(422, "failed"), (503, "unknown")])
def test_review_post_raises(tmp_path: Path, code: int, posting: str) -> None:
    """Posting errors preserve the completed review's output and verdict."""
    before = _invoke(tmp_path, case="success", post=False)
    with patch(
        "lintro.ai.review.github.post_review_to_github",
        side_effect=HTTPError(
            "https://example.org",
            code,
            "secret",
            Message(),
            BytesIO(),
        ),
    ):
        result = _invoke(tmp_path, case="success")
    data = json.loads((tmp_path / "result.json").read_text())
    assert_that((result.exit_code, data["exit_code"])).is_equal_to((0, 0))
    assert_that(result.stdout_bytes).is_equal_to(before.stdout_bytes)
    assert_that(result.stderr_bytes).is_equal_to(before.stderr_bytes)
    assert_that((data["status"], data["posting"])).is_equal_to(("reviewed", posting))
    assert_that(data["posting_error"]).contains("HTTPError").does_not_contain("secret")
