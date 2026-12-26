"""Own the "review did not run" notice for the public review action (#3663).

Run with ``/usr/bin/python3 -I -S``. Standard library only, and nothing here
imports lintro: the caller's finalizer job runs this file with no checkout of
its repository and no working lintro install.

``report``
    The review action's last step (``if: always()``). It reads the
    preflight state and the CLI's result file, posts or reconciles the
    failure notice when the CLI could not, clears this attempt's stale
    notices after a delivered review, sets the action's outputs, writes the
    job summary and returns the verdict.
``finalize``
    The caller's finalizer job, for what no in-job step can see: a failure
    before the action started, runner loss and a job timeout, plus a retry
    of a cleanup the review job could not finish. Inputs are the review
    job's result, the repository, the pull request number, the expected head
    SHA and the run URL; the posting token comes from ``GITHUB_TOKEN``. It
    reads the pull request's metadata and this account's own notices, never
    pull request content.

Rules shared by both, and by ``lintro review`` itself
(``lintro/ai/review/lifecycle/notices.py``):

- Nothing is written before :func:`verify_pull` confirms the pull request,
  its base repository and that its head is still the expected SHA. A moved
  head is ``superseded``; unreadable metadata writes nothing and fails.
- A notice opens with the marker and the attempt ID. Only the posting
  account's notices are edited or deleted.
- Attempts are ordered by ``(GITHUB_RUN_ID, GITHUB_RUN_ATTEMPT)``, never by
  comment ID. An attempt never publishes over, clears or deletes a newer
  attempt's notice, and after writing it checks again and withdraws its own
  notice if a newer one appeared meanwhile.
- A cleanup that GitHub refused is reported (``unsettled`` or ``uncleared``)
  and retried by the finalizer, which never posts a failure notice for a
  delivered review, even when the report could not re-verify the target.
- The head is re-verified immediately before every POST and DELETE.
- A delivered board carries a hidden delivery stamp. A finalizer that finds
  a newer attempt's stamp posts nothing; one that finds its own attempt's
  stamp only clears.
- Deletion needs a verified login: the GraphQL viewer, the author of a
  comment this attempt confirmed writing, or the author of the notice it
  just created. ``notice-author`` alone authorizes nothing.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import platform
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, replace
from email.message import Message
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlsplit

if tuple(map(int, platform.python_version_tuple()[:2])) < (3, 10):
    sys.exit("The review action needs Python 3.10 or later at /usr/bin/python3.")

__all__ = ["main"]

MARKER: Final[str] = "<!-- lintro-ai-review-failure-notice -->"
HEADING: Final[str] = "## Latest review attempt did not complete"
STICKY: Final[str] = "<!-- lintro-ai-review -->"
BOARD_NOT_UPDATED: Final[str] = (
    "The findings board in the sticky comment was not updated."
)

#: Reasons that turn the check red whatever ``blocking`` says: an
#: authentication failure, incomplete coverage, and the action's refusals.
RED_REASONS: Final[frozenset[str]] = frozenset(
    {
        "auth_failed",
        "no_credential",
        "credential_invalid",
        "partial",
        "nothing_reviewed",
        "budget",
        "result_unverified",
    },
)

#: On-request scopes only their requester can ask for again, with the command
#: that does: the push run of a new head reviews only the delta.
REQUEST_COMMANDS: Final[dict[str, str]] = {
    "full": "`@lintro review`",
    "paths": "`@lintro review <path...>` with the same paths",
}

#: On-request scopes a head move must not drop.
REQUEST_MODES: Final[frozenset[str]] = frozenset(REQUEST_COMMANDS)

#: Marks the comment that says a requested review was not delivered. It is not
#: the failure-notice marker on purpose: the push run that follows the head
#: move retires failure notices, and would erase the only trace of the request.
DROPPED_MARKER: Final[str] = "<!-- lintro-ai-review-request-dropped -->"

#: Skips after which no notice is owed (docs/github-integration.md).
QUIET_SKIPS: Final[frozenset[str]] = frozenset(
    {"already_reviewed", "converged", "no_changes"},
)

#: ``comment-status`` values meaning nothing is left for the finalizer.
SETTLED: Final[frozenset[str]] = frozenset(
    {"posted", "reconciled", "cli", "not-owed", "disabled", "skipped", "superseded"},
)

#: ``comment-status`` values that leave the pull request unsettled.
UNSETTLED: Final[frozenset[str]] = frozenset(
    {"failed", "unverified", "unsettled", "uncleared"},
)

#: The CLI's reason when ``--expect-head-sha`` saw another head.
HEAD_MOVED: Final[str] = "pr-head-moved"

JOB_RESULTS: Final[frozenset[str]] = frozenset(
    {"success", "failure", "cancelled", "skipped"},
)

_REPO_RE: Final = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
_PR_RE: Final = re.compile(r"[1-9][0-9]{0,9}")
_SHA_RE: Final = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_CODE_RE: Final = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_LOGIN_RE: Final = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:\[bot\])?")
_URL_RE: Final = re.compile(r"https://[A-Za-z0-9._~:/?#@!$&'*+,;=%-]{1,500}")
_ATTEMPT_RE: Final = re.compile(r"([0-9]{1,20}):([0-9]{1,6})")
_ATTEMPT_LINE_RE: Final = re.compile(r"<!-- attempt_id: ([^ ]{1,64}) -->")
_STAMP_RE: Final = re.compile(
    r"<!-- lintro-ai-review-delivered: ([0-9]{1,20}:[0-9]{1,6}) -->\s*\Z",
)
_PAGE_SIZE: Final = 100
_MAX_PAGES: Final = 50
_TIMEOUT_SECONDS: Final = 30
_ERROR_BYTES: Final = 4096
_HTTP_OK: Final = 200
_HTTP_ERROR: Final = 300


@dataclass(frozen=True, slots=True, kw_only=True)
class Target:
    """The pull request a notice belongs to."""

    repository: str
    pr_number: int
    head_sha: str
    attempt_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Comment:
    """One failure notice written by the posting account."""

    comment_id: int
    body: str
    url: str


@dataclass(frozen=True, slots=True, kw_only=True)
class PullCheck:
    """What the pull request's live metadata says about the target."""

    state: str
    fork: bool = False
    head_sha: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class Verdict:
    """What the attempt produced and what it owes the pull request."""

    status: str
    reason: str
    detail: str
    guidance: str
    owed: bool = True
    red: bool = False
    exit_code: str = ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect, so the token never follows one."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        """Answer every redirect with "do not follow".

        Args:
            req: The request that was redirected.
            fp: The response body stream.
            code: The redirect status.
            msg: The status message.
            headers: The response headers.
            newurl: Where the server redirected to.

        Returns:
            None, which makes urllib raise the 3xx as an HTTPError.
        """
        del req, fp, code, msg, headers, newurl
        return None


class GitHub:
    """Minimal REST and GraphQL client for one token."""

    def __init__(self, *, env: Mapping[str, str], token: str) -> None:
        """Bind the API base URLs and the token.

        Args:
            env: Step environment (``GITHUB_API_URL``, ``GITHUB_GRAPHQL_URL``).
            token: GitHub token.
        """
        self.api = _base_url(env.get("GITHUB_API_URL") or "https://api.github.com")
        self.graphql = _base_url(
            env.get("GITHUB_GRAPHQL_URL") or f"{self.api}/graphql",
        )
        self.token = token
        #: Status of the latest call, 0 when no reply arrived.
        self.status = 0
        #: Whether the latest reply says the rate limit is used up. GitHub sends
        #: that as 403 too, and for GraphQL even as 200.
        self.limited = False
        self._opener = urllib.request.build_opener(_NoRedirect())

    def call(
        self,
        method: str,
        url: str,
        payload: Mapping[str, Any] | None = None,
    ) -> tuple[int, Any]:
        """Send one request; the token is never forwarded to a redirect.

        Args:
            method: HTTP method.
            url: Absolute URL under one of the bound bases.
            payload: JSON body.

        Returns:
            Status (0 when no reply arrived) and the decoded body, if any.
        """
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "lintro-review-action",
            },
        )
        request.add_unredirected_header("Authorization", f"Bearer {self.token}")
        self.status, self.limited = 0, False
        try:
            # The base URL is https (or loopback http) by _base_url.
            # nosemgrep: dynamic-urllib-use-detected
            with self._opener.open(  # nosec B310 - https or loopback, no redirects
                request,
                timeout=_TIMEOUT_SECONDS,
            ) as reply:
                raw = reply.read()
                status = reply.status
                self.limited = _limited(reply.headers)
        except urllib.error.HTTPError as error:
            self.status = error.code
            self.limited = _limited(error.headers) or _names_rate_limit(error)
            return error.code, None
        except (urllib.error.URLError, OSError):
            return 0, None
        self.status = status
        try:
            return status, json.loads(raw) if raw else None
        except ValueError:
            return status, None

    def viewer(self) -> str | None:
        """Return this token's REST login, when GraphQL will say.

        Returns:
            The login, with ``[bot]`` for an App, or None.
        """
        status, data = self.call(
            "POST",
            self.graphql,
            {"query": "query { viewer { __typename login } }"},
        )
        viewer = (data or {}).get("data", {}) if isinstance(data, dict) else {}
        viewer = viewer.get("viewer") if isinstance(viewer, dict) else None
        if not _ok(status) or not isinstance(viewer, dict):
            return None
        login = viewer.get("login")
        if not isinstance(login, str) or not _LOGIN_RE.fullmatch(login):
            return None
        if viewer.get("__typename") == "Bot" and not login.endswith("[bot]"):
            login += "[bot]"
        return login


def _limited(headers: Message) -> bool:
    return headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers


def _names_rate_limit(error: urllib.error.HTTPError) -> bool:
    # A secondary limit can arrive with neither header.
    try:
        return b"rate limit" in error.read(_ERROR_BYTES).lower()
    except (OSError, http.client.HTTPException):
        return False


def _ok(status: int) -> bool:
    return _HTTP_OK <= status < _HTTP_ERROR


def _base_url(value: str) -> str:
    parts = urlsplit(value)
    loopback = parts.hostname in {"127.0.0.1", "localhost"}
    if parts.scheme != "https" and not (parts.scheme == "http" and loopback):
        msg = f"refusing a non-https GitHub API URL: {value}"
        raise ValueError(msg)
    return value.rstrip("/")


def _full_name(pull: Mapping[str, Any], side: str) -> str | None:
    part = pull.get(side)
    repo = part.get("repo") if isinstance(part, dict) else None
    name = repo.get("full_name") if isinstance(repo, dict) else None
    return name.lower() if isinstance(name, str) else None


def verify_pull(api: GitHub, target: Target) -> PullCheck:
    """Check the live pull request before anything is written for it.

    Args:
        api: Client; its token needs pull request read access.
        target: Expected repository, number and head.

    Returns:
        ``match``, ``moved``, ``foreign`` (number or base repository differ)
        or ``unverifiable``, and whether the head lives in a fork.
    """
    url = f"{api.api}/repos/{target.repository}/pulls/{target.pr_number}"
    status, pull = api.call("GET", url)
    if status != _HTTP_OK or not isinstance(pull, dict):
        return PullCheck(state="unverifiable")
    if (
        pull.get("number") != target.pr_number
        or _full_name(pull, "base") != target.repository.lower()
    ):
        return PullCheck(state="foreign")
    head = pull.get("head")
    sha = head.get("sha") if isinstance(head, dict) else None
    if not isinstance(sha, str) or not _SHA_RE.fullmatch(sha):
        return PullCheck(state="unverifiable")
    fork = _full_name(pull, "head") != target.repository.lower()
    state = "match" if sha == target.head_sha else "moved"
    return PullCheck(state=state, fork=fork, head_sha=sha)


def attempt_key(attempt_id: str | None) -> tuple[int, int] | None:
    """Return the ordering key of an Actions attempt ID.

    Args:
        attempt_id: ``RUN_ID:RUN_ATTEMPT``.

    Returns:
        ``(run_id, run_attempt)``, or None when it cannot be ordered.
    """
    match = _ATTEMPT_RE.fullmatch(attempt_id or "")
    return (int(match.group(1)), int(match.group(2))) if match else None


def notice_key(body: str) -> tuple[int, int] | None:
    """Return the ordering key of a notice's attempt line.

    Args:
        body: Notice body.

    Returns:
        The key, or None for a legacy or non-Actions notice.
    """
    lines = body.splitlines()
    match = _ATTEMPT_LINE_RE.fullmatch(lines[1]) if len(lines) > 1 else None
    return attempt_key(match.group(1)) if match else None


def is_newer(body: str, current: tuple[int, int] | None) -> bool:
    """Return whether a notice belongs to an attempt newer than *current*.

    Args:
        body: Notice body.
        current: This attempt's key.

    Returns:
        True only when both keys are known and the notice's is greater.
    """
    key = notice_key(body)
    return current is not None and key is not None and key > current


def prefix(attempt_id: str) -> str:
    """Return the two opening lines that identify an attempt's notice.

    Args:
        attempt_id: ``GITHUB_RUN_ID:GITHUB_RUN_ATTEMPT``.

    Returns:
        Marker and attempt lines.
    """
    return f"{MARKER}\n<!-- attempt_id: {attempt_id} -->"


def render(*, target: Target, detail: str, guidance: str) -> str:
    """Render a notice with the CLI's layout and wording.

    Args:
        target: Pull request and attempt.
        detail: One-line cause from a fixed table.
        guidance: What to do next, from a fixed table.

    Returns:
        The comment body.
    """
    head = f" Head commit: `{target.head_sha}`." if target.head_sha else ""
    return (
        f"{prefix(target.attempt_id)}\n{HEADING}\n\n> {detail}\n\n{guidance}\n\n"
        f"{BOARD_NOT_UPDATED}{head}"
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class Owned:
    """What the posting account has on the pull request."""

    notices: list[Comment]
    delivered: tuple[int, int] | None = None


def delivered_key(body: str) -> tuple[int, int] | None:
    """Return the attempt a sticky's trailing delivery stamp names.

    Args:
        body: Sticky body.

    Returns:
        The key, or None when the sticky carries no stamp.
    """
    match = _STAMP_RE.search(body)
    return attempt_key(match.group(1)) if match else None


def list_owned(api: GitHub, target: Target, author: str) -> Owned | None:
    """List one account's notices and its latest delivery, in one pass.

    Comments by anyone else are skipped before their body is read. Of this
    account's sticky board only the trailing delivery stamp is read.

    Args:
        api: Client.
        target: Pull request.
        author: Verified REST login whose comments are wanted.

    Returns:
        Notices oldest first and the newest delivered attempt, or None when
        the listing failed.
    """
    found: list[Comment] = []
    delivered: tuple[int, int] | None = None
    base = f"{api.api}/repos/{target.repository}/issues/{target.pr_number}/comments"
    for page in range(1, _MAX_PAGES + 1):
        status, data = api.call("GET", f"{base}?per_page={_PAGE_SIZE}&page={page}")
        if not _ok(status) or not isinstance(data, list):
            return None
        for item in data:
            user = item.get("user") if isinstance(item, dict) else None
            if not isinstance(user, dict) or user.get("login") != author:
                continue
            body = item.get("body")
            comment_id = item.get("id")
            if not isinstance(body, str) or not isinstance(comment_id, int):
                continue
            first = body.split("\n", 1)[0]
            if first == MARKER:
                url = item.get("html_url")
                found.append(
                    Comment(
                        comment_id=comment_id,
                        body=body,
                        url=url if isinstance(url, str) else "",
                    ),
                )
            elif body.startswith(STICKY):
                stamp = delivered_key(body)
                if stamp is not None and (delivered is None or stamp > delivered):
                    delivered = stamp
        if len(data) < _PAGE_SIZE:
            notices = sorted(found, key=lambda comment: comment.comment_id)
            return Owned(notices=notices, delivered=delivered)
    return None


def _guard(api: GitHub, target: Target) -> str | None:
    """Re-verify the target immediately before a write.

    Args:
        api: Client.
        target: Pull request and expected head.

    Returns:
        None when the write may go ahead, else ``superseded`` or
        ``unverified``.
    """
    check = verify_pull(api, target)
    if check.state == "match":
        return None
    return "superseded" if check.state == "moved" else "unverified"


def _delete(api: GitHub, target: Target, comment_id: int) -> str:
    """Delete one comment after re-verifying the target.

    Args:
        api: Client.
        target: Pull request and expected head.
        comment_id: Comment to delete.

    Returns:
        ``deleted``, ``failed``, ``superseded`` or ``unverified``.
    """
    stop = _guard(api, target)
    if stop is not None:
        return stop
    url = f"{api.api}/repos/{target.repository}/issues/comments/{comment_id}"
    status, _ = api.call("DELETE", url)
    if _ok(status):
        return "deleted"
    print(f"::warning::Could not delete notice {comment_id} (HTTP {status}).")
    return "failed"


def _retires(
    notice: Comment,
    current: tuple[int, int] | None,
    keep: int | None,
) -> bool:
    key = notice_key(notice.body)
    if notice.comment_id == keep:
        return False
    if current is None:
        return key is None
    if key is None or key < current:
        return True
    # Same attempt: only duplicates written before the live one.
    return key == current and (keep is None or notice.comment_id < keep)


def retire(
    api: GitHub,
    target: Target,
    notices: list[Comment],
    keep: int | None,
) -> str:
    """Delete the posting account's notices this attempt supersedes.

    A notice goes when its attempt is older or cannot be ordered, or when it
    is this attempt's own notice written before *keep*. A newer attempt's
    notice and a later same-attempt notice always stay. Each deletion is
    preceded by a fresh check of the target.

    Args:
        api: Client.
        target: Pull request and attempt.
        notices: The account's notices.
        keep: This attempt's live notice, which stays.

    Returns:
        ``settled``, ``unsettled``, ``superseded`` or ``unverified``.
    """
    current = attempt_key(target.attempt_id)
    outcome = "settled"
    for notice in notices:
        if not _retires(notice, current, keep):
            continue
        result = _delete(api, target, notice.comment_id)
        if result in {"superseded", "unverified"}:
            return result
        if result == "failed":
            outcome = "unsettled"
    return outcome


def _overtaken(owned: Owned, current: tuple[int, int] | None) -> bool:
    newer_notice = any(is_newer(n.body, current) for n in owned.notices)
    newer_board = (
        current is not None
        and owned.delivered is not None
        and owned.delivered > current
    )
    return newer_notice or newer_board


def _delivered_here(owned: Owned, current: tuple[int, int] | None) -> bool:
    return current is not None and owned.delivered == current


def clear(api: GitHub, target: Target, author: str | None) -> str:
    """Delete this account's notices up to this attempt after delivery.

    A newer attempt's notice always stays.

    Args:
        api: Client.
        target: Pull request and attempt, already verified.
        author: Verified REST login; without one nothing can be cleared.

    Returns:
        ``not-owed``, ``uncleared``, ``superseded`` or ``uncleared`` when the
        head could not be re-verified.
    """
    if not author:
        print("::warning::The posting account could not be verified.")
        return "uncleared"
    owned = list_owned(api, target, author)
    if owned is None:
        return "uncleared"
    outcome = retire(api, target, owned.notices, keep=None)
    return {"settled": "not-owed", "superseded": "superseded"}.get(outcome, "uncleared")


def _post(api: GitHub, target: Target, body: str) -> tuple[str, dict[str, Any]]:
    stop = _guard(api, target)
    if stop is not None:
        return stop, {}
    return _create(api, target, body)


def _create(api: GitHub, target: Target, body: str) -> tuple[str, dict[str, Any]]:
    url = f"{api.api}/repos/{target.repository}/issues/{target.pr_number}/comments"
    status, data = api.call("POST", url, {"body": body})
    created = data.get("id") if isinstance(data, dict) else None
    if not _ok(status) or not isinstance(created, int) or not isinstance(data, dict):
        print(f"::error::GitHub did not accept the notice (HTTP {status}).")
        return "failed", {}
    return "created", data


def _after_create(
    api: GitHub,
    target: Target,
    login: str,
    created: int,
) -> str:
    """Withdraw the new notice if overtaken, else retire what it replaces.

    Args:
        api: Client.
        target: Pull request and attempt.
        login: REST author of the create, verified by the write itself.
        created: The new notice.

    Returns:
        ``posted``, ``superseded``, ``not-owed`` or an unsettled status.
    """
    current = attempt_key(target.attempt_id)
    latest = list_owned(api, target, login)
    if latest is None:
        return "unsettled"
    if _overtaken(latest, current) or _delivered_here(latest, current):
        withdrawn = _delete(api, target, created)
        if withdrawn != "deleted":
            return "unsettled" if withdrawn == "failed" else withdrawn
        if _delivered_here(latest, current):
            return clear(api, target, login)
        return "superseded"
    outcome = retire(api, target, latest.notices, keep=created)
    return {"settled": "posted"}.get(outcome, outcome)


def publish(
    api: GitHub,
    target: Target,
    body: str,
    author: str | None,
    hint: str = "",
) -> tuple[str, str]:
    """Make this attempt's notice the only current one.

    Nothing is posted over a newer attempt's notice or board, and a board
    delivered by this very attempt turns the notice into a cleanup.

    Args:
        api: Client.
        target: Pull request and attempt, already verified.
        body: Rendered notice.
        author: Verified REST login of the token, if known.
        hint: ``notice-author``. Without a verified login it is checked for
            a newer notice or delivery before posting: evidence that stops a
            post, never authority to delete.

    Returns:
        ``comment-status`` and the notice URL.
    """
    current = attempt_key(target.attempt_id)
    opening = prefix(target.attempt_id).splitlines()
    if not author and _LOGIN_RE.fullmatch(hint):
        hinted = list_owned(api, target, hint)
        if hinted is None:
            return "failed", ""
        if _overtaken(hinted, current):
            return "superseded", ""
    if author:
        owned = list_owned(api, target, author)
        if owned is None:
            return "failed", ""
        if _overtaken(owned, current):
            return "superseded", ""
        if _delivered_here(owned, current):
            return clear(api, target, author), ""
        mine = [n for n in owned.notices if n.body.splitlines()[:2] == opening]
        if mine:
            outcome = retire(api, target, owned.notices, keep=mine[-1].comment_id)
            status = {"settled": "reconciled"}.get(outcome, outcome)
            return status, mine[-1].url if status in {"reconciled", "unsettled"} else ""
    created, data = _post(api, target, body)
    if created != "created":
        return created, ""
    user = data.get("user")
    login = user.get("login") if isinstance(user, dict) else None
    link = str(data.get("html_url") or "")
    if not isinstance(login, str) or not login or login != (author or login):
        return "unsettled", link
    outcome = _after_create(api, target, login, int(data["id"]))
    # An unsettled cleanup keeps the live notice's URL: it is the evidence a
    # later finalizer needs to verify the posting account.
    return outcome, link if outcome in {"posted", "unsettled"} else ""


def settle(api: GitHub, target: Target, author: str | None) -> str:
    """Finish the cleanup around this attempt's existing notice.

    A newer attempt's notice or board is recognised first, so a notice that
    a newer attempt already retired is ``superseded``, not unsettled. A
    board this attempt delivered turns the retry into a full clear.

    Args:
        api: Client.
        target: Pull request and attempt, already verified.
        author: Verified REST login of the token.

    Returns:
        ``reconciled``, ``superseded``, ``not-owed`` or an unsettled status.
    """
    if not author:
        return "unsettled"
    owned = list_owned(api, target, author)
    if owned is None:
        return "unsettled"
    current = attempt_key(target.attempt_id)
    if _overtaken(owned, current):
        outcome = retire(api, target, owned.notices, keep=None)
        return "superseded" if outcome in {"settled", "superseded"} else outcome
    if _delivered_here(owned, current):
        # This attempt delivered its board after all: no failure notice of
        # this attempt or an older one may stay beside it.
        return clear(api, target, author)
    opening = prefix(target.attempt_id).splitlines()
    mine = [n for n in owned.notices if n.body.splitlines()[:2] == opening]
    if not mine:
        return "unsettled"
    outcome = retire(api, target, owned.notices, keep=mine[-1].comment_id)
    return {"settled": "reconciled"}.get(outcome, outcome)


def _comment_id(url: str) -> int | None:
    match = re.search(r"#issuecomment-([0-9]{1,20})\Z", url)
    return int(match.group(1)) if match else None


def verified_author(
    api: GitHub,
    target: Target,
    comment_id: int | None,
) -> str | None:
    """Return a login that may authorize deleting notices.

    Args:
        api: Client for the posting token.
        target: Pull request.
        comment_id: A comment this attempt's own steps confirmed writing
            with this token (the result file's, or the ``comment-url``
            output the review job exported).

    Returns:
        The GraphQL viewer, else the author of that confirmed comment, else
        None. A configured ``notice-author`` is never authority on its own.
    """
    viewer = api.viewer()
    if viewer is not None:
        return viewer
    if comment_id is None:
        return None
    url = f"{api.api}/repos/{target.repository}/issues/comments/{comment_id}"
    status, data = api.call("GET", url)
    user = data.get("user") if isinstance(data, dict) else None
    body = data.get("body") if isinstance(data, dict) else None
    login = user.get("login") if isinstance(user, dict) else None
    ours = isinstance(body, str) and body.startswith((MARKER, STICKY))
    if _ok(status) and ours and isinstance(login, str) and _LOGIN_RE.fullmatch(login):
        return login
    return None


def write_outputs(env: Mapping[str, str], values: Mapping[str, str]) -> None:
    """Append single-line step outputs.

    Args:
        env: Step environment.
        values: Output names and values.
    """
    lines = "".join(
        f"{key}={value}\n" for key, value in values.items() if "\n" not in value
    )
    target = env.get("GITHUB_OUTPUT")
    if target:
        with Path(target).open("a", encoding="utf-8") as handle:
            handle.write(lines)
    else:
        sys.stdout.write(lines)


def write_summary(env: Mapping[str, str], rows: Mapping[str, str]) -> None:
    """Append the outcome table to the job summary.

    Args:
        env: Step environment.
        rows: Field names and values (fixed or validated text only).
    """
    table = "\n".join(f"| {key} | {value or '—'} |" for key, value in rows.items())
    text = f"### lintro review\n\n| Field | Value |\n| --- | --- |\n{table}\n"
    target = env.get("GITHUB_STEP_SUMMARY")
    if target:
        with Path(target).open("a", encoding="utf-8") as handle:
            handle.write(text)
    else:
        print(text)


def read_target(env: Mapping[str, str]) -> Target | None:
    """Validate the target inputs and this run's attempt.

    Args:
        env: Step environment.

    Returns:
        The target, or None when any part is missing or foreign.
    """
    repository = env.get("INPUT_REPOSITORY", "").strip()
    number = env.get("INPUT_PR_NUMBER", "").strip()
    head = env.get("INPUT_EXPECTED_HEAD_SHA", "").strip()
    run_id = env.get("GITHUB_RUN_ID", "")
    attempt = env.get("GITHUB_RUN_ATTEMPT", "")
    if not (
        _REPO_RE.fullmatch(repository)
        and _PR_RE.fullmatch(number)
        and _SHA_RE.fullmatch(head)
        and repository.lower() == env.get("GITHUB_REPOSITORY", "").lower()
        and run_id.isdecimal()
        and attempt.isdecimal()
    ):
        return None
    return Target(
        repository=repository,
        pr_number=int(number),
        head_sha=head,
        attempt_id=f"{run_id}:{attempt}",
    )


def run_link(env: Mapping[str, str]) -> str:
    """Return the run URL, from the input or the runner's own variables.

    Args:
        env: Step environment.

    Returns:
        A validated https URL, or an empty string.
    """
    given = env.get("INPUT_RUN_URL", "").strip()
    if not given:
        server = env.get("GITHUB_SERVER_URL", "")
        repository = env.get("GITHUB_REPOSITORY", "")
        given = f"{server}/{repository}/actions/runs/{env.get('GITHUB_RUN_ID', '')}"
    return given if _URL_RE.fullmatch(given) else ""


def _retry(link: str, mode: str = "") -> str:
    log = f"The [run log]({link}) has the details. " if link else ""
    command = REQUEST_COMMANDS.get(mode)
    if command:
        return f"{log}Comment {command} to request it again."
    return f"{log}Push a commit or re-run the job to try again."


#: Detail and guidance per action-owned reason. ``{message}`` is the
#: preflight's fixed text; ``{minutes}`` is the validated deadline.
ACTION_TEXT: Final[dict[str, tuple[str, str]]] = {
    "no_credential": (
        "No provider credential for the review lane was in the job environment.",
        "Set the lane's credential secret for this workflow: {message}",
    ),
    "credential_invalid": (
        "The provider credential for the review lane could not be used.",
        "{message}",
    ),
    "install_failed": (
        "The pinned lintro or agent CLI could not be installed.",
        "{message}",
    ),
    "cli_crashed": (
        "lintro exited without recording an outcome.",
        "",
    ),
    "cli_unavailable": (
        "The installed lintro could not be started.",
        "{message}",
    ),
    "cli_timeout": (
        "The review did not finish within {minutes} minutes and was stopped.",
        "",
    ),
    "cli_cancelled": (
        "The review job was cancelled before the review finished.",
        "",
    ),
    "action_failed": (
        "The review action stopped before the review could start.",
        "",
    ),
}

#: The verdict of a run whose head moved: a newer run owns the notice.
SUPERSEDED: Final[Verdict] = Verdict(
    status="skipped",
    reason="superseded",
    detail="",
    guidance="",
    owed=False,
)


def _action_verdict(state: Mapping[str, Any], reason: str, blocking: bool) -> Verdict:
    detail, guidance = ACTION_TEXT.get(reason, ACTION_TEXT["action_failed"])
    message = str(state.get("message") or "")
    minutes = str(state.get("timeout_minutes") or "")
    return Verdict(
        status="no-review",
        reason=reason,
        detail=detail.format(minutes=minutes),
        guidance=guidance.format(message=message),
        red=blocking or reason in RED_REASONS,
    )


def _refusal_verdict(state: Mapping[str, Any]) -> Verdict:
    reason = str(state.get("reason") or "refused")
    return Verdict(
        status="refused",
        reason=reason,
        detail=f"The review action refused to run ({reason}).",
        guidance=str(state.get("message") or ""),
        owed=bool(state.get("notify")),
        red=True,
    )


def read_result(path: Path, target: Target) -> tuple[dict[str, Any] | None, str]:
    """Load the CLI's result file for this attempt, target and head only.

    Args:
        path: ``result.json``.
        target: Expected pull request, head and attempt.

    Returns:
        The record (None when missing or foreign), and ``ok``, ``moved``
        (it reviewed another head) or ``headless`` (a completed review that
        names no head, which cannot be bound to the target).
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, "ok"
    if (
        not isinstance(data, dict)
        or data.get("schema") != 1
        or data.get("attempt_id") != target.attempt_id
        or str(data.get("repository") or "").lower() != target.repository.lower()
        or data.get("pull_request") != target.pr_number
    ):
        return None, "ok"
    head = data.get("head_sha")
    if head is not None and head != target.head_sha:
        return None, "moved"
    completed = data.get("exit_code") is not None and data.get("status") == "reviewed"
    if head is None and completed:
        return None, "headless"
    return data, "ok"


