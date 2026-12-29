#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
"""Require green main CI for the tagged commit before a publication (#3907).

Resolves ``RELEASE_TAG`` to its commit and reads the newest attempt of
``CI - Tests`` and ``CI - Docker`` for that exact commit. Only a run of the
named workflow *file*, started by a push to ``main`` of this repository,
counts: a pull request run, a fork, another commit or another workflow with
the same display name cannot satisfy the gate.

A run that has not finished is polled until ``--wait-minutes`` is used up. A
finished run that is not ``success`` blocks at once. A missing run, incomplete listing
or API failure is retried for at most ``UNKNOWN_GRACE_SECONDS`` (or the wait, if
shorter) and then blocks: the gate never passes on evidence it could not read.

Every caller reads the API again, so an earlier pass is never reused. Only the
two workflows above are consulted; neither waits on the tag pipeline, so the
gate cannot deadlock the way an aggregate check would.

Usage:
    RELEASE_TAG=<tag> GH_TOKEN=<token with actions: read> \
        python3 scripts/ci/release-gate/require_ci_green.py [--wait-minutes N]

Environment:
    RELEASE_TAG: Tag being published.
    GITHUB_REPOSITORY: ``owner/name`` of the repository.
    GITHUB_REF / GITHUB_SHA: the run must be on ``RELEASE_TAG`` and the
        tag must still point at the commit the run built.
    GITHUB_STEP_SUMMARY: when set, receives the verdict.

Exit codes:
    0 — Both workflows succeeded or the verified release is already on PyPI.
    1 — Publication is blocked; the reason names workflow, attempt and link.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

sys.path.insert(0, str(Path(__file__).resolve().parent))

from github_api import complete_history, gh_json
from preflight_pypi_upload import already_published

REQUIRED_WORKFLOWS = {
    "CI - Tests": ".github/workflows/test-ci.yml",
    "CI - Docker": ".github/workflows/docker-ci.yml",
}
TRUSTED_BRANCH = "main"
UNFINISHED = frozenset({"queued", "in_progress", "waiting", "requested", "pending"})

#: Enough for a recheck to ride out a short API failure.
DEFAULT_WAIT_MINUTES = 2
POLL_SECONDS = 60
UNKNOWN_GRACE_SECONDS = 300
API_TIMEOUT_SECONDS = 30
MAX_TAG_DEPTH = 5

_COMMIT_SHA = re.compile(r"^[0-9a-f]{40}$")

Fetch = Callable[[str], Any]


class State(StrEnum):
    """What one workflow's evidence says about the tagged commit."""

    GREEN = "green"
    PENDING = "pending"
    FAILED = "failed"
    UNKNOWN = "unknown"


class GateBlockedError(Exception):
    """Publication must not proceed."""


class TagChangedError(GateBlockedError):
    """The tag no longer identifies this build, even if PyPI is complete."""


@dataclass(frozen=True)
class Evidence:
    """The newest attempt found for one required workflow.

    Attributes:
        workflow: Display name used in reports.
        state: Verdict for this workflow.
        detail: Human-readable reason, with attempt and link when known.
    """

    workflow: str
    state: State
    detail: str


@dataclass(frozen=True)
class ObservedRun:
    """Newest trusted run seen, even when a later API read fails."""

    number: int
    identity: int
    attempt: int
    url: str

    @property
    def location(self) -> str:
        """Identify the attempt in a release verdict."""
        return f"attempt {self.attempt}, {self.url}"


Latest = dict[str, ObservedRun]


def observe(run: Mapping[str, Any], latest: Latest) -> None:
    """Remember even a listing whose follow-up request fails.

    Args:
        run: Trusted workflow listing or detail.
        latest: Newest run number, ID and attempt observed for each file.

    Raises:
        ValueError: If a snapshot is invalid or older than a previous read.
    """
    number, identity, attempt = run["run_number"], run["id"], run["run_attempt"]
    if any(type(n) is not int or n < 1 for n in (number, identity, attempt)):
        raise ValueError(f"run {identity} has invalid number, ID or attempt {attempt}")
    previous = latest.get(run["path"])
    if previous and (
        number < previous.number
        or (
            number == previous.number
            and (identity != previous.identity or attempt < previous.attempt)
        )
    ):
        raise ValueError(
            f"run {identity} attempt {attempt} conflicts with the last observation",
        )
    # Missing diagnostics must not erase a newer attempt from the next poll.
    url = run.get("html_url")
    if not url and previous and previous.identity == identity:
        url = previous.url
    latest[run["path"]] = ObservedRun(
        number,
        identity,
        attempt,
        url or f"run {identity}",
    )


