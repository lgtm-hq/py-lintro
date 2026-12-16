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
  delivered review.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlsplit

if tuple(map(int, platform.python_version_tuple()[:2])) < (3, 10):
    sys.exit("The review action needs Python 3.10 or later at /usr/bin/python3.")

__all__ = ["main"]

MARKER: Final[str] = "<!-- lintro-ai-review-failure-notice -->"
HEADING: Final[str] = "## Latest review attempt did not complete"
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
    },
)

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
_PAGE_SIZE: Final = 100
_MAX_PAGES: Final = 50
_TIMEOUT_SECONDS: Final = 30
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

    def redirect_request(self, *_: Any, **__: Any) -> None:
        """Answer every redirect with "do not follow".

        Returns:
            None, which makes urllib raise the 3xx as an HTTPError.
        """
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
        try:
            # The base URL is https (or loopback http) by _base_url.
            # nosemgrep: dynamic-urllib-use-detected
            with self._opener.open(  # nosec B310 - https or loopback, no redirects
                request,
                timeout=_TIMEOUT_SECONDS,
            ) as reply:
                raw = reply.read()
                status = reply.status
        except urllib.error.HTTPError as error:
            return error.code, None
        except (urllib.error.URLError, OSError):
            return 0, None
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
    return PullCheck(state="match" if sha == target.head_sha else "moved", fork=fork)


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


def list_notices(api: GitHub, target: Target, author: str) -> list[Comment] | None:
    """List one account's anchored notices on the pull request.

    Comments by anyone else are skipped before their body is read.

    Args:
        api: Client.
        target: Pull request.
        author: REST login whose notices are wanted.

    Returns:
        Notices oldest comment first, or None when the listing failed.
    """
    found: list[Comment] = []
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
            if (
                isinstance(body, str)
                and isinstance(comment_id, int)
                and body.split("\n", 1)[0] == MARKER
            ):
                url = item.get("html_url")
                found.append(
                    Comment(
                        comment_id=comment_id,
                        body=body,
                        url=url if isinstance(url, str) else "",
                    ),
                )
        if len(data) < _PAGE_SIZE:
            return sorted(found, key=lambda comment: comment.comment_id)
    return None


def _delete(api: GitHub, target: Target, comment_id: int) -> bool:
    url = f"{api.api}/repos/{target.repository}/issues/comments/{comment_id}"
    status, _ = api.call("DELETE", url)
    if not _ok(status):
        print(f"::warning::Could not delete notice {comment_id} (HTTP {status}).")
    return _ok(status)


def retire(
    api: GitHub,
    target: Target,
    notices: list[Comment],
    keep: int | None,
) -> bool:
    """Delete the posting account's notices this attempt supersedes.

    A notice goes when its attempt is older or cannot be ordered, or when it
    is this attempt's own notice written before *keep*. A newer attempt's
    notice and a later same-attempt notice always stay.

    Args:
        api: Client.
        target: Pull request and attempt.
        notices: The account's notices.
        keep: This attempt's live notice, which stays.

    Returns:
        Whether every deletion succeeded.
    """
    current = attempt_key(target.attempt_id)
    settled = True
    for notice in notices:
        if notice.comment_id == keep or is_newer(notice.body, current):
            continue
        same = current is not None and notice_key(notice.body) == current
        if same and keep is not None and notice.comment_id > keep:
            # A concurrent writer of this attempt; its cleanup retires ours.
            continue
        settled = _delete(api, target, notice.comment_id) and settled
    return settled


def _withdraw_if_overtaken(
    api: GitHub,
    target: Target,
    author: str,
    live: int,
) -> str:
    latest = list_notices(api, target, author)
    if latest is None:
        return "unsettled"
    if any(is_newer(n.body, attempt_key(target.attempt_id)) for n in latest):
        # A newer attempt reported while this one was writing: it wins.
        return "superseded" if _delete(api, target, live) else "unsettled"
    return "settled" if retire(api, target, latest, keep=live) else "unsettled"