#: A completed review that cannot be tied to the expected head.
HEADLESS: Final[Verdict] = Verdict(
    status="no-review",
    reason="result_unverified",
    detail="lintro recorded a completed review without naming the reviewed commit.",
    guidance="",
    red=True,
)


def _result_verdict(result: Mapping[str, Any], blocking: bool) -> Verdict:
    status = str(result.get("status") or "")
    reason = str(result.get("reason") or "")
    reason = reason if _CODE_RE.fullmatch(reason) else "unknown"
    if reason == HEAD_MOVED:
        return SUPERSEDED
    code = result.get("exit_code")
    exit_code = str(code) if isinstance(code, int) else ""
    # "disabled" is comment: false: nothing was asked to be delivered.
    settled = result.get("posting") in {"confirmed", "disabled"}
    if status == "reviewed":
        return Verdict(
            status=status,
            reason=reason,
            detail="The review finished, but its results could not be posted"
            " to this pull request.",
            guidance="",
            owed=not settled,
            red=reason in RED_REASONS or (blocking and not settled),
            exit_code=exit_code,
        )
    quiet = (status == "skipped" and reason in QUIET_SKIPS) or (
        status == "no-review" and reason == "no_review_requested"
    )
    return Verdict(
        status=status if status in {"skipped", "no-review"} else "no-review",
        reason=reason,
        detail=f"The review did not complete (`{reason}`).",
        guidance="",
        owed=not quiet and not settled,
        red=not quiet and (blocking or reason in RED_REASONS),
        exit_code=exit_code,
    )


