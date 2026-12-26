"""Own the sticky comment of the public check action (#3665).

The only code in this action that sees a token. It imports nothing from lintro
and reads no checkout, so ``mode: comment`` works in a job that has neither.

In ``mode: check`` or ``format`` it never posts. That job is about to run pull
request content, so with ``comment: true`` it only reports ``refused`` when the
token could write, ``forbidden`` when it could not and ``failed`` when GitHub
did not say. A refusal fails the step. The next one runs lintro after neither a
refusal nor a failure.

In ``mode: comment`` it posts the body an earlier job produced. That file is
untrusted: it must open with the marker of the caller's ``comment-mode`` and
key, it is bounded, and links,
images, mentions, references, HTML, code fences and further markers in it are made
inert. The comment is matched by marker and author together and ordered by
workflow run, so an older run never replaces a newer one.

GitHub does not name the account of an App installation token. Such a token
posts first, learns its login from that confirmed write, and only then deletes
its own older comments (the rule of ``actions/review/notice.py``).
"""

from __future__ import annotations

import os
import re
import stat
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

# Appended, so nothing in the action repository can shadow the stdlib.
sys.path.append(str(Path(__file__).resolve().parents[2]))

from actions._lib import event

if TYPE_CHECKING:
    from actions.review.notice import GitHub

__all__ = ["main"]

#: Written by check.py in this job's RUNNER_TEMP before it runs lintro.
EXECUTED = ".lintro-check-executed"
_KEY = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_RUN = re.compile(r"<!-- lintro-run: ([0-9]{1,20}:[0-9]{1,6}) -->")
_MAX_BODY = 60_000
_PAGE_SIZE = 100
_MAX_PAGES = 50
_UNPROCESSABLE = 422
#: Where GitHub's renderer starts a link, image, mention, reference, footnote,
#: entity or HTML. Word boundaries would be wrong: ``_GH-1_`` is a reference. A
#: backslash can stand before punctuation, because references are resolved after
#: it is removed. Math takes a link from its scheme alone. A diagram fence can
#: carry links that GitHub cleans of the inserted space, so every run of three
#: backticks or tildes is broken and no fence opens. Code spans stay as written.
_LIVE = re.compile(
    r"<(?!/?(?:details|summary)>)|[&@]|!(?=\[)|\](?=[(\[:])|/(?=\\?[/0-9])"
    r"|#(?=[0-9])|`(?=``)|~(?=~~)|(?i:www(?=\\?\.)|gh(?=\\?-[0-9])"
    r"|(?:https?|mailto|xmpp)(?=\\?:))",
)


def pull_number(env: Mapping[str, str]) -> int | None:
    """Return the pull request that triggered this workflow.

    Args:
        env: Step environment.

    Returns:
        Its number from the runner's event file, never from job data.
    """
    number = event.pull_request(env).get("number")
    return number if type(number) is int and number > 0 else None


def _rejected(api: GitHub, missing: str = "forbidden") -> str:
    """Classify the API call that was just rejected.

    Args:
        api: Client that made it.
        missing: What a 404 means. GitHub hides what a token cannot see behind
            one, but not a comment that was just listed.

    Returns:
        ``forbidden`` for a token without access, else ``failed``.
    """
    status = {403: "forbidden", 404: missing}.get(api.status, "failed")
    if api.limited:
        status = "failed"
    if status == "failed":
        cause = "rate limit" if api.limited else f"HTTP {api.status}"
        print(f"::warning::GitHub did not answer as expected ({cause}).")
    return status


def probe(api: GitHub, comments: str) -> str:
    """Find out whether the token can comment, without commenting.

    GitHub checks access before content, so an empty body is rejected as
    invalid only for a token that could have posted a valid one.

    Args:
        api: Client.
        comments: Comment collection URL.

    Returns:
        ``refused`` when it can write, ``forbidden`` or ``failed``.
    """
    code, _ = api.call("POST", comments, {"body": ""})
    return "refused" if code == _UNPROCESSABLE else _rejected(api)


