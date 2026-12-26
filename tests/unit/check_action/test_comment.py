"""Ownership, order and trust of the check action's sticky comment (#3665)."""

from __future__ import annotations

import pytest
from assertpy import assert_that

from tests.unit.check_action.conftest import REPOSITORY
from tests.unit.review_action.harness import (
    POSTER,
    ActionRun,
    FakeGitHub,
    Sandbox,
    run_action,
)

MARKER = "<!-- lintro-check:default -->"


def _run(box: Sandbox, **inputs: str) -> ActionRun:
    given = {name.replace("_", "-"): value for name, value in inputs.items()}
    given.setdefault("token", "fixture")
    return run_action(box, given, action=box.action_repo / "actions" / "check")


def _post(box: Sandbox, text: str = "result\n", marker: str = MARKER) -> ActionRun:
    body = box.runner_temp / "comment.md"
    body.write_text(f"{marker}\n{text}", encoding="utf-8")
    return _run(box, mode="comment", comment_body_path=str(body))


def _seed(api: FakeGitHub, run: str, login: str = POSTER, marker: str = MARKER) -> int:
    return api.add_comment(f"{marker}\n<!-- lintro-run: {run} -->\nold\n", login)


def test_create_then_update_without_a_checkout(box: Sandbox, api: FakeGitHub) -> None:
    """With an empty workspace and no lintro, one comment follows the result."""
    (box.root / "bin" / "lintro").unlink()
    assert_that(list(box.workspace.iterdir())).is_empty()
    first = _post(box, "### Lintro check: findings\n")
    assert_that(first.failed).is_false()
    assert_that(first.outputs["comment-status"]).is_equal_to("created")
    assert_that(first.outputs["verdict"]).is_empty()
    box.env["GITHUB_RUN_ID"] = "4243"
    second = _post(box, "### Lintro check: pass\n")
    assert_that(second.outputs["comment-status"]).is_equal_to("updated")
    assert_that(second.outputs["comment-url"]).is_equal_to(first.outputs["comment-url"])
    assert_that(api.comments).is_length(1)
    assert_that(api.comments[0]["body"]).is_equal_to(
        f"{MARKER}\n<!-- lintro-run: 4243:1 -->\n### Lintro check: pass\n\n"
        f"[Run log](https://github.com/{REPOSITORY}/actions/runs/4243)\n",
    )


@pytest.mark.parametrize(
    ("seeded", "status"),
    [("4242:2", "superseded"), ("9999:1", "superseded"), ("4242:1", "updated")],
)
def test_older_run_never_replaces_newer(
    box: Sandbox,
    api: FakeGitHub,
    seeded: str,
    status: str,
) -> None:
    """Run and attempt decide; a superseded post is not a failure."""
    _seed(api, seeded)
    run = _post(box)
    assert_that(run.outputs["comment-status"]).is_equal_to(status)
    assert_that(run.failed).is_false()
    assert_that("old" in api.comments[0]["body"]).is_equal_to(status == "superseded")