#: A requested review that a head move left undelivered.
OVERTAKEN: Final[Verdict] = Verdict(
    status="no-review",
    reason="request_overtaken",
    detail="",
    guidance="",
    owed=False,
    red=True,
)

#: Supervisor outcomes of a stopped review, and the reason each reports.
STOPPED: Final[dict[str, str]] = {
    "timeout": "cli_timeout",
    "cancelled": "cli_cancelled",
}


def delivered(result: Mapping[str, Any] | None) -> bool:
    """Return whether the attempt's board reached the pull request.

    Args:
        result: The CLI's result file, or None.

    Returns:
        True for a confirmed sticky.
    """
    record = result or {}
    posted = record.get("posting") == "confirmed"
    return posted and record.get("comment_kind") == "sticky"


def _post_dropped(
    env: Mapping[str, str],
    target: Target,
    mode: str,
) -> tuple[str, str]:
    """Say on the pull request that the requested review was not delivered.

    This is the one write made after the head moved: it reports no finding.

    Args:
        env: Step environment.
        target: Pull request and attempt.
        mode: ``full`` or ``paths``.

    Returns:
        ``comment-status`` and URL.
    """
    scope = "full" if mode == "full" else "path"
    log = run_link(env)
    link = f" [Run log]({log})." if log else ""
    body = (
        f"{DROPPED_MARKER}\n<!-- attempt_id: {target.attempt_id} -->\n"
        "## Requested review not delivered\n\n"
        f"> The pull request head moved while the requested {scope} review was"
        " running, so nothing was posted for it.\n\n"
        f"Once the branch is quiet, comment {REQUEST_COMMANDS[mode]} to request it"
        " again."
        f"{link}"
    )
    api = GitHub(env=env, token=env.get("INPUT_POST_TOKEN", ""))
    created, data = _create(api, target, body)
    if created != "created":
        return "failed", ""
    return "posted", str(data.get("html_url") or "")