def read_body(env: Mapping[str, str]) -> tuple[str, str]:
    """Read and neutralise the body another job produced.

    Args:
        env: Step environment.

    Returns:
        The marker and the inert Markdown below it.

    Raises:
        ValueError: If the file is unusable or belongs to another comment.
    """
    key = env["INPUT_COMMENT_KEY"]
    if not _KEY.fullmatch(key):
        raise ValueError("comment-key is invalid")
    roots = [Path(env[name]).resolve() for name in ("GITHUB_WORKSPACE", "RUNNER_TEMP")]
    path = roots[0] / env["INPUT_COMMENT_BODY_PATH"]
    try:
        info = path.lstat()
        resolved = path.resolve(strict=True)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_size > _MAX_BODY * 4
            or not any(resolved.is_relative_to(root) for root in roots)
        ):
            raise ValueError("comment-body-path is not a bounded file in this job")
        text = resolved.read_text(encoding="utf-8")
    except (OSError, RuntimeError, UnicodeDecodeError):
        raise ValueError("comment-body-path cannot be read") from None
    marker, _, body = text.partition("\n")
    # The caller names the mode: the file must not choose which comment it is.
    if marker != f"<!-- lintro-{env['INPUT_COMMENT_MODE']}:{key} -->":
        raise ValueError("comment-body-path does not match comment-mode and key")
    # A zero-width space breaks each construct and stays invisible in code spans.
    body = _LIVE.sub("\\g<0>\u200b", body)
    if len(body) > _MAX_BODY:
        # Cut rather than refuse: a refusal would leave an outdated comment up.
        body = body[:_MAX_BODY].rpartition("\n")[0] + "\n\n</details>\n\nCut short.\n"
    return marker, body


def listing(
    api: GitHub,
    comments: str,
    author: str,
    marker: str,
) -> list[dict[str, Any]] | None:
    """List one account's comments that open with the marker.

    Args:
        api: Client.
        comments: Comment collection URL.
        author: REST login.
        marker: First line that identifies the comment.

    Returns:
        Its comments, oldest first, or None when GitHub did not list them all.
    """
    mine: list[dict[str, Any]] = []
    for page in range(1, _MAX_PAGES + 1):
        code, data = api.call("GET", f"{comments}?per_page={_PAGE_SIZE}&page={page}")
        if code != 200 or not isinstance(data, list):
            return None
        for item in data:
            if not isinstance(item, dict) or type(item.get("id")) is not int:
                continue
            user, body = item.get("user"), item.get("body")
            if (
                isinstance(user, dict)
                and user.get("login") == author
                and isinstance(body, str)
                and body.splitlines()[:1] == [marker]
            ):
                mine.append(item)
        if len(data) < _PAGE_SIZE:
            return mine
    return None


def newer(mine: list[dict[str, Any]], attempt: tuple[int, int]) -> str | None:
    """Look for a comment that a newer run wrote.

    Args:
        mine: One account's comments for the marker.
        attempt: This run's ordering key.

    Returns:
        Its URL, or None when there is none.
    """
    from actions.review.notice import attempt_key

    for item in mine:
        match = _RUN.fullmatch((item["body"].splitlines()[1:2] or [""])[0])
        other = attempt_key(match.group(1)) if match else None
        if other is not None and other > attempt:
            return str(item.get("html_url") or "")
    return None


def delete(api: GitHub, base: str, items: list[dict[str, Any]]) -> bool:
    """Delete comments that this token's account verifiably wrote.

    Args:
        api: Client.
        base: Repository API URL.
        items: Comments.

    Returns:
        Whether all of them are gone.
    """
    gone = True
    for item in items:
        code, _ = api.call("DELETE", f"{base}/issues/comments/{item['id']}")
        if code not in {204, 404}:
            print(f"::warning::Could not delete an old comment (HTTP {code}).")
            gone = False
    return gone


def upsert(
    api: GitHub,
    base: str,
    number: int,
    text: str,
    attempt: tuple[int, int],
    hint: str,
) -> tuple[str, str]:
    """Create or update this account's one comment for the marker.

    Args:
        api: Client.
        base: Repository API URL.
        number: Pull request number.
        text: Complete new comment; its first line is the marker.
        attempt: This run's ordering key.
        hint: ``comment-author``, used only when GitHub does not name the
            token's account.

    Returns:
        ``comment-status`` and the comment's URL.
    """
    comments = f"{base}/issues/{number}/comments"
    marker = text.partition("\n")[0]
    author = api.viewer()
    if author is None:
        # An outage is not an App token: posting then would leave a duplicate.
        if api.limited or api.status not in {200, 403}:
            return _rejected(api), ""
        return replace(api, base, comments, text, attempt, hint)
    mine = listing(api, comments, author, marker)
    if mine is None:
        return _rejected(api), ""
    link = newer(mine, attempt)
    if link is not None:
        return "superseded", link
    if mine:
        url = f"{base}/issues/comments/{mine[0]['id']}"
        code, data = api.call("PATCH", url, {"body": text})
    else:
        code, data = api.call("POST", comments, {"body": text})
    if code not in {200, 201}:
        return _rejected(api, "failed" if mine else "forbidden"), ""
    link = str(data.get("html_url") or "") if isinstance(data, dict) else ""
    # Two runs that both found no comment leave a duplicate; the next one heals it.
    if not delete(api, base, mine[1:]):
        return "failed", link
    return "updated" if mine else "created", link


