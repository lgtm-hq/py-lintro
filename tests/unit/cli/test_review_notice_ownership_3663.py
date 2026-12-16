"""The CLI's own posting code respects notice ownership and attempt order (#3663).

These drive ``lintro review --post --result-file`` end to end against the
HTTP fake, so the success path's clearing and the failure path's publishing
are the production code, not a model of it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.ai.review.github_constants import FAILURE_NOTICE_MARKER, STICKY_MARKER
from tests.unit.cli.review_attempt_github import BOT_LOGIN
from tests.unit.cli.test_review_attempt import _invoke


def _notice(attempt: str, login: str, text: str) -> dict[str, object]:
    return {
        "body": f"{FAILURE_NOTICE_MARKER}\n<!-- attempt_id: {attempt} -->\n{text}",
        "user": {"login": login},
    }


@pytest.fixture(autouse=True)
def _attempt_314_2(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run as attempt 314:2 with the login learned from GraphQL."""
    monkeypatch.setenv("GITHUB_RUN_ID", "314")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    monkeypatch.delenv("LINTRO_NOTICE_AUTHOR", raising=False)


def _seed(path: Path, *notices: dict[str, object]) -> None:
    path.write_text(
        json.dumps([{"id": key, **item} for key, item in enumerate(notices, 1)]),
    )


def _texts(path: Path) -> list[str]:
    return [
        item["body"].splitlines()[-1]
        for item in json.loads(path.read_text())
        if item["body"].startswith(FAILURE_NOTICE_MARKER)
    ]


def test_success_clears_only_own_older_notices(tmp_path: Path) -> None:
    """A foreign marker and a newer attempt's notice survive a delivered round."""
    store = tmp_path / "comments"
    _seed(
        store,
        _notice("314:1", "person", "foreign copy"),
        _notice("314:1", BOT_LOGIN, "own older"),
        _notice("314:3", BOT_LOGIN, "own newer"),
    )
    result = _invoke(tmp_path, case="success")
    assert_that(result.exit_code).is_equal_to(0)
    assert_that(_texts(store)).is_equal_to(["foreign copy", "own newer"])


def test_failure_never_publishes_over_a_newer_attempt(tmp_path: Path) -> None:
    """With attempt 314:3 already reported, attempt 314:2 writes no notice."""
    store = tmp_path / "comments"
    _seed(store, _notice("314:3", BOT_LOGIN, "own newer"))
    _invoke(tmp_path, case="auth")
    data = json.loads((tmp_path / "result.json").read_text())
    assert_that(_texts(store)).is_equal_to(["own newer"])
    assert_that(data["posting"]).is_equal_to("failed")


def test_failure_retires_only_own_older_notices(tmp_path: Path) -> None:
    """The new notice replaces this account's older one and nothing else."""
    store = tmp_path / "comments"
    _seed(
        store,
        _notice("314:1", "person", "foreign copy"),
        _notice("314:1", BOT_LOGIN, "own older"),
    )
    _invoke(tmp_path, case="auth")
    texts = _texts(store)
    assert_that(texts[0]).is_equal_to("foreign copy")
    assert_that(texts).is_length(2)
    assert_that(texts).does_not_contain("own older")


@pytest.mark.parametrize(("record", "stamped"), [(True, True), (False, False)])
def test_delivered_board_carries_its_attempt(
    tmp_path: Path,
    record: bool,
    stamped: bool,
) -> None:
    """A result-file run ends its board with the delivering attempt (#3663)."""
    _invoke(tmp_path, case="success", record=record)
    boards = [
        item["body"]
        for item in json.loads((tmp_path / "comments").read_text())
        if item["body"].startswith(STICKY_MARKER)
    ]
    stamp = "<!-- lintro-ai-review-delivered: 314:2 -->"
    assert_that(boards).is_length(1)
    assert_that(boards[0].rstrip().endswith(stamp)).is_equal_to(stamped)


def _board(attempt: str) -> dict[str, object]:
    return {
        "body": f"{STICKY_MARKER}\nboard\n\n<!-- lintro-ai-review-delivered: {attempt} -->",
        "user": {"login": BOT_LOGIN},
    }


@pytest.mark.parametrize("case", ["auth", "auth-refused"])
def test_failure_never_sits_beside_a_newer_delivery(tmp_path: Path, case: str) -> None:
    """The newest stamp of every owned board counts, before and after the write.

    ``auth`` lists an older board first; ``auth-refused`` has no viewer and no
    hint, so only the author returned by the write can find the newer board.
    """
    store = tmp_path / "comments"
    _seed(store, _board("314:1"), _board("314:3"))
    _invoke(tmp_path, case=case)
    assert_that(_texts(store)).is_empty()


def test_installation_token_in_any_actions_job_keeps_one_notice(tmp_path: Path) -> None:
    """No result file, no viewer, no hint: the failure still lands, ours retires.

    Without a board the failure is the sticky's error page, as before #3663;
    the write's REST author then retires this account's older notice and
    leaves the foreign copy.
    """
    store = tmp_path / "comments"
    _seed(
        store,
        _notice("314:1", "person", "foreign copy"),
        _notice("314:1", BOT_LOGIN, "own older"),
    )
    _invoke(tmp_path, case="auth-refused", record=False)
    comments = json.loads(store.read_text())
    stickies = [c for c in comments if c["body"].startswith(STICKY_MARKER)]
    assert_that(stickies).is_length(1)
    assert_that(stickies[0]["user"]["login"]).is_equal_to(BOT_LOGIN)
    assert_that(_texts(store)).is_equal_to(["foreign copy"])
