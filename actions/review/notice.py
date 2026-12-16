"""Own the "review did not run" notice for the public review action (#3663).

Run with ``python3 -I``. Standard library only, and nothing here imports
lintro: the caller's finalizer job runs this file with no checkout of its
repository and no working lintro install.

``report``
    The review action's last step (``if: always()``). It reads the
    preflight state and the CLI's result file, posts or reconciles the
    failure notice when the CLI could not, clears stale notices after a
    successful review, sets the action's outputs, writes the job summary and
    returns the verdict.
``finalize``
    The caller's finalizer job, for what no in-job step can see: a failure
    before the action started, runner loss and a job timeout. Inputs are the
    review job's result, the repository, the pull request number, the
    expected head SHA and the run URL; the posting token comes from
    ``GITHUB_TOKEN``. It reads the pull request's head SHA and this
    account's own notices, never pull request content.

Both use one renderer and one reconciliation, the same as ``lintro review``
(``lintro/ai/review/github_status.py``): the notice opens with the marker and
the attempt ID, only this account's notices are edited or deleted, an
existing notice for the current attempt is kept, and after a confirmed write
every older notice by the same account is deleted. A pull request therefore
never carries two current notices.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlsplit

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

#: ``comment-status`` values meaning the in-job layer settled the notice.
SETTLED: Final[frozenset[str]] = frozenset(
    {"posted", "reconciled", "cli", "not-owed", "disabled", "skipped"},
)

JOB_RESULTS: Final[frozenset[str]] = frozenset(
    {"success", "failure", "cancelled", "skipped"},
)

_REPO_RE: Final = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
_PR_RE: Final = re.compile(r"[1-9][0-9]{0,9}")
_SHA_RE: Final = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_CODE_RE: Final = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_LOGIN_RE: Final = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:\[bot\])?")
_URL_RE: Final = re.compile(r"https://[A-Za-z0-9._~:/?#@!$&'*+,;=%-]{1,500}")
_PAGE_SIZE: Final = 100
_MAX_PAGES: Final = 50
_TIMEOUT_SECONDS: Final = 30
_HTTP_ERROR: Final = 400


@dataclass(frozen=True, slots=True, kw_only=True)
class Target:
    """The pull request a notice belongs to."""

    repository: str
    pr_number: int
    head_sha: str
    attempt_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Comment:
    """One issue comment written by the posting account."""

    comment_id: int
    body: str
    url: str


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


class GitHub:
    """Minimal REST and GraphQL client for one token."""

    def __init__(self, *, env: Mapping[str, str], token: str) -> None:
        """Bind the API base URLs and the token.

        Args:
            env: Step environment (``GITHUB_API_URL``, ``GITHUB_GRAPHQL_URL``).
            token: Posting token.
        """
        self.api = _base_url(env.get("GITHUB_API_URL") or "https://api.github.com")
        self.graphql = _base_url(
            env.get("GITHUB_GRAPHQL_URL") or f"{self.api}/graphql",
        )
        self.token = token

    def call(
        self,
        method: str,
        url: str,
        payload: Mapping[str, Any] | None = None,
    ) -> tuple[int, Any]:
        """Send one request.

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
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "lintro-review-action",
            },
        )
        try:
            # nosemgrep: dynamic-urllib-use-detected
            with urllib.request.urlopen(  # nosec B310 - https or loopback only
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
        if status >= _HTTP_ERROR or not isinstance(viewer, dict):
            return None
        login = viewer.get("login")
        if not isinstance(login, str) or not _LOGIN_RE.fullmatch(login):
            return None
        if viewer.get("__typename") == "Bot" and not login.endswith("[bot]"):
            login += "[bot]"
        return login


def _base_url(value: str) -> str:
    parts = urlsplit(value)
    loopback = parts.hostname in {"127.0.0.1", "localhost"}
    if parts.scheme != "https" and not (parts.scheme == "http" and loopback):
        msg = f"refusing a non-https GitHub API URL: {value}"
        raise ValueError(msg)
    return value.rstrip("/")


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
        Notices oldest first, or None when the listing failed.
    """
    found: list[Comment] = []
    base = f"{api.api}/repos/{target.repository}/issues/{target.pr_number}/comments"
    for page in range(1, _MAX_PAGES + 1):
        status, data = api.call("GET", f"{base}?per_page={_PAGE_SIZE}&page={page}")
        if status >= _HTTP_ERROR or status == 0 or not isinstance(data, list):
            return None
        for item in data:
            if not isinstance(item, dict):
                continue
            user = item.get("user")
            if not isinstance(user, dict) or user.get("login") != author:
                continue
            body = item.get("body")
            if isinstance(body, str) and body.split("\n", 1)[0] == MARKER:
                found.append(
                    Comment(
                        comment_id=int(item["id"]),
                        body=body,
                        url=str(item.get("html_url") or ""),
                    ),
                )
        if len(data) < _PAGE_SIZE:
            break
    return sorted(found, key=lambda comment: comment.comment_id)


def delete_older(
    api: GitHub,
    target: Target,
    notices: list[Comment],
    live: int,
) -> None:
    """Delete this account's notices older than the live one.

    Args:
        api: Client.
        target: Pull request.
        notices: Notices by the same account.
        live: Comment ID that stays.
    """
    for notice in notices:
        if notice.comment_id < live:
            comments = f"{api.api}/repos/{target.repository}/issues/comments"
            url = f"{comments}/{notice.comment_id}"
            status, _ = api.call("DELETE", url)
            if status >= _HTTP_ERROR or status == 0:
                print(f"::warning::Could not delete old notice {notice.comment_id}.")


def reconcile(
    api: GitHub,
    target: Target,
    body: str,
    author: str | None,
) -> tuple[str, str]:
    """Make this attempt's notice the only current one.

    Args:
        api: Client.
        target: Pull request and attempt.
        body: Rendered notice.
        author: Known REST login of the token, if any.

    Returns:
        ``comment-status`` (``posted``, ``reconciled`` or ``failed``) and URL.
    """
    opening = prefix(target.attempt_id).splitlines()
    if author:
        notices = list_notices(api, target, author)
        if notices is None:
            return "failed", ""
        current = [n for n in notices if n.body.splitlines()[:2] == opening]
        if current:
            live = current[-1]
            delete_older(api, target, notices, live.comment_id)
            return "reconciled", live.url
    url = f"{api.api}/repos/{target.repository}/issues/{target.pr_number}/comments"
    status, data = api.call("POST", url, {"body": body})
    if status >= _HTTP_ERROR or status == 0 or not isinstance(data, dict):
        print(f"::error::GitHub did not accept the notice (HTTP {status}).")
        return "failed", ""
    created = int(data.get("id") or 0)
    user = data.get("user")
    login = user.get("login") if isinstance(user, dict) else None
    if created and isinstance(login, str) and login == (author or login):
        delete_older(api, target, list_notices(api, target, login) or [], created)
    return "posted", str(data.get("html_url") or "")


def clear(api: GitHub, target: Target, author: str | None) -> None:
    """Delete every notice this account left, after a delivered review.

    Args:
        api: Client.
        target: Pull request.
        author: Known REST login; without one nothing is deleted.
    """
    if not author:
        return
    notices = list_notices(api, target, author) or []
    delete_older(api, target, notices, live=sys.maxsize)


def resolve_author(api: GitHub, hint: str) -> str | None:
    """Resolve the posting account as ``lintro review`` does.

    Args:
        api: Client.
        hint: ``notice-author`` input, the fallback for installation tokens.

    Returns:
        The login, or None to create first and learn it from the reply.
    """
    return api.viewer() or (hint if _LOGIN_RE.fullmatch(hint) else None)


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


def _target(env: Mapping[str, str]) -> Target | None:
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
    "cli_timeout": (
        "The review did not finish within {minutes} minutes and was stopped.",
        "",
    ),
    "action_failed": (
        "The review action stopped before the review could start.",
        "",
    ),
}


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


def read_result(path: Path, target: Target) -> dict[str, Any] | None:
    """Load the CLI's result file for this attempt and target only.

    Args:
        path: ``result.json``.
        target: Expected pull request and attempt.

    Returns:
        The record, or None when it is missing or belongs elsewhere.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        not isinstance(data, dict)
        or data.get("schema") != 1
        or data.get("attempt_id") != target.attempt_id
        or str(data.get("repository") or "").lower() != target.repository.lower()
        or data.get("pull_request") != target.pr_number
    ):
        return None
    return data


