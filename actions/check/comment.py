"""Own the sticky comment of the public check action (#3665).

The only code in this action that sees a token. It imports nothing from lintro
and reads no checkout, so ``mode: comment`` works in a job that has neither.

In ``mode: check`` or ``format`` it never posts. That job is about to run pull
request content, so with ``comment: true`` it only reports ``refused`` when the
token could write and ``forbidden`` when it could not.

In ``mode: comment`` it posts the body an earlier job produced. That file is
untrusted: it must open with this action's marker, it is bounded, and links,
images, mentions, HTML and further markers in it are made inert. The comment is
matched by marker and author together and ordered by workflow run, so an older
run never replaces a newer one.
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

# Appended, so nothing in the action repository can shadow the stdlib.
sys.path.append(str(Path(__file__).resolve().parents[2]))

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
#: Statuses that turn the posting job red; the rest are normal outcomes.
_RED = frozenset({"refused", "failed"})


def pull_number(env: Mapping[str, str]) -> int | None:
    """Return the pull request that triggered this workflow.

    Args:
        env: Step environment.

    Returns:
        Its number from the runner's event file, never from job data.
    """
    try:
        event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        number = event["pull_request"]["number"]
    except (KeyError, OSError, TypeError, ValueError):
        return None
    return number if type(number) is int and number > 0 else None


def _status(code: int) -> str:
    """Classify a rejected API call.

    Args:
        code: HTTP status.

    Returns:
        ``forbidden`` for a token without access, else ``failed``.
    """
    return "forbidden" if code in {403, 404} else "failed"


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
    return "refused" if code == _UNPROCESSABLE else _status(code)


def read_body(env: Mapping[str, str]) -> tuple[str, str]:
    """Read and neutralise the body another job produced.

    Args:
        env: Step environment.

    Returns:
        The marker and the inert Markdown below it.

    Raises:
        ValueError: If the file is unusable or belongs to another comment key.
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
    if marker not in {f"<!-- lintro-{mode}:{key} -->" for mode in ("check", "format")}:
        raise ValueError("comment-body-path does not match comment-key")
    # A zero-width space breaks each construct and stays invisible in code spans.
    body = re.sub(r"<(?!/?(?:details|summary)>)", "<\u200b", body)
    body = body.replace("@", "@\u200b").replace("](", "]\u200b(")
    body = body.replace("![", "!\u200b[").replace("://", ":\u200b//")
    if len(body) > _MAX_BODY:
        # Cut rather than refuse: a refusal would leave an outdated comment up.
        body = body[:_MAX_BODY].rpartition("\n")[0] + "\n\n</details>\n\nCut short.\n"
    return marker, body


def upsert(
    api: GitHub,
    base: str,
    number: int,
    marker: str,
    text: str,
    attempt: tuple[int, int],
) -> tuple[str, str]:
    """Create or update this account's one comment for the marker.

    Args:
        api: Client.
        base: Repository API URL.
        number: Pull request number.
        marker: First line that identifies the comment.
        text: Complete new comment.
        attempt: This run's ordering key.

    Returns:
        ``comment-status`` and the comment's URL.
    """
    from actions.review.notice import attempt_key

    author = api.viewer()
    if author is None:
        print("::error::GitHub did not name the token's account.")
        return "failed", ""
    comments = f"{base}/issues/{number}/comments"
    mine: list[dict[str, Any]] = []
    for page in range(1, _MAX_PAGES + 1):
        code, data = api.call("GET", f"{comments}?per_page={_PAGE_SIZE}&page={page}")
        if code != 200 or not isinstance(data, list):
            return _status(code), ""
        mine += [
            item
            for item in data
            if (item.get("user") or {}).get("login") == author
            and (item.get("body") or "").splitlines()[:1] == [marker]
        ]
        if len(data) < _PAGE_SIZE:
            break
    else:
        return "failed", ""
    for item in mine:
        line = (item["body"].splitlines()[1:2] or [""])[0]
        match = _RUN.fullmatch(line)
        other = attempt_key(match.group(1)) if match else None
        if other is not None and other > attempt:
            return "superseded", str(item.get("html_url") or "")
    if mine:
        url = f"{base}/issues/comments/{int(mine[0]['id'])}"
        code, data = api.call("PATCH", url, {"body": text})
    else:
        code, data = api.call("POST", comments, {"body": text})
    if code not in {200, 201}:
        return _status(code), ""
    # Two runs that both found no comment leave a duplicate; the next one heals it.
    for item in mine[1:]:
        code, _ = api.call("DELETE", f"{base}/issues/comments/{int(item['id'])}")
        if code != 204:
            print(f"::warning::Could not delete a duplicate comment (HTTP {code}).")
    link = str(data.get("html_url") or "") if isinstance(data, dict) else ""
    return "updated" if mine else "created", link


def post(env: Mapping[str, str]) -> tuple[str, str]:
    """Report or write the comment.

    Args:
        env: Step environment.

    Returns:
        ``comment-status`` and URL.
    """
    posting = env["INPUT_MODE"] == "comment"
    if not posting and env["INPUT_COMMENT"] != "true":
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
    from actions.review.notice import GitHub, attempt_key, run_link

    api = GitHub(env=env, token=env["INPUT_TOKEN"])
    base = f"{api.api}/repos/{env['GITHUB_REPOSITORY']}"
    if not posting:
        return probe(api, f"{base}/issues/{number}/comments"), ""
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
    return upsert(api, base, number, marker, text, attempt)


def main() -> int:
    """Set the comment outputs.

    Returns:
        1 when the posting job failed to post, else 0. In a job that runs
        lintro the comment never changes the verdict.
    """
    status, url = post(os.environ)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(f"comment-status={status}\ncomment-url={url}\n")
    if status in {"refused", "forbidden", "failed", "superseded"}:
        print(f"::warning::Lintro comment: {status}")
    return int(os.environ["INPUT_MODE"] == "comment" and status in _RED)


if __name__ == "__main__":
    raise SystemExit(main())