def api_reader(*, deadline: float | None) -> Fetch:
    """Bound each API request by the remaining time.

    Args:
        deadline: Monotonic deadline or None for a single probe.

    Returns:
        Reader for one endpoint at a time.
    """

    def request(endpoint: str) -> Any:
        """Read an endpoint while the gate is still open."""
        remaining = (
            deadline - time.monotonic() if deadline is not None else API_TIMEOUT_SECONDS
        )
        if remaining <= 0:
            raise RuntimeError("no time left to read CI")
        return gh_json(endpoint, timeout=min(API_TIMEOUT_SECONDS, remaining))

    return request


def resolve_tag(*, repo: str, tag: str, fetch: Fetch, expected: str | None) -> str:
    """Resolve a tag to its commit, following annotated tag objects.

    Args:
        repo: Repository in ``owner/name`` form.
        tag: Tag name without ``refs/tags/``.
        fetch: GitHub API reader.
        expected: Original commit when already known.

    Returns:
        The full commit SHA.

    Raises:
        ValueError: If the tag does not lead to a commit.
        TagChangedError: If the tag moved.
    """
    target = fetch(f"repos/{repo}/git/ref/tags/{quote(tag, safe='')}")["object"]
    for _ in range(MAX_TAG_DEPTH):
        if target["type"] != "tag":
            break
        target = fetch(f"repos/{repo}/git/tags/{target['sha']}")["object"]
    if target["type"] != "commit" or not _COMMIT_SHA.fullmatch(target["sha"]):
        raise ValueError(f"tag {tag} does not resolve to a commit")
    if expected and target["sha"] != expected:
        raise TagChangedError(
            f"tag {tag} points at {target['sha']}, but this run built {expected}",
        )
    return str(target["sha"])


def is_trusted_run(run: Mapping[str, Any], *, repo: str, sha: str, path: str) -> bool:
    """Return whether a run is main push CI for exactly this commit.

    Args:
        run: Workflow run object from the API.
        repo: Repository in ``owner/name`` form.
        sha: Commit the tag resolves to.
        path: Workflow file the run must come from.

    Returns:
        ``True`` only when every identity field matches.
    """
    return bool(
        run["path"] == path
        and run["event"] == "push"
        and run["head_branch"] == TRUSTED_BRANCH
        and run["head_sha"] == sha
        and run["repository"]["full_name"] == repo
        and run["head_repository"]["full_name"] == repo,
    )


def read_evidence(
    *,
    workflow: str,
    path: str,
    repo: str,
    sha: str,
    fetch: Fetch,
    latest: Latest,
) -> Evidence:
    """Judge the newest attempt of one required workflow.

    Verify the run detail against the listing. The API can return an older
    snapshot on either endpoint while an attempt is changing.

    Args:
        workflow: Display name used in reports.
        path: Workflow file path.
        repo: Repository in ``owner/name`` form.
        sha: Commit the tag resolves to.
        fetch: GitHub API reader.
        latest: Newest known attempts across polls.

    Returns:
        The evidence for this workflow.

    Raises:
        ValueError: If the run read back is not the run that was listed.
    """
    listing = fetch(
        f"repos/{repo}/actions/workflows/{Path(path).name}/runs"
        f"?event=push&branch={TRUSTED_BRANCH}&head_sha={sha}&per_page=100",
    )
    trusted = [
        run
        for run in listing["workflow_runs"]
        if is_trusted_run(run, repo=repo, sha=sha, path=path)
    ]
    if not trusted:
        detail = f"no push run on {TRUSTED_BRANCH} found for {sha}"
        if known := latest.get(path):
            detail += f" (last seen {known.location})"
        return Evidence(workflow, State.UNKNOWN, detail)
    # Run numbers follow push order. Re-running an older push changes
    # run_started_at without making it the latest push.
    newest = max(
        trusted,
        key=lambda run: (run["run_number"], run["run_attempt"]),
    )
    observe(newest, latest)
    # Even a partial listing can reveal a later attempt. Remember it before
    # rejecting the snapshot so a stale poll cannot authorize publication.
    numbers = {run["run_number"] for run in trusted}
    if len(numbers) != len(trusted) or not complete_history(
        [listing],
        field="workflow_runs",
    ):
        raise ValueError("incomplete or inconsistent CI run history")
    run = fetch(f"repos/{repo}/actions/runs/{newest['id']}")
    if (
        not is_trusted_run(run, repo=repo, sha=sha, path=path)
        or run["id"] != newest["id"]
        or run["run_number"] != newest["run_number"]
    ):
        raise ValueError(f"run {newest['id']} does not match its listing")

    observe(run, latest)
    if not run.get("html_url"):
        raise ValueError(f"run {run['id']} detail lacks a link")
    if (
        run["run_attempt"] == newest["run_attempt"]
        and run["conclusion"] == "success"
        and (newest["status"] != "completed" or newest["conclusion"] != "success")
    ):
        raise ValueError(f"run {run['id']} has inconsistent results")
    status, conclusion = run["status"], run["conclusion"]
    where = latest[path].location
    if status == "completed":
        state = State.GREEN if conclusion == "success" else State.FAILED
        return Evidence(workflow, state, f"{conclusion or 'no conclusion'} ({where})")
    state = State.PENDING if status in UNFINISHED else State.UNKNOWN
    return Evidence(workflow, state, f"{status} ({where})")