def _result_verdict(result: Mapping[str, Any], blocking: bool) -> Verdict:
    status = str(result.get("status") or "")
    reason = str(result.get("reason") or "")
    reason = reason if _CODE_RE.fullmatch(reason) else "unknown"
    code = result.get("exit_code")
    exit_code = str(code) if isinstance(code, int) else ""
    confirmed = result.get("posting") == "confirmed"
    if status == "reviewed":
        return Verdict(
            status=status,
            reason=reason,
            detail="The review finished, but its results could not be posted"
            " to this pull request.",
            guidance="",
            owed=not confirmed,
            red=reason in RED_REASONS or (blocking and not confirmed),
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
        owed=not quiet and not confirmed,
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
    if outcome == "refused":
        return _refusal_verdict(state)
    if outcome == "no-credential":
        reason = str(state.get("reason") or "no_credential")
        return _action_verdict(state, reason, blocking)
    if outcome == "install-failed" or (outcome == "ok" and phase == "install"):
        return _action_verdict(state, "install_failed", blocking)
    if outcome == "timeout":
        return _action_verdict(state, "cli_timeout", blocking)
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


def _publish(
    env: Mapping[str, str],
    target: Target,
    verdict: Verdict,
    result: Mapping[str, Any] | None,
) -> tuple[str, str]:
    api = GitHub(env=env, token=env.get("INPUT_POST_TOKEN", ""))
    author = resolve_author(api, env.get("INPUT_NOTICE_AUTHOR", "").strip())
    confirmed = bool(result) and (result or {}).get("posting") == "confirmed"
    if verdict.owed:
        guidance = " ".join(
            part for part in (verdict.guidance, _retry(run_link(env))) if part
        )
        body = render(target=target, detail=verdict.detail, guidance=guidance)
        return reconcile(api, target, body, author)
    if confirmed and (result or {}).get("comment_kind") == "failure_notice":
        return "cli", str((result or {}).get("comment_url") or "")
    if confirmed and verdict.status == "reviewed":
        clear(api, target, author)
    return "not-owed", str((result or {}).get("comment_url") or "") if confirmed else ""


def report(env: Mapping[str, str]) -> int:
    """Settle the notice, set the outputs and return the verdict.

    Args:
        env: Step environment.

    Returns:
        1 when the check must go red, else 0.
    """
    directory = Path(env.get("RUNNER_TEMP") or "/nonexistent") / "lintro-review-action"
    state = _load_state(env, directory)
    target = _target(env)
    blocking = env.get("INPUT_BLOCKING", "").strip().lower() == "true"
    comment = env.get("INPUT_COMMENT", "").strip().lower() == "true"
    result = read_result(directory / "result.json", target) if target else None
    verdict = decide(state, result, blocking)
    may_post = target is not None and (
        bool(state.get("notify")) if state is not None else comment
    )
    if not comment:
        comment_status, url = "disabled", ""
    elif target is None or not may_post:
        comment_status, url = "skipped", ""
    else:
        comment_status, url = _publish(env, target, verdict, result)
    red = verdict.red or (verdict.owed and comment_status == "failed")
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
            "Check": "red" if red else "green",
        },
    )
    level = "error" if red else "notice"
    print(
        f"::{level} title=lintro review::{verdict.status} ({verdict.reason});"
        f" notice {comment_status}.",
    )
    return 1 if red else 0


