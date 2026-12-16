"""Round 3: lintro orders and verifies notices without a result file (#3663)."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request

import pytest
from assertpy import assert_that

from lintro.ai.integrations import expected_head
from lintro.ai.integrations.github_pr import open_without_redirects
from lintro.ai.review import pr_head
from lintro.ai.review.context import collect_review_context
from lintro.ai.review.github import post_review_to_github
from lintro.ai.review.github_constants import FAILURE_NOTICE_MARKER, STICKY_MARKER
from lintro.ai.review.github_status import post_review_error_to_github
from lintro.ai.review.lifecycle.notices import retire_notices, verified_author
from lintro.ai.review.models.review_result import ReviewResult
from lintro.ai.review.pr_head import remove_pr_head
from tests.unit.ai.review.comment_reporter import CommentReporter


def _notice(attempt: str, text: str) -> str:
    return f"{FAILURE_NOTICE_MARKER}\n<!-- attempt_id: {attempt} -->\n{text}"


@pytest.fixture
def actions_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run inside Actions as attempt 42:1, with no result file."""
    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.delenv("LINTRO_NOTICE_AUTHOR", raising=False)


class _Anonymous(CommentReporter):
    """A reporter whose token GraphQL cannot name, as an installation token."""

    def graphql_request(
        self,
        *,
        query: str,
        variables: dict[str, object],
    ) -> dict[str, object] | None:
        """Refuse the viewer lookup.

        Args:
            query: GraphQL query.
            variables: Query variables.

        Returns:
            None, as GitHub answers an installation token.
        """
        del query, variables
        return None


def test_success_without_result_file_keeps_a_newer_attempt(
    actions_attempt: None,
    sample_review_result: ReviewResult,
) -> None:
    """Attempt 42:1 clears its older notice but never 42:2's."""
    reporter = CommentReporter(
        (
            STICKY_MARKER + "\nold board",
            _notice("41:1", "older run"),
            _notice("42:2", "newer attempt"),
        ),
    )
    posted = post_review_to_github(
        result=replace(sample_review_result, findings=()),
        reporter=reporter,
    )
    texts = [body.splitlines()[-1] for body in reporter.comments.values()]
    assert_that(posted).is_true()
    assert_that(texts).contains("newer attempt")
    assert_that(texts).does_not_contain("older run")


def test_error_without_result_file_never_overwrites_a_newer_attempt(
    actions_attempt: None,
) -> None:
    """The notice path is ordered by GITHUB_RUN_ID and GITHUB_RUN_ATTEMPT."""
    board = STICKY_MARKER + "\nBoard without recoverable state"
    newer = _notice("42:2", "newer attempt")
    reporter = CommentReporter((board, newer))
    post_review_error_to_github(error=RuntimeError("cause"), reporter=reporter)
    assert_that(reporter.comments).is_equal_to({1: board, 2: newer})


def test_unknown_current_attempt_keeps_ordered_notices() -> None:
    """Without our own position, only orderless notices are retired."""
    reporter = CommentReporter(
        (_notice("42:2", "ordered"), FAILURE_NOTICE_MARKER + "\nlegacy"),
    )
    settled = retire_notices(
        reporter=reporter,
        notices=list(reporter.comments.items()),
        current=None,
    )
    assert_that(settled).is_true()
    assert_that(list(reporter.comments.values())).is_equal_to(
        [_notice("42:2", "ordered")],
    )


def test_configured_login_alone_is_not_authority(
    monkeypatch: pytest.MonkeyPatch,
    sample_review_result: ReviewResult,
    actions_attempt: None,
) -> None:
    """LINTRO_NOTICE_AUTHOR names a candidate; it never authorizes a delete."""
    monkeypatch.setenv("LINTRO_NOTICE_AUTHOR", "lintro-review[bot]")
    reporter = _Anonymous((STICKY_MARKER + "\nold board", _notice("41:1", "old")))
    assert_that(verified_author(reporter=reporter, written=None)).is_none()
    post_review_to_github(
        result=replace(sample_review_result, findings=()),
        reporter=reporter,
    )
    assert_that(list(reporter.comments.values())).contains(_notice("41:1", "old"))