def collect(*, repo: str, sha: str, fetch: Fetch, latest: Latest) -> list[Evidence]:
    """Read every required workflow once; an unreadable one is unknown.

    Args:
        repo: Repository in ``owner/name`` form.
        sha: Commit the tag resolves to.
        fetch: GitHub API reader.
        latest: Newest known attempts across polls.

    Returns:
        One entry per required workflow.
    """
    evidence = []
    for workflow, path in REQUIRED_WORKFLOWS.items():
        try:
            entry = read_evidence(
                workflow=workflow,
                path=path,
                repo=repo,
                sha=sha,
                fetch=fetch,
                latest=latest,
            )
        except (RuntimeError, ValueError, TypeError, LookupError) as exc:
            detail = f"unreadable: {exc!r}"
            if known := latest.get(path):
                detail += f" ({known.location})"
            entry = Evidence(workflow, State.UNKNOWN, detail)
        evidence.append(entry)
    return evidence


def require_green(
    *,
    repo: str,
    tag: str,
    built_sha: str | None,
    wait_seconds: float,
    fetch: Fetch | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> list[Evidence]:
    """Wait, within a bound, until every required workflow is green.

    Args:
        repo: Repository in ``owner/name`` form.
        tag: Tag being published.
        built_sha: Commit this run built, when it runs on the tag itself.
        wait_seconds: Longest time to wait for a verdict.
        fetch: GitHub API reader.
        clock: Monotonic clock.
        sleep: Sleep function.

    Returns:
        The green evidence.

    Raises:
        GateBlockedError: If CI failed, or no verdict was reached in time.
    """
    start = last_known = clock()
    deadline = start + wait_seconds

    latest: Latest = {}
    while True:
        limit = min(deadline, last_known + UNKNOWN_GRACE_SECONDS)
        request = fetch or api_reader(deadline=limit if wait_seconds else None)
        try:
            built_sha = resolve_tag(
                repo=repo,
                tag=tag,
                fetch=request,
                expected=built_sha,
            )
            evidence = collect(repo=repo, sha=built_sha, fetch=request, latest=latest)
            if all(entry.state is State.GREEN for entry in evidence):
                resolve_tag(repo=repo, tag=tag, fetch=request, expected=built_sha)
                if wait_seconds and clock() >= limit:
                    raise GateBlockedError(f"no verdict after {clock() - start:.0f}s")
                return evidence
        except (RuntimeError, ValueError, TypeError, LookupError) as exc:
            evidence = [Evidence(f"tag {tag}", State.UNKNOWN, f"unreadable: {exc!r}")]
            evidence.extend(
                Evidence(name, State.UNKNOWN, f"last seen {latest[path].location}")
                for name, path in REQUIRED_WORKFLOWS.items()
                if path in latest
            )

        states = {entry.state for entry in evidence}
        blockers = "; ".join(
            f"{entry.workflow}: {entry.detail}"
            for entry in evidence
            if entry.state is not State.GREEN
        )
        if State.FAILED in states:
            raise GateBlockedError(blockers)
        now = clock()
        if now >= limit:
            raise GateBlockedError(f"no verdict after {now - start:.0f}s: {blockers}")
        if State.UNKNOWN not in states:
            last_known = now
        # Leave time for the final API reads instead of sleeping to the deadline.
        remaining = deadline - now - API_TIMEOUT_SECONDS
        if remaining <= 0:
            raise GateBlockedError(f"no verdict after {now - start:.0f}s: {blockers}")
        print(f"Waiting for {blockers}", flush=True)
        sleep(min(POLL_SECONDS, remaining, last_known + UNKNOWN_GRACE_SECONDS - now))
        if clock() >= last_known + UNKNOWN_GRACE_SECONDS:
            raise GateBlockedError(
                f"no verdict after {clock() - start:.0f}s: {blockers}",
            )


def report(text: str) -> None:
    """Print the verdict and add it to the job summary.

    Args:
        text: Verdict text.
    """
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with Path(summary).open("a", encoding="utf-8") as handle:
            handle.write(f"## Release CI gate\n\n{text}\n")


def can_finish(*, repo: str, tag: str, sha: str) -> bool:
    """Revalidate the tag before allowing a verified release to finish.

    Args:
        repo: Source repository.
        tag: Original tag.
        sha: Commit built by this run.

    Returns:
        Whether the release is already live and the tag still matches.
    """
    upload = os.environ.get("PYPI_UPLOAD")
    if upload != "false" and not (
        upload is None and already_published(Path("gate/dist"), tag=tag)
    ):
        return False
    try:
        resolve_tag(repo=repo, tag=tag, fetch=api_reader(deadline=None), expected=sha)
    except (GateBlockedError, RuntimeError, ValueError, TypeError, LookupError):
        return False
    return True


def tag_commit(env: Mapping[str, str], *, tag: str) -> str:
    """Validate the tag run's build context before resolving the live tag.

    Args:
        env: GitHub Actions environment for this run.
        tag: Expected release tag, including any version prefix.

    Returns:
        The commit SHA recorded by the build.

    Raises:
        ValueError: The tag ref differs or the commit SHA is missing or invalid.
    """
    sha = env.get("GITHUB_SHA", "")
    if env.get("GITHUB_REF") != f"refs/tags/{tag}" or not _COMMIT_SHA.fullmatch(sha):
        raise ValueError("missing or inconsistent tag commit")
    return sha


def main(argv: list[str] | None = None) -> int:
    """Run the gate.

    Args:
        argv: Command-line arguments, defaulting to ``sys.argv``.

    Returns:
        ``0`` when publication may proceed, ``1`` when it is blocked.
    """
    parser = argparse.ArgumentParser(description="Require green CI for a release tag.")
    parser.add_argument("--wait-minutes", type=int, default=DEFAULT_WAIT_MINUTES)
    args = parser.parse_args(argv)
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    tag = os.environ.get("RELEASE_TAG", "")
    if not repo or not tag:
        print("::error title=Release CI gate::RELEASE_TAG or GITHUB_REPOSITORY unset")
        return 1
    try:
        sha = tag_commit(env=os.environ, tag=tag)
    except ValueError as exc:
        print(f"::error title=Release CI gate::{exc}")
        return 1
    if os.environ.get("PYPI_UPLOAD", "true") not in {"true", "false"}:
        print("::error title=Release CI gate::missing PyPI preflight verdict")
        return 1
    try:
        evidence = require_green(
            repo=repo,
            tag=tag,
            built_sha=sha,
            wait_seconds=args.wait_minutes * 60,
        )
    except GateBlockedError as exc:
        reason = " ".join(str(exc).split())
        if not isinstance(exc, TagChangedError) and can_finish(
            repo=repo,
            tag=tag,
            sha=sha,
        ):
            text = (
                f"Continuing verified release {tag} ({sha}) without a green CI "
                f"verdict. {reason}"
            )
            print(f"::warning title=Release CI not confirmed::{text}")
            report(text)
            return 0
        print(f"::error title=Release CI gate::{reason}")
        report(f"Publication of `{tag}` is blocked. {reason}")
        return 1
    lines = "\n".join(f"- {entry.workflow}: {entry.detail}" for entry in evidence)
    report(f"CI is green for `{tag}`:\n\n{lines}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