def replace(
    api: GitHub,
    base: str,
    comments: str,
    text: str,
    attempt: tuple[int, int],
    hint: str,
) -> tuple[str, str]:
    """Post a new comment, then delete the ones it replaces.

    For a token whose account GitHub does not name. Only the reply to the post
    proves the login, so nothing is edited or deleted before it.

    Args:
        api: Client.
        base: Repository API URL.
        comments: Comment collection URL.
        text: Complete new comment; its first line is the marker.
        attempt: This run's ordering key.
        hint: Unverified login. A newer comment by it stops the post.

    Returns:
        ``comment-status`` and the comment's URL.
    """
    marker = text.partition("\n")[0]
    if hint:
        hinted = listing(api, comments, hint, marker)
        if hinted is None:
            return _rejected(api), ""
        link = newer(hinted, attempt)
        if link is not None:
            return "superseded", link
    code, data = api.call("POST", comments, {"body": text})
    if code != 201 or not isinstance(data, dict):
        return _rejected(api), ""
    user, created = data.get("user"), data.get("id")
    login = user.get("login") if isinstance(user, dict) else None
    link = str(data.get("html_url") or "")
    mine = None
    if isinstance(login, str) and login and type(created) is int:
        mine = listing(api, comments, login, marker)
        if hint and login != hint:
            print("::warning::comment-author is not the account that posted.")
    if mine is None:
        print("::error::Posted, but older comments could not be looked up.")
        return "failed", link
    overtaken = newer(mine, attempt)
    if overtaken is not None:
        # By the id from the reply: the listing may not show the new comment yet.
        gone = delete(api, base, [{"id": created}])
        return ("superseded", overtaken) if gone else ("failed", link)
    older = [item for item in mine if item["id"] < created]
    return ("created" if delete(api, base, older) else "failed"), link


def post(env: Mapping[str, str]) -> tuple[str, str]:
    """Report or write the comment.

    Args:
        env: Step environment.

    Returns:
        ``comment-status`` and URL.
    """
    mode, wanted = env["INPUT_MODE"], env["INPUT_COMMENT"]
    if mode not in {"check", "format", "comment"} or wanted not in {"true", "false"}:
        # In a job that would run lintro, the next step names the bad input.
        print("::error::mode or comment has an unknown value")
        return "failed", ""
    posting = mode == "comment"
    if posting and env["INPUT_COMMENT_MODE"] not in {"check", "format"}:
        print("::error::mode comment needs comment-mode check or format")
        return "failed", ""
    if not posting and wanted == "false":
        return "disabled", ""
    if posting and (Path(env["RUNNER_TEMP"]) / EXECUTED).exists():
        print("::error::This job ran lintro on repository content. Post from another.")
        return "refused", ""
    number = pull_number(env)
    if number is None:
        return "no-pull-request", ""
    if not env["INPUT_TOKEN"]:
        return "forbidden", ""
    # Imported late: a run that does not comment needs no Python 3.10.
    from actions.review.notice import _LOGIN_RE, GitHub, attempt_key, run_link

    api = GitHub(env=env, token=env["INPUT_TOKEN"])
    base = f"{api.api}/repos/{env['GITHUB_REPOSITORY']}"
    if not posting:
        return probe(api, f"{base}/issues/{number}/comments"), ""
    hint = env["INPUT_COMMENT_AUTHOR"]
    if hint and not _LOGIN_RE.fullmatch(hint):
        print("::error::comment-author must be a login, such as my-app[bot]")
        return "failed", ""
    try:
        marker, body = read_body(env)
    except ValueError as error:
        print(f"::error::{error}")
        return "failed", ""
    run = f"{env['GITHUB_RUN_ID']}:{env['GITHUB_RUN_ATTEMPT']}"
    attempt = attempt_key(run)
    if attempt is None:
        return "failed", ""
    link = run_link(env)
    footer = f"\n[Run log]({link})\n" if link else ""
    text = f"{marker}\n<!-- lintro-run: {run} -->\n{body}{footer}"
    return upsert(api, base, number, text, attempt, hint)


def main() -> int:
    """Set the comment outputs.

    Returns:
        1 when the job was refused or the posting job failed to post, else 0.
    """
    status, url = post(os.environ)
    if url:
        from actions.review.notice import _URL_RE

        url = url if _URL_RE.fullmatch(url) else ""
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(f"comment-status={status}\ncomment-url={url}\n")
    if status in {"refused", "forbidden", "failed", "superseded"}:
        print(f"::warning::Lintro comment: {status}")
    posting = os.environ["INPUT_MODE"] == "comment"
    return int(status == "refused" or (posting and status == "failed"))


if __name__ == "__main__":
    raise SystemExit(main())