def _redirecting_server() -> Iterator[tuple[str, list[str]]]:
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_: object) -> None:
            return

        def do_GET(self) -> None:
            seen.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", seen
    finally:
        server.shutdown()
        server.server_close()


def test_head_check_refuses_redirects() -> None:
    """The reporter's head read never follows a redirect."""
    for base, seen in _redirecting_server():
        with pytest.raises(HTTPError) as refused:
            open_without_redirects(Request(f"{base}/pulls/7"), timeout=5)
        assert_that(refused.value.code).is_equal_to(302)
        assert_that(seen).is_equal_to(["/pulls/7"])


@dataclass(frozen=True)
class _Completed:
    """What one ``gh`` call returned."""

    returncode: int
    stdout: str
    stderr: str = ""


_PINNED_DIFF = "diff --git a/pinned.py b/pinned.py\n--- a/pinned.py\n+++ b/pinned.py\n@@ -1 +1 @@\n-a\n+b\n"
_MOVING_DIFF = "diff --git a/moving.py b/moving.py\n--- a/moving.py\n+++ b/moving.py\n@@ -1 +1 @@\n-a\n+b\n"


def _gh(argv: list[str], **_: object) -> _Completed:
    if Path(argv[0]).name == "git":
        return _Completed(returncode=128, stdout="", stderr="not a git repository")
    if "view" in argv:
        payload = {
            "title": "t",
            "body": "b",
            "number": 42,
            "changedFiles": 1,
            "baseRefOid": "b" * 40,
            "headRefOid": "e" * 40,
            "headRepository": {"nameWithOwner": "owner/name"},
        }
        return _Completed(returncode=0, stdout=json.dumps(payload))
    if any("/compare/" in arg for arg in argv):
        return _Completed(returncode=0, stdout=_PINNED_DIFF)
    return _Completed(returncode=0, stdout=_MOVING_DIFF)


@patch("lintro.ai.review.context.git_ops.subprocess.run", side_effect=_gh)
@patch(
    "lintro.ai.review.context.git_ops.shutil.which",
    side_effect=lambda name: f"/usr/bin/{name}",
)
def test_bound_diff_comes_from_the_verified_commits(
    _which: MagicMock,
    _run: MagicMock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a bound head the diff is the compare of the verified SHAs."""
    monkeypatch.chdir(tmp_path)
    with expected_head.bound("e" * 40):
        context = collect_review_context(pr_number=42, repo="owner/name")
    # The caller owns the no-tree workspace collection hands back, exactly as
    # production callers remove it; leaving it registered poisons later tests.
    try:
        assert_that(context.unified_diff).contains("pinned.py")
        assert_that(context.unified_diff).does_not_contain("moving.py")
    finally:
        remove_pr_head(context.head_worktree)
    assert_that(pr_head._LIVE).is_empty()


def test_actions_error_without_result_file_replaces_own_notices(
    actions_attempt: None,
) -> None:
    """In any Actions job the error notice is attempt-ordered and replaces ours.

    The board without recoverable state stays byte for byte; this account's
    legacy and older notices are retired; the new notice names 42:1.
    """
    board = STICKY_MARKER + "\nBoard without recoverable state"
    reporter = CommentReporter(
        (board, FAILURE_NOTICE_MARKER + "\nlegacy", _notice("41:1", "older run")),
    )
    assert_that(
        post_review_error_to_github(error=RuntimeError("cause"), reporter=reporter),
    ).is_true()
    bodies = list(reporter.comments.values())
    assert_that(bodies[0]).is_equal_to(board)
    assert_that(bodies).is_length(2)
    assert_that(bodies[1].splitlines()[:2]).is_equal_to(
        [FAILURE_NOTICE_MARKER, "<!-- attempt_id: 42:1 -->"],
    )