def _source_verdict(
    state: Mapping[str, Any],
    result: Mapping[str, Any] | None,
    verdict: Verdict,
) -> Verdict:
    """Let the source runtime's wrapper decide the check, as it always has.

    Its exit status already covers lane verdicts, partial and degraded rounds
    and every no-review, but not a failed post: a full or path request with an
    unconfirmed delivery is red, as no other run restores it. A clean exit with
    no result is a request it skipped because the pull request stopped being
    eligible. A deadline or a cancel is red, as a killed job was.

    Args:
        state: Preflight, install and run record.
        result: The CLI's result file for this attempt, or None.
        verdict: The verdict from the records.

    Returns:
        The verdict with the wrapper's colour.
    """
    code = state.get("returncode")
    outcome = state.get("outcome")
    if verdict is SUPERSEDED:
        return verdict
    if outcome in {"timeout", "cancelled"}:
        return replace(verdict, red=True)
    if outcome != "finished":
        return verdict
    if code == 0 and (result is None or result.get("exit_code") is None):
        return replace(SUPERSEDED, reason="not_eligible")
    undelivered = state.get("request") in REQUEST_MODES and verdict.owed
    return replace(verdict, red=code != 0 or undelivered)


def decide(
    state: Mapping[str, Any] | None,
    result: Mapping[str, Any] | None,
    blocking: bool,
) -> Verdict:
    """Turn the step records into one verdict.

    Under ``runtime: source`` the wrapper's exit status then colours the check.

    Args:
        state: Preflight, install and run record, or None.
        result: The CLI's result file for this attempt, or None.
        blocking: Whether an ordinary no-review turns the check red.

    Returns:
        The verdict.
    """
    verdict = _record_verdict(state, result, blocking)
    stopped = STOPPED.get(str((state or {}).get("outcome")))
    # A stopped review stays red, whatever the head did meanwhile.
    if stopped and verdict is SUPERSEDED:
        verdict = _action_verdict(state or {}, stopped, blocking)
    if state is not None and state.get("runtime") == "source":
        return _source_verdict(state, result, verdict)
    return verdict


