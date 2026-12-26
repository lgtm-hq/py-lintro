"""Ownership, order and trust of the check action's sticky comment (#3665)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

from actions.check import comment
from actions.review.notice import GitHub
from tests.unit.review_action.harness import (
    POSTER,
    REPOSITORY,
    ActionRun,
    FakeGitHub,
    Sandbox,
    run_action,
    token,
)

MARKER = "<!-- lintro-check:default -->"


def _run(box: Sandbox, **inputs: str) -> ActionRun:
    given = {name.replace("_", "-"): value for name, value in inputs.items()}
    given.setdefault("token", "fixture")
    given.setdefault("comment-mode", "check")
    return run_action(box, given, action=box.action_repo / "actions" / "check")


def _post(
    box: Sandbox,
    text: str = "result\n",
    marker: str = MARKER,
    **inputs: str,
) -> ActionRun:
    body = box.runner_temp / "comment.md"
    body.write_text(f"{marker}\n{text}", encoding="utf-8")
    return _run(box, mode="comment", comment_body_path=str(body), **inputs)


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


@pytest.mark.parametrize(
    ("text", "live"),
    [
        ("@org/team", "@o"),
        ("<!-- lintro-ai-review -->", "<!--"),
        ("<img src=x>", "<img"),
        ("![i](x)", "!["),
        ("[i](x)", "]("),
        ("https://evil.example", "://"),
        ("&#64;octocat", "&#"),
        ("&commat;octocat", "&c"),
        ("www.evil.example/login", "www."),
        ("_WWW.evil.example_", "WWW."),
        ("[x][r]\n\n[r]: //evil.example/r", "]["),
        ("[x][r]\n\n[r]: //evil.example/r", "]:"),
        ("[x][r]\n\n[r]: //evil.example/r", "//"),
        ("[r][]\n\n[r]: evil.example", "]["),
        ("[r]\n\n[r]:\n/evil", "]:"),
        ("x[^1]\n\n[^1]: note", "]:"),
        ("mailto:a@b", "mailto:"),
        ("mailto:a@b", "@b"),
        ("mailto:a&#64;b", "mailto:"),
        ("mailto:a&#64;b", "&#"),
        ("xmpp:a@b", "xmpp:"),
        ("$\\href{https:evil.example}{x}$", "https:"),
        ("#1", "#1"),
        ("\\#1", "#1"),
        ("owner/repo#1", "#1"),
        ("owner/repo/issues/1", "/1"),
        ("owner/repo/pull\\/1", "/1"),
        ("GH-1", "GH-"),
        ("_gh-1_", "gh-"),
        ("GH\\-1", "GH\\-"),
    ],
)
def test_untrusted_body_is_made_inert(
    box: Sandbox,
    api: FakeGitHub,
    text: str,
    live: str,
) -> None:
    """A forged body cannot ping, link, refer, embed or carry another marker.

    GitHub's own renderer turned each of these into plain text as posted.
    """
    assert_that(text).contains(live)
    _post(box, f"{text}\n<details><summary>s</summary>\n</details>\n")
    body = api.comments[0]["body"].split("\n[Run log]")[0].split("\n", 2)[2]
    assert_that(body).does_not_contain(live)
    assert_that(body.replace("\u200b", "")).starts_with(text)
    assert_that(body).contains("<details><summary>s</summary>\n</details>")


@pytest.mark.parametrize("fence", ["```", "~~~", "`````", "~~~~~"])
@pytest.mark.parametrize(
    ("language", "source"),
    [
        ("mermaid", 'graph TD; A; click A "https://evil.example"'),
        ("mermaid", 'graph TD; A; click A "\\\\evil.example"'),
        ("geojson", '{"type":"Point","coordinates":[0,0]}'),
        ("topojson", '{"type":"Topology","objects":{},"arcs":[]}'),
        ("stl", "solid s\nendsolid s"),
        ("math", "x^2"),
    ],
)
def test_no_code_fence_opens(
    box: Sandbox,
    api: FakeGitHub,
    fence: str,
    language: str,
    source: str,
) -> None:
    """GitHub draws no diagram or math block from a forged body, however nested."""
    block = [f"{fence}{language}", *source.split("\n"), fence]
    nested = [
        "\n".join(block),
        "\n".join(f"> {line}" for line in block),
        "\n".join(["- item", "", *(f"  {line}" for line in block)]),
        "\n".join(["<details><summary>s</summary>", "", *block, "", "</details>"]),
    ]
    text = "\n\n".join([*nested, "`one` ``two``"])
    _post(box, f"{text}\n")
    body = api.comments[0]["body"]
    assert_that(body).does_not_contain("```")
    assert_that(body).does_not_contain("~~~")
    assert_that(body.replace("\u200b", "")).contains(fence[:3] + language)
    assert_that(body).contains("`one` ``two``")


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


@pytest.mark.parametrize("mode", ["check", "format"])
def test_write_token_stops_the_check_job(
    box: Sandbox,
    api: FakeGitHub,
    mode: str,
) -> None:
    """With a token that can write, lintro never starts and the job is red."""
    started = box.root / "started"
    lintro = box.root / "bin" / "lintro"
    lintro.unlink()
    lintro.write_text(f"#!/bin/sh\ntouch '{started}'\n", encoding="utf-8")
    lintro.chmod(0o755)
    run = _run(box, mode=mode, runtime="bare", comment="true")
    assert_that(run.outputs["comment-status"]).is_equal_to("refused")
    assert_that(run.returncodes).is_equal_to({"comment": 1, "run": 3})
    assert_that(run.outputs["verdict"]).is_equal_to("no-verdict")
    assert_that(run.summary).contains("Lintro did not run")
    assert_that(started.exists()).is_false()
    assert_that((box.runner_temp / comment.EXECUTED).exists()).is_false()
    assert_that(api.comments).is_empty()


def test_check_job_never_posts(box: Sandbox, api: FakeGitHub) -> None:
    """A fork's token keeps the verdict and the job cannot post afterwards."""
    api.reject_posts = 403
    (box.workspace / "a.py").write_text("x = 1\n", encoding="utf-8")
    run = _run(box, runtime="bare", tools="ruff", comment="true")
    assert_that(run.outputs["comment-status"]).is_equal_to("forbidden")
    assert_that(run.outputs["verdict"]).is_equal_to("pass")
    assert_that(run.failed).is_false()
    assert_that(api.comments).is_empty()
    # The same job cannot switch to posting afterwards.
    api.reject_posts = None
    later = _post(box)
    assert_that(later.outputs["comment-status"]).is_equal_to("refused")
    assert_that(later.failed).is_true()
    assert_that(api.comments).is_empty()