def test_only_own_comment_for_this_marker_is_touched(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """Another author, mode or key is left alone; own duplicates are healed."""
    _seed(api, "1:1", login="someone")
    _seed(api, "1:1", marker="<!-- lintro-format:default -->")
    _seed(api, "1:1", marker="<!-- lintro-check:other -->")
    kept = _seed(api, "1:1")
    _seed(api, "2:1")
    others = [dict(comment) for comment in api.comments[:3]]
    assert_that(_post(box).outputs["comment-status"]).is_equal_to("updated")
    assert_that(api.comments[:3]).is_equal_to(others)
    assert_that([comment["id"] for comment in api.comments[3:]]).is_equal_to([kept])


def test_untrusted_body_is_made_inert(box: Sandbox, api: FakeGitHub) -> None:
    """A forged body cannot ping, link, embed or carry another marker."""
    _post(
        box,
        "@org/team <!-- lintro-ai-review --> <img src=x> ![i](https://e.example)\n"
        "<details><summary>s</summary>\n</details>\n",
    )
    body = api.comments[0]["body"].split("[Run log]")[0].split("\n", 2)[2]
    for text in ("@org", "<!--", "<img", "](", "https://"):
        assert_that(body).does_not_contain(text)
    assert_that(body).contains("<details><summary>s</summary>")


def test_long_body_is_cut_not_refused(box: Sandbox, api: FakeGitHub) -> None:
    """Padding cannot keep an outdated comment on the pull request."""
    _seed(api, "1:1")
    run = _post(box, "### Lintro check: findings\n" + "@@@@\n" * 20_000)
    assert_that(run.outputs["comment-status"]).is_equal_to("updated")
    body = api.comments[0]["body"]
    assert_that(len(body)).is_less_than(65_536)
    assert_that(body).contains("### Lintro check: findings", "Cut short.", "[Run log]")


@pytest.mark.parametrize("case", ["marker", "long", "link", "outside"])
def test_unusable_body_is_not_posted(box: Sandbox, api: FakeGitHub, case: str) -> None:
    """A foreign marker, an oversized file, a link or another path fails."""
    if case == "marker":
        run = _post(box, marker="<!-- lintro-ai-review -->")
    elif case == "long":
        run = _post(box, "x" * 240_001)
    else:
        secret = box.root / "secret"
        secret.write_text(f"{MARKER}\nsecret", encoding="utf-8")
        link = box.runner_temp / "link"
        link.symlink_to(secret)
        path = link if case == "link" else secret
        run = _run(box, mode="comment", comment_body_path=str(path))
    assert_that(run.failed).is_true()
    assert_that(run.outputs["comment-status"]).is_equal_to("failed")
    assert_that(api.comments).is_empty()


@pytest.mark.parametrize(("rejects", "status"), [(None, "refused"), (403, "forbidden")])
def test_check_job_never_posts(
    box: Sandbox,
    api: FakeGitHub,
    rejects: int | None,
    status: str,
) -> None:
    """A write token is refused, a fork's is forbidden; the verdict stands."""
    api.reject_posts = rejects
    (box.workspace / "a.py").write_text("x = 1\n", encoding="utf-8")
    run = _run(box, runtime="bare", tools="ruff", comment="true")
    assert_that(run.outputs["comment-status"]).is_equal_to(status)
    assert_that(run.outputs["verdict"]).is_equal_to("pass")
    assert_that(run.failed).is_false()
    assert_that(api.comments).is_empty()
    # The same job cannot switch to posting afterwards.
    later = _post(box)
    assert_that(later.outputs["comment-status"]).is_equal_to("refused")
    assert_that(later.failed).is_true()
    assert_that(api.comments).is_empty()


def test_poster_without_access(box: Sandbox, api: FakeGitHub) -> None:
    """A read-only or absent token is reported and is not a failure."""
    api.reject_posts = 403
    assert_that(_post(box).outputs["comment-status"]).is_equal_to("forbidden")
    run = _run(box, mode="comment", **dict.fromkeys(["token"], ""))
    assert_that(run.outputs["comment-status"]).is_equal_to("forbidden")
    assert_that(run.failed).is_false()


def test_outside_a_pull_request(box: Sandbox, api: FakeGitHub) -> None:
    """Without a pull request in the event nothing is requested or written."""
    (box.root / "event.json").write_text("{}", encoding="utf-8")
    assert_that(_post(box).outputs["comment-status"]).is_equal_to("no-pull-request")
    assert_that(api.requests).is_empty()


def test_unknown_account_writes_nothing(box: Sandbox, api: FakeGitHub) -> None:
    """Without the author half of the match there is no post."""
    api.viewer = None
    assert_that(_post(box).outputs["comment-status"]).is_equal_to("failed")
    assert_that(api.writes()).is_empty()