def publish(
    api: GitHub,
    target: Target,
    body: str,
    author: str | None,
) -> tuple[str, str]:
    """Make this attempt's notice the only current one.

    Args:
        api: Client.
        target: Pull request and attempt, already verified.
        body: Rendered notice.
        author: Known REST login of the token, if any.

    Returns:
        ``comment-status`` and the notice URL.
    """
    current = attempt_key(target.attempt_id)
    opening = prefix(target.attempt_id).splitlines()
    if author:
        notices = list_notices(api, target, author)
        if notices is None:
            return "failed", ""
        if any(is_newer(n.body, current) for n in notices):
            return "superseded", ""
        mine = [n for n in notices if n.body.splitlines()[:2] == opening]
        if mine:
            settled = retire(api, target, notices, keep=mine[-1].comment_id)
            return ("reconciled" if settled else "unsettled"), mine[-1].url
    url = f"{api.api}/repos/{target.repository}/issues/{target.pr_number}/comments"
    status, data = api.call("POST", url, {"body": body})
    created = data.get("id") if isinstance(data, dict) else None
    if not _ok(status) or not isinstance(created, int):
        print(f"::error::GitHub did not accept the notice (HTTP {status}).")
        return "failed", ""
    user = data.get("user") if isinstance(data, dict) else None
    login = user.get("login") if isinstance(user, dict) else None
    link = str(data.get("html_url") or "")
    if not isinstance(login, str) or login != (author or login):
        return "unsettled", link
    outcome = _withdraw_if_overtaken(api, target, login, created)
    if outcome == "superseded":
        return "superseded", ""
    return ("posted" if outcome == "settled" else "unsettled"), link


def settle(api: GitHub, target: Target, author: str | None) -> str:
    """Finish the cleanup around this attempt's existing notice.

    Args:
        api: Client.
        target: Pull request and attempt, already verified.
        author: Known REST login of the token.

    Returns:
        ``reconciled``, ``superseded`` or ``unsettled``.
    """
    if not author:
        return "unsettled"
    notices = list_notices(api, target, author)
    if notices is None:
        return "unsettled"
    opening = prefix(target.attempt_id).splitlines()
    mine = [n for n in notices if n.body.splitlines()[:2] == opening]
    if not mine:
        return "unsettled"
    outcome = _withdraw_if_overtaken(api, target, author, mine[-1].comment_id)
    return {"settled": "reconciled"}.get(outcome, outcome)


def clear(api: GitHub, target: Target, author: str | None) -> bool:
    """Delete this account's notices up to this attempt after delivery.

    A newer attempt's notice always stays.

    Args:
        api: Client.
        target: Pull request and attempt, already verified.
        author: Known REST login; without one nothing can be cleared.

    Returns:
        Whether nothing this attempt owns is left.
    """
    if not author:
        print("::warning::The posting account is unknown; set notice-author.")
        return False
    notices = list_notices(api, target, author)
    if notices is None:
        return False
    return retire(api, target, notices, keep=None)


def resolve_author(
    api: GitHub,
    hint: str,
    result: Mapping[str, Any] | None = None,
) -> str | None:
    """Resolve the posting account as ``lintro review`` does.

    Args:
        api: Client.
        hint: ``notice-author`` input, the fallback for installation tokens.
        result: The CLI's result file, which names the login it learned.

    Returns:
        The login, or None to create first and learn it from the reply.
    """
    for candidate in (api.viewer(), hint, (result or {}).get("notice_author")):
        if isinstance(candidate, str) and _LOGIN_RE.fullmatch(candidate):
            return candidate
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


def _retry(link: str) -> str:
    log = f"The [run log]({link}) has the details. " if link else ""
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


