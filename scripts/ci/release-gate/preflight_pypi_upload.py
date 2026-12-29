#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
"""Decide whether a release still has to be uploaded to PyPI (#3907).

Compares the attested files in ``DIST_DIR`` with what PyPI holds for the
tag's version and writes ``upload=true`` or ``upload=false``:

- ``true``: PyPI verifiably does not have the version.
- ``false``: PyPI has exactly these files with exactly these SHA-256 digests.

Anything else blocks: a partial or larger file set, a different digest, a
yanked file, or an answer that cannot be read or does not add up.

A 404 alone never proves absence. The project index, which must name the
project and list its versions, has to omit the version too. Both pages are
cached, so an upload made moments ago can be missing from one of them. On a
rerun, a prior upload step that could have written bytes rules out authorizing
a second upload on cached absence. Only the first push for a version can
proceed immediately. Other runs and manual dispatch require repeated absence.

Usage:
    RELEASE_TAG=v1.2.3 python3 scripts/ci/release-gate/preflight_pypi_upload.py \
        DIST_DIR

Environment:
    RELEASE_TAG: Tag being published, ``X.Y.Z`` or ``X.Y.Z(a|b|rc)N``, with an
        optional leading ``v``.
    GITHUB_OUTPUT: Receives the ``upload`` line. Required.

Exit codes:
    0 — Decided; ``upload`` is written.
    1 — Blocked; ``upload`` is not written.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from github_api import complete_history, gh_json

PACKAGE = "lintro"
PYPI = "https://pypi.org"
INDEX_TYPE = "application/vnd.pypi.simple.v1+json"
RELEASE_TYPE = "application/json"
NOT_FOUND = {"message": "Not Found"}

TIMEOUT_SECONDS = 15
MAX_BYTES = 32 * 1024 * 1024
MAX_READS = 6
ABSENT_READS = 3
POLL_SECONDS = 20
# PyPI advertises max-age=600 on the simple index and 900 on release JSON.
# A negative response can outlive a failed attempt that wrote some files.
CACHE_WINDOW = timedelta(seconds=900)

_TAG = re.compile(r"v?(\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?)", re.ASCII)

Files = dict[str, str]


class BlockedError(Exception):
    """The upload must be neither run nor skipped."""


class UnreadableError(Exception):
    """PyPI gave no usable answer; another read may."""


class InconsistentError(UnreadableError):
    """Some PyPI pages show the version and others do not."""


class _NoRedirect(HTTPRedirectHandler):
    """Refuse redirects, so only pypi.org itself can answer."""

    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        """Turn every redirect into an HTTP error."""


_OPENER = build_opener(_NoRedirect)


def fetch_json(path: str, *, content_type: str) -> tuple[int, dict[str, Any]]:
    """Read one JSON object from PyPI.

    Args:
        path: Path below the PyPI root.
        content_type: Media type to request and to insist on.

    Returns:
        The status, 200 or 404, and the decoded object.

    Raises:
        UnreadableError: If the answer is anything else.
    """
    request = Request(
        f"{PYPI}/{path}",
        headers={"Accept": content_type, "User-Agent": "release-preflight"},
    )
    try:
        try:
            response = _OPENER.open(request, timeout=TIMEOUT_SECONDS)
        except HTTPError as exc:
            response = exc
        with response:
            status = response.status
            received = response.headers.get_content_type()
            body = response.read(MAX_BYTES + 1)
        payload = json.loads(body) if len(body) <= MAX_BYTES else None
    except (OSError, HTTPException, ValueError) as exc:
        raise UnreadableError(f"/{path}: {exc!r}") from exc
    if (
        status not in (200, 404)
        or received != content_type
        or not isinstance(payload, dict)
    ):
        raise UnreadableError(f"/{path}: unexpected HTTP {status} {received} answer")
    return status, payload


def local_files(dist: Path, *, version: str, gate: bool = False) -> Files:
    """Hash the distributions and check that they belong to the version.

    Args:
        dist: Directory the upload step will publish.
        version: Version named by the tag.
        gate: The build gate also holds its verified checksums sidecar.

    Returns:
        SHA-256 digest per file name.

    Raises:
        BlockedError: If the set is not one sdist plus wheels of this version.
    """
    sdist = f"{PACKAGE}-{version}.tar.gz"
    wheel = re.compile(
        rf"{PACKAGE}-{re.escape(version)}-[\w.]+-[\w.]+-[\w.]+\.whl",
        re.ASCII,
    )
    files: Files = {}
    for path in sorted(dist.iterdir()) if dist.is_dir() else []:
        if gate and path.name == "SHA256SUMS":
            continue
        named = path.name == sdist or wheel.fullmatch(path.name)
        if not named or path.is_symlink() or not path.is_file():
            raise BlockedError(f"{path.name} is not a {PACKAGE} {version} distribution")
        files[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    if sdist not in files or len(files) < 2:
        raise BlockedError(f"{dist} must hold one sdist and at least one wheel")
    return files


def published_files(version: str) -> Files | None:
    """Read what PyPI holds for the version, once.

    Args:
        version: Version named by the tag.

    Returns:
        SHA-256 digest per file name, or ``None`` when both pages agree that
        the version does not exist.

    Raises:
        BlockedError: If a published file is yanked.
        InconsistentError: If the two pages disagree.
        UnreadableError: If an answer is not about this project and version.
    """
    status, index = fetch_json(f"simple/{PACKAGE}/", content_type=INDEX_TYPE)
    if (
        status != 200
        or index["name"] != PACKAGE
        or not isinstance(index["versions"], list)
        or not index["versions"]
        or not all(isinstance(item, str) for item in index["versions"])
        or not isinstance(index["files"], list)
        or not index["files"]
    ):
        raise UnreadableError("the project index does not describe the project")
    prefixes = (f"{PACKAGE}-{version}-", f"{PACKAGE}-{version}.tar.gz")
    indexed = {}
    listed = version in index["versions"]
    for entry in index["files"]:
        name = entry["filename"]
        if name.startswith(prefixes):
            if entry.get("yanked", False) is not False:
                raise BlockedError(f"{PACKAGE} {version} is yanked on PyPI")
            indexed[name] = entry["hashes"]["sha256"]
    status, release = fetch_json(
        f"pypi/{PACKAGE}/{version}/json",
        content_type=RELEASE_TYPE,
    )
    if status == 404:
        if release != NOT_FOUND:
            raise UnreadableError("the release page sent an unknown 404 answer")
        if listed or indexed:
            raise InconsistentError("the index lists a version with no release page")
        return None
    if (release["info"]["name"], release["info"]["version"]) != (PACKAGE, version):
        raise UnreadableError("the release page describes another release")
    published = {url["filename"]: url["digests"]["sha256"] for url in release["urls"]}
    if any(url["yanked"] is not False for url in release["urls"]):
        raise BlockedError(f"{PACKAGE} {version} is yanked on PyPI")
    if not listed or indexed != published:
        raise InconsistentError("the index and the release page list different files")
    return published


def already_published(dist: Path, *, tag: str) -> bool:
    """Check for an exact match when repeating the build gate.

    Args:
        dist: Already verified distribution directory including SHA256SUMS.
        tag: Original release tag.

    Returns:
        True only if both PyPI endpoints match every local file.
    """
    match = _TAG.fullmatch(tag)
    if not match:
        return False
    version = match.group(1)
    try:
        local = local_files(dist, version=version, gate=True)
        return published_files(version) == local
    except (
        OSError,
        BlockedError,
        UnreadableError,
        LookupError,
        TypeError,
        AttributeError,
    ):
        return False


def may_have_published(job: dict[str, Any]) -> bool:
    """Distinguish a known publication from an attempt that failed before upload.

    Args:
        job: A previous PyPI job, with its steps.

    Returns:
        True if absence cannot establish that the job wrote no files.

    Raises:
        BlockedError: If a failed attempt is newer than PyPI's cache window.
    """
    conclusion = job["conclusion"]
    if conclusion == "skipped":
        return False
    # Success includes a preflight that confirmed identical published files.
    # An active job or unknown outcome cannot establish absence either.
    if conclusion not in {"failure", "cancelled", "timed_out", "startup_failure"}:
        return True
    steps = job["steps"]
    # GitHub documents a null runner_id before assignment and also sends 0. An
    # absent or false value, or a named runner, does not prove a non-start.
    runner = job.get("runner_id", False)
    unassigned = runner is None or (type(runner) is int and runner == 0)
    if steps == [] and unassigned and job.get("runner_name") in (None, ""):
        return False
    uploads = [step["conclusion"] for step in steps if step["name"] == "Upload to PyPI"]
    if uploads == ["skipped"]:
        return False
    if "success" in uploads or len(uploads) > 1 or not job.get("completed_at"):
        return True
    # A runner can fail before it reports any steps. Treat an uncertain
    # write exactly like an interrupted upload, even with no step record.
    finished = datetime.fromisoformat(job["completed_at"])
    if finished.tzinfo is None:
        return True
    expires = finished + CACHE_WINDOW
    if time.time() <= expires.timestamp():
        raise BlockedError(
            f"PyPI absence may be cached; retry after {expires.isoformat()}",
        )
    return False


def possible_write(
    repo: str,
    run: dict[str, Any],
    *,
    before: int | None = None,
) -> bool:
    """Check all upload attempts, including successes that skipped duplicate bytes.

    Args:
        repo: Repository hosting the workflow.
        run: Publication run to inspect.
        before: Exclude this and later attempts of the current run.

    Returns:
        Whether the run could already have published this version.

    Raises:
        BlockedError: If job history is incomplete.
    """
    pages = gh_json(
        f"repos/{repo}/actions/runs/{run['id']}/jobs?filter=all&per_page=100",
        "--paginate",
        "--slurp",
        timeout=TIMEOUT_SECONDS,
    )
    if not isinstance(pages, list) or not pages:
        raise BlockedError("missing PyPI job history")
    if not complete_history(pages, field="jobs"):
        raise BlockedError("incomplete PyPI job history")
    jobs = [job for page in pages for job in page["jobs"]]
    # filter=all retains jobs from older attempts even when a later attempt
    # never started. Only a complete listing can establish that none ran.
    if (
        before is None
        and len(pages) == 1
        and pages[0]["jobs"] == []
        and run.get("status") == "completed"
        and run.get("conclusion") in {"cancelled", "startup_failure"}
    ):
        return False
    if (
        before is not None
        and all(job["run_attempt"] == before for job in jobs)
        and any(job["name"] == "Upload to PyPI" for job in jobs)
    ):
        # The current upload job is visible, but no earlier attempt had jobs.
        return False
    previous = [
        job
        for job in jobs
        if job["name"] == "Upload to PyPI"
        and (before is None or job["run_attempt"] < before)
    ]
    if not previous:
        raise BlockedError("incomplete PyPI job history")
    return any(may_have_published(job) for job in previous)


def required_absence_reads() -> int | None:
    """Check both tag spellings and earlier attempts before trusting absence.

    Returns:
        Required consistent reads, or None if absence cannot disprove a write.

    Raises:
        BlockedError: If the previous job history is incomplete or unreadable.
    """
    try:
        attempt = int(os.environ["GITHUB_RUN_ATTEMPT"])
        current = int(os.environ["GITHUB_RUN_ID"])
        repo = os.environ["GITHUB_REPOSITORY"]
        tag = os.environ["RELEASE_TAG"]
        version = tag.removeprefix("v")
        current_run = None
        fresh = attempt == 1 and os.environ.get("GITHUB_EVENT_NAME") == "push"
        for ref in (tag, version if tag != version else f"v{version}"):
            result = gh_json(
                f"repos/{repo}/actions/workflows/publish-pypi-on-tag.yml/runs"
                f"?branch={ref}&per_page=100",
                timeout=TIMEOUT_SECONDS,
            )
            if not isinstance(result, dict) or not complete_history(
                [result],
                field="workflow_runs",
            ):
                raise BlockedError("incomplete PyPI run history")
            for run in result["workflow_runs"]:
                if run["head_branch"] != ref:
                    raise BlockedError("unexpected publication ref")
                if run["id"] == current:
                    if ref != tag:
                        raise BlockedError("unexpected current PyPI ref")
                    current_run = run
                else:
                    fresh = False
                    if possible_write(repo, run):
                        return None
        if current_run is None or attempt < 1:
            raise BlockedError("missing current PyPI run")
        if attempt > 1 and possible_write(repo, current_run, before=attempt):
            return None
        return 1 if fresh else ABSENT_READS
    except (RuntimeError, ValueError, LookupError, TypeError) as exc:
        raise BlockedError(f"unreadable PyPI job history: {exc}") from exc


def needs_upload(
    local: Files,
    *,
    read: Callable[[], Files | None],
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Compare local and published files until the answer is certain.

    Args:
        local: Digest per local file.
        read: Reads PyPI once.
        sleep: Sleep function.

    Returns:
        ``True`` when the version is absent, ``False`` when it is complete and
        identical.

    Raises:
        BlockedError: If a digest differs, or no read settles the question.
    """
    absent, seen, reason = 0, False, ""
    required: int | None = 0
    for attempt in range(MAX_READS):
        if attempt:
            sleep(POLL_SECONDS)
        try:
            published = read()
        except (UnreadableError, LookupError, TypeError, AttributeError) as exc:
            absent, reason = 0, f"PyPI is unreadable: {exc!r}"
            # A failed read can follow a positive index or release response.
            seen = True
            continue
        if published is None:
            absent += 1
            if required == 0:
                required = required_absence_reads()
            if required is None:
                reason = "a prior upload may have run but PyPI still shows no release"
                continue
            if not seen and absent >= required:
                return True
            reason = "PyPI does not consistently show the version as absent"
            continue
        if published == local:
            return False
        absent, seen = 0, True
        changed = [
            name for name in local if published.get(name, local[name]) != local[name]
        ]
        if changed:
            raise BlockedError(f"PyPI holds different bytes for {', '.join(changed)}")
        reason = (
            f"PyPI holds {sorted(published)}, but this run would upload {sorted(local)}"
        )
    raise BlockedError(reason)


def main(argv: list[str] | None = None) -> int:
    """Run the preflight.

    Args:
        argv: Command-line arguments, defaulting to ``sys.argv[1:]``.

    Returns:
        ``0`` when decided, ``1`` when blocked.
    """
    args = sys.argv[1:] if argv is None else argv
    tag = _TAG.fullmatch(os.environ.get("RELEASE_TAG", ""))
    output = os.environ.get("GITHUB_OUTPUT", "")
    if len(args) != 1 or not tag or not output:
        print(
            "::error title=PyPI preflight::needs DIST_DIR, GITHUB_OUTPUT and a "
            "RELEASE_TAG like v1.2.3",
        )
        return 1
    version = tag.group(1)
    try:
        local = local_files(Path(args[0]), version=version)
        upload = needs_upload(local, read=lambda: published_files(version))
    except BlockedError as exc:
        print(f"::error title=PyPI preflight::{exc}")
        return 1
    with Path(output).open("a", encoding="utf-8") as handle:
        handle.write(f"upload={str(upload).lower()}\n")
    verdict = "absent, upload" if upload else "complete and identical, skip the upload"
    print(f"{PACKAGE} {version} on PyPI: {verdict}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