@pytest.mark.parametrize(
    ("code", "limited"),
    [(403, True), (429, True), (500, False), (503, False)],
)
def test_inconclusive_token_test_stops_the_check_job(
    box: Sandbox,
    api: FakeGitHub,
    code: int,
    limited: bool,
) -> None:
    """An unverified token is treated as one that may write."""
    api.reject_posts, api.rate_limited = code, limited
    started = box.root / "started"
    lintro = box.root / "bin" / "lintro"
    lintro.unlink()
    lintro.write_text(f"#!/bin/sh\ntouch '{started}'\n", encoding="utf-8")
    lintro.chmod(0o755)
    run = _run(box, runtime="bare", comment="true")
    assert_that(run.outputs["comment-status"]).is_equal_to("failed")
    assert_that(run.returncodes).is_equal_to({"comment": 0, "run": 3})
    assert_that(run.outputs["verdict"]).is_equal_to("no-verdict")
    assert_that(run.summary).contains("Lintro did not run")
    assert_that(started.exists()).is_false()
    assert_that((box.runner_temp / comment.EXECUTED).exists()).is_false()


@pytest.mark.parametrize(
    ("trusted", "forged"),
    [("check", "format"), ("format", "check")],
)
def test_body_cannot_choose_the_comment(
    box: Sandbox,
    api: FakeGitHub,
    trusted: str,
    forged: str,
) -> None:
    """A body marked for the other mode replaces neither comment."""
    for mode in (trusted, forged):
        _seed(api, "1:1", marker=f"<!-- lintro-{mode}:default -->")
    before = [dict(item) for item in api.comments]
    run = _post(box, marker=f"<!-- lintro-{forged}:default -->", comment_mode=trusted)
    assert_that(run.failed).is_true()
    assert_that(run.outputs["comment-status"]).is_equal_to("failed")
    assert_that(api.comments).is_equal_to(before)
    assert_that(api.writes()).is_empty()