def _head_moved(api: GitHub, target: Target) -> bool:
    url = f"{api.api}/repos/{target.repository}/pulls/{target.pr_number}"
    status, data = api.call("GET", url)
    if status >= _HTTP_ERROR or status == 0 or not isinstance(data, dict):
        return False
    head = data.get("head")
    sha = head.get("sha") if isinstance(head, dict) else None
    return isinstance(sha, str) and sha != target.head_sha


def finalize(env: Mapping[str, str]) -> int:
    """Report a review job that ended without the action's own notice.

    Args:
        env: Step environment.

    Returns:
        0 when nothing is owed or the notice is in place, 1 when it is not,
        2 for invalid inputs.
    """
    job_result = env.get("INPUT_JOB_RESULT", "").strip()
    target = _target(env)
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
    api = GitHub(env=env, token=token)
    if job_result in {"success", "skipped"} or in_job in SETTLED:
        print(
            f"No notice owed: review job {job_result},"
            f" in-job notice {in_job or 'none'}.",
        )
        write_outputs(env, {"comment-status": "not-owed", "comment-url": ""})
        return 0
    if _head_moved(api, target):
        print("The pull request head moved; the newer run owns the notice.")
        write_outputs(env, {"comment-status": "superseded", "comment-url": ""})
        return 0
    detail = (
        f"The review job ended with `{job_result}` before lintro could report"
        " an outcome."
    )
    guidance = (
        "This covers runner loss, a job timeout and failures before the review"
        f" step started. {_retry(run_link(env))}"
    )
    body = render(target=target, detail=detail, guidance=guidance)
    author = resolve_author(api, env.get("INPUT_NOTICE_AUTHOR", "").strip())
    status, url = reconcile(api, target, body, author)
    url = url if _URL_RE.fullmatch(url) else ""
    write_outputs(env, {"comment-status": status, "comment-url": url})
    write_summary(env, {"Review job": job_result, "Notice": status, "Comment": url})
    return 1 if status == "failed" else 0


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