def _record_verdict(
    state: Mapping[str, Any] | None,
    result: Mapping[str, Any] | None,
    blocking: bool,
) -> Verdict:
    if state is None:
        return _action_verdict({}, "action_failed", blocking)
    outcome = str(state.get("outcome") or "")
    phase = str(state.get("phase") or "")
    if outcome == "superseded":
        return SUPERSEDED
    if outcome == "refused":
        return _refusal_verdict(state)
    if outcome == "no-credential":
        reason = str(state.get("reason") or "no_credential")
        return _action_verdict(state, reason, blocking)
    if outcome == "install-failed" or (outcome == "ok" and phase == "install"):
        return _action_verdict(state, "install_failed", blocking)
    stopped = {**STOPPED, "spawn-failed": "cli_unavailable"}
    finished = result is not None and result.get("exit_code") is not None
    if outcome in stopped and not finished:
        return _action_verdict(state, stopped[outcome], blocking)
    if phase != "run" and not finished:
        return _action_verdict(state, "action_failed", blocking)
    if result is None or result.get("exit_code") is None:
        code = state.get("returncode")
        return replace(
            _action_verdict(state, "cli_crashed", blocking),
            exit_code=str(code) if isinstance(code, int) else "",
        )
    return _result_verdict(result, blocking)