def test_format_poster_updates_its_own_comment(
    box: Sandbox,
    api: FakeGitHub,
) -> None:
    """The format mode's marker is accepted when the caller names it."""
    marker = "<!-- lintro-format:default -->"
    _seed(api, "1:1", marker=marker)
    run = _post(box, marker=marker, comment_mode="format")
    assert_that(run.outputs["comment-status"]).is_equal_to("updated")
    assert_that(api.comments[0]["body"]).contains("result")


def test_duplicate_cleanup_failure_is_red(box: Sandbox, api: FakeGitHub) -> None:
    """A duplicate that stays beside the updated comment is not a success."""
    api.reject_deletes = 500
    _seed(api, "1:1")
    _seed(api, "2:1")
    run = _post(box)
    assert_that(run.outputs["comment-status"]).is_equal_to("failed")
    assert_that(run.outputs["comment-url"]).is_equal_to(api.comments[0]["html_url"])
    assert_that(run.failed).is_true()


def test_superseded_post_is_withdrawn_when_not_listed(
    api: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A listing that lags behind the post cannot leave an orphan comment."""
    _seed(api, "9999:1")
    before = [dict(item) for item in api.comments]
    listed = comment.listing

    def lagging(*args: Any) -> list[dict[str, Any]] | None:
        found = listed(*args)
        return [c for c in found or [] if c["id"] == before[0]["id"]]

    monkeypatch.setattr(comment, "listing", lagging)
    client = GitHub(env={"GITHUB_API_URL": api.url}, token=token("write"))
    base = f"{api.url}/repos/{REPOSITORY}"
    status, url = comment.replace(
        client,
        base,
        f"{base}/issues/7/comments",
        f"{MARKER}\n<!-- lintro-run: 4242:1 -->\nresult\n",
        (4242, 1),
        "",
    )
    assert_that(status).is_equal_to("superseded")
    assert_that(url).is_equal_to(before[0]["html_url"])
    assert_that(api.comments).is_equal_to(before)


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


@pytest.mark.parametrize("author", ["", POSTER])
def test_fork_token_is_forbidden_everywhere(
    box: Sandbox,
    api: FakeGitHub,
    author: str,
) -> None:
    """GraphQL and the post both answer 403 on a fork, which is no failure."""
    api.graphql_status = api.reject_posts = 403
    run = _post(box, comment_author=author)
    assert_that(run.outputs["comment-status"]).is_equal_to("forbidden")
    assert_that(run.failed).is_false()
    assert_that(api.comments).is_empty()


@pytest.mark.parametrize("graphql", [200, 403])
@pytest.mark.parametrize("author", ["", POSTER])
def test_app_token_keeps_one_comment(
    box: Sandbox,
    api: FakeGitHub,
    graphql: int,
    author: str,
) -> None:
    """Without a viewer, only the login its own post proved is cleaned up."""
    api.viewer, api.graphql_status = None, graphql
    _seed(api, "1:1", login="someone")
    _seed(api, "1:1", marker="<!-- lintro-format:default -->")
    others = [dict(item) for item in api.comments]
    _seed(api, "1:1")
    _seed(api, "2:1")
    run = _post(box, comment_author=author)
    assert_that(run.failed).is_false()
    assert_that(run.outputs["comment-status"]).is_equal_to("created")
    assert_that(api.comments[:2]).is_equal_to(others)
    assert_that(api.comments).is_length(3)
    assert_that(api.comments[2]["body"]).contains("lintro-run: 4242:1", "result")
    assert_that(run.outputs["comment-url"]).is_equal_to(api.comments[2]["html_url"])
    assert_that([w.method for w in api.writes()]).is_equal_to(
        ["POST", "DELETE", "DELETE"],
    )


@pytest.mark.parametrize(
    ("author", "writes"),
    [(POSTER, []), ("", ["POST", "DELETE"]), ("someone", ["POST", "DELETE"])],
)
def test_app_token_never_replaces_newer(
    box: Sandbox,
    api: FakeGitHub,
    author: str,
    writes: list[str],
) -> None:
    """A right hint stops the post; otherwise the new comment is withdrawn."""
    api.viewer = None
    _seed(api, "9999:1")
    before = [dict(item) for item in api.comments]
    run = _post(box, comment_author=author)
    assert_that(run.outputs["comment-status"]).is_equal_to("superseded")
    assert_that(run.outputs["comment-url"]).is_equal_to(before[0]["html_url"])
    assert_that(run.failed).is_false()
    assert_that(api.comments).is_equal_to(before)
    assert_that([w.method for w in api.writes()]).is_equal_to(writes)


def test_app_token_cleanup_failure_is_red(box: Sandbox, api: FakeGitHub) -> None:
    """An outdated comment left beside the new one is not reported as success."""
    api.viewer, api.reject_deletes = None, 500
    _seed(api, "1:1")
    run = _post(box)
    assert_that(run.outputs["comment-status"]).is_equal_to("failed")
    assert_that(run.outputs["comment-url"]).is_equal_to(api.comments[1]["html_url"])
    assert_that(run.failed).is_true()


@pytest.mark.parametrize("graphql", [401, 502])
def test_viewer_outage_writes_nothing(
    box: Sandbox,
    api: FakeGitHub,
    graphql: int,
) -> None:
    """An outage or a bad token is not mistaken for an App token."""
    api.graphql_status = graphql
    run = _post(box)
    assert_that(run.outputs["comment-status"]).is_equal_to("failed")
    assert_that(run.failed).is_true()
    assert_that(api.writes()).is_empty()


@pytest.mark.parametrize(
    ("code", "limited", "status"),
    [(403, False, "forbidden"), (403, True, "failed"), (404, False, "failed")],
)
def test_rejected_update(
    box: Sandbox,
    api: FakeGitHub,
    code: int,
    limited: bool,
    status: str,
) -> None:
    """Only a missing permission is green; a limit or a lost comment is not."""
    _seed(api, "1:1")
    api.reject_patches, api.rate_limited = code, limited
    run = _post(box)
    assert_that(run.outputs["comment-status"]).is_equal_to(status)
    assert_that(run.failed).is_equal_to(status == "failed")


def test_malformed_comment_entries_are_skipped(box: Sandbox, api: FakeGitHub) -> None:
    """Entries that are not comments neither crash the poster nor match."""
    junk: list[object] = [None, "x", {"id": 1, "user": None, "body": None}]
    api.comments += junk  # type: ignore[arg-type]
    assert_that(_post(box).outputs["comment-status"]).is_equal_to("created")
    assert_that(api.comments[:3]).is_equal_to(junk)


@pytest.mark.parametrize(
    "inputs",
    [
        {"mode": "fix", "comment": "true"},
        {"mode": "check", "comment": "yes"},
        {"mode": "comment", "comment": "yes"},
        {"mode": "comment", "comment_mode": ""},
        {"mode": "comment", "comment_mode": "comment"},
        {"mode": "comment", "comment_author": "not a login"},
    ],
)
def test_bad_input_reaches_no_api(
    box: Sandbox,
    api: FakeGitHub,
    inputs: dict[str, str],
) -> None:
    """An unknown value is an error before the token is used."""
    run = _run(box, **inputs)
    assert_that(run.failed).is_true()
    assert_that(run.outputs["comment-status"]).is_equal_to("failed")
    assert_that(api.requests).is_empty()


@pytest.mark.parametrize(
    ("url", "written"),
    [
        ("https://github.com/o/r/pull/7#issuecomment-1", True),
        ("https://github.com/o\nverdict=pass", False),
        ("javascript:alert(1)", False),
    ],
)
def test_comment_url_is_validated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    written: bool,
) -> None:
    """A URL from the API cannot add a line to the output file."""
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("INPUT_MODE", "comment")
    monkeypatch.setattr(comment, "post", lambda env: ("created", url))
    assert_that(comment.main()).is_equal_to(0)
    assert_that(output.read_text(encoding="utf-8")).is_equal_to(
        f"comment-status=created\ncomment-url={url if written else ''}\n",
    )
