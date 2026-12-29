#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
"""Report a failed main CI attempt on a release already on PyPI (#3907).

This observer never authorizes or retries an upload. It reads the publish
run's manifest as data only, without checking out the triggering revision.
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess  # nosec B404 - fixed GitHub CLI artifact read
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import preflight_pypi_upload as pypi
import require_ci_green as gate
from github_api import complete_history

PUBLISH_PATH = ".github/workflows/publish-pypi-on-tag.yml"
MANIFEST_LIMIT = 1024 * 1024


READ_ERRORS = (
    AttributeError,
    LookupError,
    OSError,
    RuntimeError,
    TypeError,
    ValueError,
    zipfile.BadZipFile,
    subprocess.SubprocessError,
    gate.GateBlockedError,
    pypi.BlockedError,
    pypi.UnreadableError,
)


class ObservationError(ValueError):
    """Explain a release mismatch using only fixed, safe diagnostic text."""


def read_manifest(
    *,
    repo: str,
    artifact: dict[str, Any],
    run_id: int,
) -> dict[str, Any]:
    """Read one small release manifest without extracting the archive.

    Args:
        repo: Repository slug.
        artifact: Manifest artifact from the publishing workflow.
        run_id: Expected publication run ID.

    Returns:
        Parsed manifest from the publishing workflow.

    Raises:
        ValueError: If the artifact is expired or malformed.
    """
    if (
        artifact["name"] != "release-manifest"
        or artifact["workflow_run"]["id"] != run_id
        or artifact["expired"]
        or not 0 < artifact["size_in_bytes"] <= MANIFEST_LIMIT
    ):
        raise ValueError("invalid or expired release manifest")
    endpoint = f"repos/{repo}/actions/artifacts/{int(artifact['id'])}/zip"
    archive = (
        subprocess.run(  # nosec B603, B607 - fixed gh command, numeric artifact ID
            ["gh", "api", endpoint],
            stdout=subprocess.PIPE,
            check=True,
            timeout=gate.API_TIMEOUT_SECONDS,
        )
    )
    with zipfile.ZipFile(io.BytesIO(archive.stdout)) as bundle:
        (member,) = bundle.infolist()
        if (
            member.filename != "release-manifest.json"
            or member.file_size > MANIFEST_LIMIT
        ):
            raise ValueError("unexpected release manifest archive")
        data = json.loads(bundle.read(member))
    if not isinstance(data, dict):
        raise ValueError("invalid manifest document")
    return data


def possible_transfer(job: dict[str, Any], *, absent: bool) -> bool:
    """Check actual transfer activity and respect the PyPI cache window.

    Args:
        job: One upload attempt, including the actual transfer step.
        absent: Whether both PyPI pages agree the version is absent.

    Returns:
        True if a write may be hidden or a prior job confirmed published files.
    """
    if job["conclusion"] is not None:
        try:
            if pypi.may_have_published(job):
                return True
        except pypi.BlockedError:
            # Even a runner lost before it reported steps could have written.
            return True
        if absent or job["conclusion"] == "skipped":
            return False
    # The upload job starts before the CI recheck. For a live job only the
    # transfer step is evidence. A failed PyPI read cannot disprove it either.
    return any(
        step["name"] == "Upload to PyPI"
        and step["conclusion"] != "skipped"
        and (
            step.get("started_at")
            or step["status"] == "in_progress"
            or step["conclusion"] == "success"
        )
        for step in job.get("steps") or []
    )


def has_transfer(
    *,
    repo: str,
    publish: dict[str, Any],
    fetch: gate.Fetch,
    absent: bool,
) -> bool:
    """Check all attempts for a transfer that a cached PyPI read might hide.

    Args:
        repo: Repository hosting the release.
        publish: One tagged publication run.
        fetch: Reader for all attempts, including previous successful uploads.
        absent: Whether PyPI confirmed absence rather than failing to respond.

    Returns:
        Whether a transfer could explain a missing or unreadable PyPI result.

    Raises:
        ObservationError: If the job history is incomplete.
    """
    run_id = int(publish["id"])
    endpoint = f"repos/{repo}/actions/runs/{run_id}/jobs?filter=all&per_page=100"
    history = fetch(endpoint)
    total = history["total_count"]
    pages = [history]
    # Two publish attempts already span more than GitHub's 100-job page.
    # An unstable listing may repeat a job and hide a previous upload.
    for page in range(2, (total + 99) // 100 + 1):
        more = fetch(f"{endpoint}&page={page}")
        if more["total_count"] != total or not more["jobs"]:
            raise ObservationError("incomplete upload history")
        pages.append(more)
    if not complete_history(pages, field="jobs"):
        raise ObservationError("incomplete upload history")
    return any(
        possible_transfer(job, absent=absent)
        for page in pages
        for job in page["jobs"]
        if job["name"] == "Upload to PyPI"
    )


def read_published(
    *,
    repo: str,
    publish: dict[str, Any],
    version: str,
    fetch: gate.Fetch,
) -> pypi.Files | None:
    """Compare registry evidence with transfer activity before raising an alert.

    Args:
        repo: Repository hosting the release.
        publish: Tagged publication run.
        version: Package version without the tag prefix.
        fetch: Reader for the upload history.

    Returns:
        Published files, or None without publication evidence.

    Raises:
        ObservationError: If PyPI and upload evidence do not establish a safe match.
    """
    try:
        try:
            files = pypi.published_files(version)
        except pypi.UnreadableError:
            time.sleep(2)
            files = pypi.published_files(version)
    except pypi.BlockedError as exc:
        raise ObservationError("yanked PyPI distribution") from exc
    except pypi.InconsistentError as exc:
        raise ObservationError("PyPI indexes disagree") from exc
    except (pypi.UnreadableError, AttributeError, LookupError, TypeError) as exc:
        if has_transfer(repo=repo, publish=publish, fetch=fetch, absent=False):
            raise ObservationError("PyPI unavailable after upload activity") from exc
        print(f"::warning::PyPI unreadable for {version} ({type(exc).__name__})")
        return None
    if files is None and has_transfer(
        repo=repo,
        publish=publish,
        fetch=fetch,
        absent=True,
    ):
        raise ObservationError("PyPI absence may be cached after upload")
    return files


def verify_release(
    *,
    repo: str,
    sha: str,
    tag: str,
    publish: dict[str, Any],
    fetch: gate.Fetch,
) -> bool:
    """Compare PyPI with the files verified by the tagged workflow.

    Args:
        repo: Repository slug.
        sha: Commit of the failed main push.
        tag: Version tag of the publishing run.
        publish: Publishing run and its attempt history.
        fetch: GitHub API reader.

    Returns:
        False before publication, true for the same verified release.

    Raises:
        ObservationError: If the release cannot be matched to the published files.
    """
    match = pypi._TAG.fullmatch(tag)
    if not match:
        return False
    version = match.group(1)
    run_id = int(publish["id"])
    published = read_published(
        repo=repo,
        publish=publish,
        version=version,
        fetch=fetch,
    )
    if published is None:
        return False
    try:
        gate.resolve_tag(repo=repo, tag=tag, fetch=fetch, expected=sha)
    except gate.TagChangedError as exc:
        raise ObservationError("release tag moved") from exc
    if f"lintro-{version}.tar.gz" not in published or not any(
        name.endswith(".whl") for name in published
    ):
        raise ObservationError("incomplete PyPI distributions")
    listing = fetch(
        f"repos/{repo}/actions/runs/{run_id}/artifacts?name=release-manifest&per_page=100",
    )
    # Release-gate reruns can leave multiple artifacts with the same name.
    # An expired or incomplete attempt must not hide another exact match.
    if not complete_history([listing], field="artifacts"):
        raise ObservationError("incomplete release manifest listing")
    readable = False
    for artifact in listing["artifacts"]:
        try:
            manifest = read_manifest(repo=repo, artifact=artifact, run_id=run_id)
            files = manifest["files"]
            readable = True
            if (
                manifest["schema"] == 1
                and manifest["tag"] == tag
                and manifest["run_id"] == str(run_id)
                and isinstance(files, dict)
                and {
                    name: entry["sha256"]
                    for name, entry in files.items()
                    if name.endswith((".whl", ".tar.gz"))
                }
                == published
            ):
                return True
        except READ_ERRORS:
            continue
    if not readable:
        raise ObservationError("release manifest missing, expired or unreadable")
    raise ObservationError("release manifest or distribution checksums differ")


def publications(
    *,
    repo: str,
    sha: str,
    fetch: gate.Fetch,
) -> tuple[list[dict[str, Any]], bool]:
    """Select only this repository's tag publication runs for the CI commit.

    Args:
        repo: Repository slug.
        sha: Commit from the trusted main push.
        fetch: GitHub API reader.

    Returns:
        Visible tag candidates and whether the listing is complete.
    """
    history = fetch(
        f"repos/{repo}/actions/workflows/{Path(PUBLISH_PATH).name}/runs"
        f"?head_sha={sha}&per_page=100",
    )
    # Unlike the upload gate, the observer must still investigate a known
    # candidate when a page is missing. Never infer publication from a row.
    complete = complete_history([history], field="workflow_runs")
    candidates = [
        run
        for run in history["workflow_runs"]
        if isinstance(run, dict)
        and type(run.get("id")) is int
        and run["id"] > 0
        and run.get("event") in ("push", "workflow_dispatch")
        and run.get("path") == PUBLISH_PATH
        and run.get("head_sha") == sha
        and isinstance(run.get("repository"), dict)
        and run["repository"].get("full_name") == repo
        and isinstance(run.get("head_repository"), dict)
        and run["head_repository"].get("full_name") == repo
        and isinstance(run.get("head_branch"), str)
        and pypi._TAG.fullmatch(run["head_branch"])
    ]
    return candidates, complete


def current_attempt(
    *,
    repo: str,
    run: dict[str, Any],
    path: str,
    fetch: gate.Fetch,
) -> gate.State | None:
    """Check for a newer attempt and retry one stale CI snapshot.

    Args:
        repo: Repository slug.
        run: Trusted failed event.
        path: Expected CI workflow file.
        fetch: GitHub API reader.

    Returns:
        Failed or unknown for a current event, None for a superseded one.
    """
    latest: gate.Latest = {}
    gate.observe(run, latest)
    for check in range(2):
        try:
            state = gate.read_evidence(
                workflow=run["name"],
                path=path,
                repo=repo,
                sha=run["head_sha"],
                fetch=fetch,
                latest=latest,
            ).state
        except READ_ERRORS:
            state = gate.State.UNKNOWN
        observed = latest[path]
        # A partial listing can raise the gate's minimum known attempt but
        # cannot establish that a failed event has been superseded.
        if state != gate.State.UNKNOWN and (observed.identity, observed.attempt) != (
            run["id"],
            run["run_attempt"],
        ):
            return None
        if state == gate.State.FAILED:
            return state
        if not check:
            time.sleep(2)
    return gate.State.UNKNOWN


def alerts(*, repo: str, run: dict[str, Any], fetch: gate.Fetch) -> list[str]:
    """Find published versions affected by a current failed CI run.

    Args:
        repo: Repository slug.
        run: Completed workflow run from the event payload.
        fetch: GitHub API reader.

    Returns:
        Release messages for the current attempt, with publication links.

    Raises:
        ObservationError: If incomplete history leaves no publication to report.
    """
    sha = run["head_sha"]
    name = run["name"]
    path = gate.REQUIRED_WORKFLOWS.get(name)
    if (
        not path
        or run["status"] != "completed"
        or run["conclusion"] == "success"
        or not re.fullmatch(r"[a-f0-9]{40}", sha)
        or not gate.is_trusted_run(run, repo=repo, sha=sha, path=path)
    ):
        return []
    candidates, complete = publications(repo=repo, sha=sha, fetch=fetch)
    verified: dict[str, str] = {}
    uncertain: dict[str, str] = {}
    for publish in candidates:
        tag = publish["head_branch"]
        version = tag.removeprefix("v")
        if version in verified:
            continue
        link = f"https://github.com/{repo}/actions/runs/{int(publish['id'])}"
        try:
            if verify_release(
                repo=repo,
                sha=sha,
                tag=tag,
                publish=publish,
                fetch=fetch,
            ):
                verified[version] = f"published {tag}. Publication {link}"
        except READ_ERRORS as exc:
            uncertain[version] = (
                f"{name} did not pass. Could not verify publication of {tag} "
                f"({reason(exc)}). "
                f"Publication {link}"
            )
    if not verified and not uncertain:
        if not complete:
            raise ObservationError("incomplete publish history")
        return []
    # Only check the latest attempt once we have a release to investigate.
    # A stale snapshot while the gate is blocking upload needs no issue.
    state = current_attempt(repo=repo, run=run, path=path, fetch=fetch)
    if state is None:
        return []
    status = (
        f"{name} did not pass for"
        if state == gate.State.FAILED
        else f"Could not verify the latest {name} attempt for"
    )
    uncertain.update(
        {version: f"{status} {text}" for version, text in verified.items()},
    )
    messages = list(uncertain.values())
    if not complete:
        messages.append("Could not verify all releases (incomplete publish history).")
    return messages


def reason(exc: Exception) -> str:
    """Return a safe reason without copying API responses into a public issue.

    Args:
        exc: Evidence error.

    Returns:
        Controlled text or the exception type.
    """
    if isinstance(exc, RuntimeError):
        return "GitHub API unavailable after retry"
    return str(exc) if isinstance(exc, ObservationError) else type(exc).__name__


def main() -> None:
    """Pass a diagnostic to the isolated notifier without failing recovered CI."""
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    run = event["workflow_run"]
    repo = os.environ["GITHUB_REPOSITORY"]
    read = gate.api_reader(deadline=None)

    def fetch(endpoint: str) -> Any:
        """Retry one transient GitHub error before reporting missing evidence."""
        try:
            return read(endpoint)
        except RuntimeError:
            time.sleep(2)
            return read(endpoint)

    try:
        messages = alerts(repo=repo, run=run, fetch=fetch)
        notify = bool(messages)
    except READ_ERRORS as exc:
        # Without a known publication candidate, keep the diagnostic in Actions.
        notify = False
        messages = [f"Could not verify publication ({reason(exc)})."]
        print(f"::warning::{messages[0]}")
    if not messages:
        return
    attempt = int(run["run_attempt"])
    link = f"https://github.com/{repo}/actions/runs/{int(run['id'])}/attempts/{attempt}"
    observer_id = int(os.environ["GITHUB_RUN_ID"])
    observer = f"https://github.com/{repo}/actions/runs/{observer_id}"
    body = "\n\n".join(
        [
            *messages,
            f"Commit {run['head_sha']}. CI attempt {attempt} {link}",
            f"Observation {observer}",
        ],
    )
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        print(body, file=summary)
    if not notify:
        return
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        print(f"notice={json.dumps(body)}", file=output)


if __name__ == "__main__":
    main()