def _load_state(env: Mapping[str, str], directory: Path) -> dict[str, Any] | None:
    try:
        data = json.loads((directory / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    nonce = env.get("PREFLIGHT_NONCE", "")
    if not isinstance(data, dict) or not nonce or data.get("nonce") != nonce:
        return None
    return data


def _write(
    env: Mapping[str, str],
    target: Target,
    verdict: Verdict,
    result: Mapping[str, Any] | None,
    mode: str = "",
) -> tuple[str, str]:
    """Do the one write the verdict calls for, after verifying the target.

    Confirmed delivery is never lost: when the board or skip banner was
    delivered and the target cannot be re-verified, the status is
    ``uncleared``, so the finalizer retries the cleanup and never posts.

    Args:
        env: Step environment.
        target: Pull request and attempt.
        verdict: The attempt's verdict.
        result: The CLI's result file.
        mode: ``full`` or ``paths`` for a requested review, else empty.

    Returns:
        ``comment-status`` and URL.
    """
    record = result or {}
    confirmed = record.get("posting") == "confirmed"
    kind = record.get("comment_kind")
    cli_notice = confirmed and kind == "failure_notice"
    delivered = confirmed and kind == "sticky"
    link = str(record.get("comment_url") or "") if confirmed else ""
    if not (verdict.owed or cli_notice or delivered):
        return "not-owed", link
    api = GitHub(env=env, token=env.get("INPUT_POST_TOKEN", ""))
    check = verify_pull(api, target)
    if check.state == "moved":
        return "superseded", ""
    if check.state != "match":
        print(f"::error::Pull request #{target.pr_number} could not be verified.")
        if delivered:
            return "uncleared", link
        return ("unsettled", link) if cli_notice else ("unverified", "")
    comment_id = record.get("comment_id") if confirmed else None
    author = verified_author(
        api,
        target,
        comment_id if isinstance(comment_id, int) else None,
    )
    if delivered:
        return clear(api, target, author), link
    if cli_notice:
        status = settle(api, target, author)
        return ("cli" if status == "reconciled" else status), link
    retry = _retry(run_link(env), mode)
    guidance = " ".join(part for part in (verdict.guidance, retry) if part)
    body = render(target=target, detail=verdict.detail, guidance=guidance)
    hint = env.get("INPUT_NOTICE_AUTHOR", "").strip()
    return publish(api, target, body, author, hint)


def _report_provenance(
    env: Mapping[str, str],
    state: Mapping[str, Any] | None,
) -> None:
    """Publish what preflight or install recorded, or that lintro never ran."""
    # Imported here, so the finalizer keeps running from this file alone.
    # Appended, so nothing in the action repository can shadow the stdlib.
    sys.path.append(str(Path(__file__).resolve().parents[2]))
    from actions._lib import provenance

    facts = state or {}
    try:
        source = provenance.Source(facts.get("lintro_source"))
    except ValueError:
        source = provenance.Source.SKIPPED
        provenance.summarize(env, source)
    provenance.export(env, source, str(facts.get("lintro_version", "")))


def report(env: Mapping[str, str]) -> int:
    """Settle the notice, set the outputs and return the verdict.

    Args:
        env: Step environment.

    Returns:
        1 when the check must go red, else 0.
    """
    directory = Path(env.get("RUNNER_TEMP") or "/nonexistent") / "lintro-review-action"
    state = _load_state(env, directory)
    _report_provenance(env, state)
    target = read_target(env)
    blocking = env.get("INPUT_BLOCKING", "").strip().lower() == "true"
    comment = env.get("INPUT_COMMENT", "").strip().lower() == "true"
    mode = str((state or {}).get("request") or "")
    head = str((state or {}).get("head_sha") or "")
    if target and mode and _SHA_RE.fullmatch(head):
        # A requested review follows the head; report on the one it reached.
        target = replace(target, head_sha=head)
    result, shape = (
        read_result(directory / "result.json", target) if target else (None, "ok")
    )
    if str((state or {}).get("outcome")) in STOPPED and shape == "moved":
        shape = "ok"
    verdict = {"moved": SUPERSEDED, "headless": HEADLESS}.get(shape) or decide(
        state,
        result,
        blocking,
    )
    may_post = target is not None and (
        bool(state.get("notify")) if state is not None else comment
    )
    if verdict is SUPERSEDED:
        comment_status, url = "superseded", ""
    elif verdict.reason == "not_eligible":
        comment_status, url = "not-owed", ""
    elif not comment:
        comment_status, url = "disabled", ""
    elif target is None or not may_post:
        comment_status, url = "skipped", ""
    else:
        comment_status, url = _write(env, target, verdict, result, mode)
    # Superseded also means a newer attempt's notice won, so ask the head.
    dropped = bool(
        target
        and mode in REQUEST_MODES
        and comment_status == "superseded"
        and not delivered(result)
        and (
            verdict is SUPERSEDED
            or verify_pull(
                GitHub(env=env, token=env.get("INPUT_POST_TOKEN", "")),
                target,
            ).state
            == "moved"
        ),
    )
    if dropped and target:
        verdict = OVERTAKEN if verdict is SUPERSEDED else replace(verdict, red=True)
        # The check is red either way; the comment still needs permission.
        if not comment:
            comment_status, url = "disabled", ""
        elif not may_post:
            comment_status, url = "skipped", ""
        else:
            comment_status, url = _post_dropped(env, target, mode)
    cleanup = bool(state and state.get("cleanup_error"))
    red = verdict.red or comment_status in UNSETTLED or cleanup
    url = url if _URL_RE.fullmatch(url) else ""
    write_outputs(
        env,
        {
            "status": verdict.status,
            "reason": verdict.reason,
            "exit-code": verdict.exit_code,
            "comment-status": comment_status,
            "comment-url": url,
            "result-path": str(directory / "result.json"),
        },
    )
    write_summary(
        env,
        {
            "Status": verdict.status,
            "Reason": verdict.reason,
            "Exit code": verdict.exit_code,
            "Notice": comment_status,
            "Comment": url,
            "Credential home removed": "no" if cleanup else "yes",
            "Check": "red" if red else "green",
        },
    )
    level = "error" if red else "notice"
    # The log keeps the command when GitHub refuses the notice too.
    undelivered = mode in REQUEST_MODES and not delivered(result)
    again = f" {_retry('', mode)}" if red and undelivered else ""
    print(
        f"::{level} title=lintro review::{verdict.status} ({verdict.reason});"
        f" notice {comment_status}.{again}",
    )
    return 1 if red else 0


def _finalize_write(
    api: GitHub,
    env: Mapping[str, str],
    target: Target,
    in_job: str,
) -> tuple[str, str]:
    job_result = env.get("INPUT_JOB_RESULT", "").strip()
    author = verified_author(
        api,
        target,
        _comment_id(env.get("INPUT_COMMENT_URL", "").strip()),
    )
    if in_job == "uncleared":
        # The review was delivered: retry the clear, never post a notice.
        return clear(api, target, author), ""
    if in_job == "unsettled":
        return settle(api, target, author), ""
    detail = (
        f"The review job ended with `{job_result}` before lintro could report"
        " an outcome."
    )
    guidance = (
        "This covers runner loss, a job timeout and failures before the review"
        f" step started. {_retry(run_link(env))}"
    )
    body = render(target=target, detail=detail, guidance=guidance)
    hint = env.get("INPUT_NOTICE_AUTHOR", "").strip()
    return publish(api, target, body, author, hint)


def _finalize_inputs(env: Mapping[str, str]) -> tuple[str, Target | None, str, str]:
    job_result = env.get("INPUT_JOB_RESULT", "").strip()
    comment = env.get("INPUT_COMMENT", "true").strip().lower()
    return job_result, read_target(env), env.get("GITHUB_TOKEN", ""), comment


def finalize(env: Mapping[str, str]) -> int:
    """Report a review job the action could not settle from inside.

    Args:
        env: Step environment.

    Returns:
        0 when nothing is owed or the pull request is settled, 1 when it is
        not, 2 for invalid inputs.
    """
    job_result, target, token, comment = _finalize_inputs(env)
    valid = job_result in JOB_RESULTS and comment in {"true", "false"}
    if not valid or target is None or not token:
        print(
            "::error title=lintro review finalizer::job-result, repository,"
            " pr-number, expected-head-sha, comment and GITHUB_TOKEN are"
            " required, and repository must be this workflow's repository.",
        )
        write_outputs(env, {"comment-status": "invalid", "comment-url": ""})
        return 2
    if comment == "false":
        print("Comments are disabled for this review; the finalizer writes nothing.")
        write_outputs(env, {"comment-status": "disabled", "comment-url": ""})
        return 0
    in_job = env.get("INPUT_COMMENT_STATUS", "").strip()
    retry = in_job in {"uncleared", "unsettled"}
    if in_job in SETTLED or (job_result in {"success", "skipped"} and not retry):
        print(
            f"No notice owed: review job {job_result},"
            f" in-job notice {in_job or 'none'}.",
        )
        write_outputs(env, {"comment-status": "not-owed", "comment-url": ""})
        return 0
    api = GitHub(env=env, token=token)
    check = verify_pull(api, target)
    url = ""
    if check.state == "moved":
        print("The pull request head moved; the newer run owns the notice.")
        status = "superseded"
    elif check.state != "match":
        print(f"::error::Pull request #{target.pr_number} could not be verified.")
        status = in_job if retry else "unverified"
    else:
        status, url = _finalize_write(api, env, target, in_job)
    url = url if _URL_RE.fullmatch(url) else ""
    write_outputs(env, {"comment-status": status, "comment-url": url})
    write_summary(env, {"Review job": job_result, "Notice": status, "Comment": url})
    return 1 if status in UNSETTLED else 0


def main(argv: list[str] | None = None) -> int:
    """Dispatch the report or the finalizer.

    Args:
        argv: Command line, defaulting to ``sys.argv[1:]``.

    Returns:
        Exit status for the step.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("step", choices=("report", "finalize"))
    step = parser.parse_args(argv).step
    env = dict(os.environ)
    try:
        return report(env) if step == "report" else finalize(env)
    except ValueError as error:
        print(f"::error title=lintro review {step}::{error}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