def read_result(path: Path, target: Target) -> tuple[dict[str, Any] | None, bool]:
    """Load the CLI's result file for this attempt, target and head only.

    Args:
        path: ``result.json``.
        target: Expected pull request, head and attempt.

    Returns:
        The record (None when missing or foreign), and whether it was
        rejected for reviewing another head.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, False
    if (
        not isinstance(data, dict)
        or data.get("schema") != 1
        or data.get("attempt_id") != target.attempt_id
        or str(data.get("repository") or "").lower() != target.repository.lower()
        or data.get("pull_request") != target.pr_number
    ):
        return None, False
    head = data.get("head_sha")
    if head is not None and head != target.head_sha:
        return None, True
    return data, False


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


def decide(
    state: Mapping[str, Any] | None,
    result: Mapping[str, Any] | None,
    blocking: bool,
) -> Verdict:
    """Turn the step records into one verdict.

    Args:
        state: Preflight, install and run record, or None.
        result: The CLI's result file for this attempt, or None.
        blocking: Whether an ordinary no-review turns the check red.

    Returns:
        The verdict.
    """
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
    stopped = {
        "timeout": "cli_timeout",
        "cancelled": "cli_cancelled",
        "spawn-failed": "cli_unavailable",
    }
    if outcome in stopped:
        return _action_verdict(state, stopped[outcome], blocking)
    if phase != "run":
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
) -> tuple[str, str]:
    """Do the one write the verdict calls for, after verifying the target.

    Args:
        env: Step environment.
        target: Pull request and attempt.
        verdict: The attempt's verdict.
        result: The CLI's result file.

    Returns:
        ``comment-status`` and URL.
    """
    record = result or {}
    confirmed = record.get("posting") == "confirmed"
    cli_notice = confirmed and record.get("comment_kind") == "failure_notice"
    delivered = confirmed and verdict.status == "reviewed"
    link = str(record.get("comment_url") or "") if confirmed else ""
    if not (verdict.owed or cli_notice or delivered):
        return "not-owed", link
    api = GitHub(env=env, token=env.get("INPUT_POST_TOKEN", ""))
    check = verify_pull(api, target)
    if check.state == "moved":
        return "superseded", ""
    if check.state != "match":
        print(f"::error::Pull request #{target.pr_number} could not be verified.")
        return "unverified", ""
    author = resolve_author(api, env.get("INPUT_NOTICE_AUTHOR", "").strip(), result)
    if verdict.owed:
        guidance = " ".join(
            part for part in (verdict.guidance, _retry(run_link(env))) if part
        )
        body = render(target=target, detail=verdict.detail, guidance=guidance)
        return publish(api, target, body, author)
    if cli_notice:
        status = settle(api, target, author)
        return ("cli" if status == "reconciled" else status), link
    return ("not-owed" if clear(api, target, author) else "uncleared"), link


def report(env: Mapping[str, str]) -> int:
    """Settle the notice, set the outputs and return the verdict.

    Args:
        env: Step environment.

    Returns:
        1 when the check must go red, else 0.
    """
    directory = Path(env.get("RUNNER_TEMP") or "/nonexistent") / "lintro-review-action"
    state = _load_state(env, directory)
    target = read_target(env)
    blocking = env.get("INPUT_BLOCKING", "").strip().lower() == "true"
    comment = env.get("INPUT_COMMENT", "").strip().lower() == "true"
    result, moved = (
        read_result(directory / "result.json", target) if target else (None, False)
    )
    verdict = SUPERSEDED if moved else decide(state, result, blocking)
    may_post = target is not None and (
        bool(state.get("notify")) if state is not None else comment
    )
    if verdict is SUPERSEDED:
        comment_status, url = "superseded", ""
    elif not comment:
        comment_status, url = "disabled", ""
    elif target is None or not may_post:
        comment_status, url = "skipped", ""
    else:
        comment_status, url = _write(env, target, verdict, result)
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
    print(
        f"::{level} title=lintro review::{verdict.status} ({verdict.reason});"
        f" notice {comment_status}.",
    )
    return 1 if red else 0


def _finalize_write(
    api: GitHub,
    env: Mapping[str, str],
    target: Target,
    in_job: str,
) -> str:
    job_result = env.get("INPUT_JOB_RESULT", "").strip()
    author = resolve_author(api, env.get("INPUT_NOTICE_AUTHOR", "").strip())
    if in_job == "uncleared":
        # The review was delivered: retry the clear, never post a notice.
        return "not-owed" if clear(api, target, author) else "uncleared"
    if in_job == "unsettled":
        return settle(api, target, author)
    detail = (
        f"The review job ended with `{job_result}` before lintro could report"
        " an outcome."
    )
    guidance = (
        "This covers runner loss, a job timeout and failures before the review"
        f" step started. {_retry(run_link(env))}"
    )
    body = render(target=target, detail=detail, guidance=guidance)
    return publish(api, target, body, author)[0]


def finalize(env: Mapping[str, str]) -> int:
    """Report a review job the action could not settle from inside.

    Args:
        env: Step environment.

    Returns:
        0 when nothing is owed or the pull request is settled, 1 when it is
        not, 2 for invalid inputs.
    """
    job_result = env.get("INPUT_JOB_RESULT", "").strip()
    target = read_target(env)
    token = env.get("GITHUB_TOKEN", "")
    if job_result not in JOB_RESULTS or target is None or not token:
        print(
            "::error title=lintro review finalizer::job-result, repository,"
            " pr-number, expected-head-sha and GITHUB_TOKEN are required, and"
            " repository must be this workflow's repository.",
        )
        write_outputs(env, {"comment-status": "invalid", "comment-url": ""})
        return 2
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
    if check.state == "moved":
        print("The pull request head moved; the newer run owns the notice.")
        status = "superseded"
    elif check.state != "match":
        print(f"::error::Pull request #{target.pr_number} could not be verified.")
        status = "unverified"
    else:
        status = _finalize_write(api, env, target, in_job)
    write_outputs(env, {"comment-status": status, "comment-url": ""})
    write_summary(env, {"Review job": job_result, "Notice": status})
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
