# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
"""Tests for the PyPI upload preflight (#3907). None of them use the network."""

from __future__ import annotations

import hashlib
import io
import json
from email.message import Message
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request

import pytest
from assertpy import assert_that

from tests.module_helpers import load_fresh_module

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "ci" / "release-gate" / "preflight_pypi_upload.py"
SDIST = "lintro-1.2.3.tar.gz"
WHEEL = "lintro-1.2.3-py3-none-any.whl"
FILES = {name: hashlib.sha256(name.encode()).hexdigest() for name in (SDIST, WHEEL)}
OTHER = "0" * 64


with pytest.MonkeyPatch.context() as _patch:
    MODULE = load_fresh_module(_patch, path=SCRIPT, name="preflight_pypi_upload")


class PyPI:
    """A fake pypi.org opener with one state per read; the last one repeats.

    A state is ``(index files, release files)``. ``None`` means the page does
    not know the version.
    """

    def __init__(self, *states: tuple[dict[str, str] | None, dict[str, str] | None]):
        """Store the states and start before the first read."""
        self.states = list(states)
        self.reads = 0
        self.slept = 0.0
        self.index: dict[str, Any] = {"name": "lintro"}
        self.release: dict[str, Any] = {}
        self.override: dict[str, tuple[int, str, bytes]] = {}

    def sleep(self, seconds: float) -> None:
        """Record the wait instead of sleeping."""
        self.slept += seconds

    def open(self, request: Request, *, timeout: float) -> Any:
        """Answer one request the way ``OpenerDirector.open`` does."""
        assert_that(timeout).is_equal_to(MODULE.TIMEOUT_SECONDS)
        kind = "index" if "/simple/" in request.full_url else "release"
        if kind == "index":
            assert_that(request.full_url).is_equal_to("https://pypi.org/simple/lintro/")
            self.reads += 1
        index, release = self.states[min(self.reads, len(self.states)) - 1]
        status, content_type, payload = 200, str(request.get_header("Accept")), {}
        if kind == "index":
            payload = {
                "versions": ["1.2.2", *([] if index is None else ["1.2.3"])],
                "files": [
                    {"filename": name, "hashes": {"sha256": digest}}
                    for name, digest in {
                        "lintro-1.2.2.tar.gz": OTHER,
                        **(index or {}),
                    }.items()
                ],
                **self.index,
            }
        elif release is None:
            status, payload = 404, {"message": "Not Found"}
        else:
            payload = {
                "info": {"name": "lintro", "version": "1.2.3"},
                "urls": [
                    {"filename": name, "digests": {"sha256": digest}, "yanked": False}
                    for name, digest in release.items()
                ],
                **self.release,
            }
        body = json.dumps(payload).encode()
        status, content_type, body = self.override.get(
            kind,
            (status, content_type, body),
        )
        headers = Message()
        headers["Content-Type"] = content_type
        answer = HTTPError(request.full_url, status, "", headers, io.BytesIO(body))
        if status >= 300:
            raise answer
        return answer


ABSENT = (None, None)
COMPLETE = (FILES, FILES)
PARTIAL = ({SDIST: FILES[SDIST]}, {SDIST: FILES[SDIST]})


@pytest.fixture
def run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Any:
    """Return a runner giving ``true``, ``false`` or the blocking message."""
    dist = tmp_path / "dist"
    dist.mkdir()
    for name in FILES:
        (dist / name).write_bytes(name.encode())
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")

    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_RUN_ID", "42")

    def current_run(endpoint: str, **_kwargs: Any) -> Any:
        assert_that(endpoint).contains("publish-pypi-on-tag.yml/runs?branch=")
        runs = [{"id": 42, "head_branch": "v1.2.3"}] if "branch=v" in endpoint else []
        return {"total_count": len(runs), "workflow_runs": runs}

    monkeypatch.setattr(MODULE, "gh_json", current_run)

    def _run(pypi: PyPI, *, tag: str = "v1.2.3") -> str:
        output.unlink(missing_ok=True)
        monkeypatch.setenv("RELEASE_TAG", tag)
        monkeypatch.setattr(MODULE, "_OPENER", pypi)
        monkeypatch.setattr(
            MODULE.needs_upload,
            "__kwdefaults__",
            {"sleep": pypi.sleep},
        )
        code = MODULE.main([str(dist)])
        text = capsys.readouterr().out
        if code:
            assert_that(output.exists()).is_false()
            assert_that(text).starts_with("::error title=PyPI preflight::")
            return str(text)
        return output.read_text(encoding="utf-8").strip().removeprefix("upload=")

    return _run


def test_verified_absence_authorizes_the_upload(run: Any) -> None:
    """Both pages have to omit the version on every required read."""
    pypi = PyPI(ABSENT)

    assert_that(run(pypi)).is_equal_to("true")
    assert_that(pypi.reads).is_equal_to(MODULE.ABSENT_READS)


def test_a_complete_identical_release_is_skipped_at_once(run: Any) -> None:
    """A rerun after a finished upload submits nothing."""
    pypi = PyPI(COMPLETE)

    assert_that(run(pypi)).is_equal_to("false")
    assert_that(pypi.slept).is_zero()


@pytest.mark.parametrize(
    "states",
    [
        pytest.param([ABSENT, COMPLETE], id="both-pages-late"),
        pytest.param([(None, FILES), COMPLETE], id="index-late"),
        pytest.param([(FILES, None), COMPLETE], id="release-page-late"),
        pytest.param([PARTIAL, COMPLETE], id="second-file-late"),
    ],
)
def test_a_late_index_after_an_upload_ends_in_a_skip(
    run: Any,
    states: list[Any],
) -> None:
    """A page that lags behind a fresh upload never authorizes another one."""
    assert_that(run(PyPI(*states))).is_equal_to("false")


@pytest.mark.parametrize(
    ("states", "message"),
    [
        pytest.param([PARTIAL], "PyPI holds ['lintro-1.2.3.tar.gz']", id="partial"),
        pytest.param([({}, {})], "PyPI holds []", id="release-without-files"),
        pytest.param(
            [({**FILES, "lintro-1.2.3-cp314-x-y.whl": OTHER},) * 2],
            "lintro-1.2.3-cp314-x-y.whl",
            id="unexpected-file",
        ),
        pytest.param(
            [({**FILES, WHEEL: OTHER},) * 2],
            f"different bytes for {WHEEL}",
            id="different-digest",
        ),
        pytest.param([(None, FILES)], "InconsistentError", id="index-never-agrees"),
        pytest.param([(FILES, None)], "InconsistentError", id="page-never-agrees"),
        pytest.param(
            [PARTIAL, ABSENT],
            "does not consistently show the version as absent",
            id="seen-once-then-gone",
        ),
    ],
)
def test_anything_between_absent_and_complete_blocks(
    run: Any,
    states: list[Any],
    message: str,
) -> None:
    """Partial, unexpected, changed and contradictory releases need a human."""
    pypi = PyPI(*states)

    assert_that(run(pypi)).contains(message)
    assert_that(pypi.reads).is_less_than_or_equal_to(MODULE.MAX_READS)


@pytest.mark.parametrize("page", ["index", "release"])
@pytest.mark.parametrize(
    "answer",
    [
        pytest.param((404, "text/html", b"<h1>404</h1>"), id="html-404"),
        pytest.param((404, "application/json", b'{"error": 1}'), id="foreign-404"),
        pytest.param((302, "application/json", b"{}"), id="redirect"),
        pytest.param((503, "application/json", b"{}"), id="outage"),
        pytest.param((200, "text/html", b"{}"), id="wrong-type"),
        pytest.param((200, "application/json", b"[]"), id="not-an-object"),
        pytest.param((200, "application/json", b"{"), id="truncated"),
        pytest.param((200, "application/json", b"{}"), id="missing-fields"),
    ],
)
def test_an_unusable_answer_is_not_absence(
    run: Any,
    page: str,
    answer: tuple[int, str, bytes],
) -> None:
    """One unreadable page blocks even while the other one reports absence."""
    pypi = PyPI(ABSENT)
    pypi.override[page] = answer

    assert_that(run(pypi)).contains("PyPI is unreadable")
    assert_that(pypi.reads).is_equal_to(MODULE.MAX_READS)


@pytest.mark.parametrize(
    ("page", "change", "message"),
    [
        ("index", {"name": "other"}, "does not describe the project"),
        ("index", {"versions": []}, "does not describe the project"),
        ("release", {"info": {"name": "other", "version": "1.2.3"}}, "another release"),
        (
            "release",
            {"info": {"name": "lintro", "version": "1.2.4"}},
            "another release",
        ),
        (
            "release",
            {
                "urls": [
                    {"filename": WHEEL, "digests": {"sha256": OTHER}, "yanked": True},
                ],
            },
            "is yanked",
        ),
    ],
)
def test_answers_are_bound_to_the_project_and_version(
    run: Any,
    page: str,
    change: dict[str, Any],
    message: str,
) -> None:
    """A well-formed answer about something else does not count."""
    pypi = PyPI(COMPLETE)
    getattr(pypi, page).update(change)

    assert_that(run(pypi)).contains(message)


@pytest.mark.parametrize("change", [{"versions": "1.2.2"}, {"files": {}}])
def test_malformed_index_cannot_confirm_absence(
    run: Any,
    change: dict[str, Any],
) -> None:
    """Invalid collection fields must not be interpreted as empty lists."""
    pypi = PyPI(ABSENT)
    pypi.index.update(change)
    assert_that(run(pypi)).contains("does not describe the project")


@pytest.mark.parametrize("tag", ["", "v1.2", "v1.2.3+local", "v1.2.3\n", "v../1.2.3"])
def test_a_malformed_tag_blocks_before_any_request(run: Any, tag: str) -> None:
    """Only a plain release version may reach a PyPI URL."""
    pypi = PyPI(ABSENT)

    assert_that(run(pypi, tag=tag)).contains("RELEASE_TAG like v1.2.3")
    assert_that(pypi.reads).is_zero()


@pytest.mark.parametrize(
    ("extra", "removed"),
    [
        ("lintro-1.2.4.tar.gz", None),
        ("SHA256SUMS", None),
        (None, WHEEL),
        (None, SDIST),
    ],
)
def test_the_local_set_must_be_the_tagged_release(
    tmp_path: Path,
    extra: str | None,
    removed: str | None,
) -> None:
    """Foreign, stray or missing local files block."""
    for name in {*FILES, extra} - {removed, None}:
        (tmp_path / str(name)).touch()

    with pytest.raises(MODULE.BlockedError):
        MODULE.local_files(tmp_path, version="1.2.3")


def test_redirects_are_refused() -> None:
    """The real opener never follows a redirect to another host."""
    handler = MODULE._NoRedirect()

    assert_that(
        handler.redirect_request(None, None, 302, "", {}, "https://example.com/"),
    ).is_none()


def test_a_first_push_does_not_sleep_on_verified_absence(
    run: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both metadata sources agree and there is no earlier job to repeat."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    pypi = PyPI(ABSENT)

    assert_that(run(pypi)).is_equal_to("true")
    assert_that(pypi.slept).is_zero()


@pytest.mark.parametrize(
    ("conclusion", "expected"),
    [
        ("success", "a prior upload may have run"),
        ("failure", "a prior upload may have run"),
        ("cancelled", "a prior upload may have run"),
        ("skipped", "true"),
    ],
)
def test_rerun_checks_upload_history_when_both_pages_are_stale(
    run: Any,
    monkeypatch: pytest.MonkeyPatch,
    conclusion: str,
    expected: str,
) -> None:
    """A prior write is not disproved by two cached pages."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    job = {
        "id": 101,
        "name": "Upload to PyPI",
        "run_attempt": 1,
        "conclusion": "failure",
        "steps": [{"name": "Upload to PyPI", "conclusion": conclusion}],
    }
    original = MODULE.gh_json

    def history(endpoint: str, *_args: str, **kwargs: Any) -> Any:
        if "/jobs?" in endpoint:
            return [{"jobs": [job], "total_count": 1}]
        return original(endpoint, **kwargs)

    monkeypatch.setattr(MODULE, "gh_json", history)

    assert_that(run(PyPI(ABSENT))).contains(expected)
    assert_that(run(PyPI(COMPLETE))).is_equal_to("false")


def test_release_timeout_cannot_erase_index_evidence(
    run: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A later negative cache hit cannot erase a version seen in the index."""
    pypi = PyPI((FILES, None), ABSENT)
    original = pypi.open

    def flaky(request: Request, *, timeout: float) -> Any:
        if "/json" in request.full_url and pypi.reads == 1:
            raise TimeoutError
        return original(request, timeout=timeout)

    monkeypatch.setattr(pypi, "open", flaky)
    assert_that(run(pypi)).contains("does not consistently show")


@pytest.mark.parametrize("reason", [True, "", "withdrawn"])
def test_index_yank_vetoes_matching_release(run: Any, reason: bool | str) -> None:
    """The index may report a yank before the release endpoint does."""
    pypi = PyPI(COMPLETE)
    pypi.index["files"] = [
        {"filename": name, "hashes": {"sha256": digest}, "yanked": reason}
        for name, digest in FILES.items()
    ]
    assert_that(run(pypi)).contains("is yanked")


@pytest.mark.parametrize("other_tag", ["1.2.3", "v1.2.3"])
def test_another_run_already_confirmed_the_release(
    run: Any,
    monkeypatch: pytest.MonkeyPatch,
    other_tag: str,
) -> None:
    """A previous success with a skipped upload means the files existed."""
    original = MODULE.gh_json

    def history(endpoint: str, *args: str, **kwargs: Any) -> Any:
        if "/runs/41/jobs" in endpoint:
            job = {
                "id": 101,
                "name": "Upload to PyPI",
                "run_attempt": 1,
                "conclusion": "success",
                "steps": [{"name": "Upload to PyPI", "conclusion": "skipped"}],
            }
            return [{"jobs": [job], "total_count": 1}]
        result = original(endpoint, *args, **kwargs)
        if f"branch={other_tag}&" in endpoint:
            result["workflow_runs"].append({"id": 41, "head_branch": other_tag})
            result["total_count"] += 1
        return result

    monkeypatch.setattr(MODULE, "gh_json", history)
    assert_that(run(PyPI(ABSENT))).contains("a prior upload may have run")


@pytest.mark.parametrize(
    ("state", "expected"),
    [(COMPLETE, True), (PARTIAL, False), (ABSENT, False), ((FILES, None), False)],
)
def test_build_gate_requires_identical_verified_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    state: tuple[dict[str, str] | None, dict[str, str] | None],
    expected: bool,
) -> None:
    """Only the gate directory carries the already verified checksums file."""
    for name in (*FILES, "SHA256SUMS"):
        (tmp_path / name).write_bytes(name.encode())
    monkeypatch.setattr(MODULE, "_OPENER", PyPI(state))
    assert_that(MODULE.already_published(tmp_path, tag="v1.2.3")).is_equal_to(expected)


@pytest.mark.parametrize(
    ("conclusion", "step", "elapsed", "expected"),
    [
        ("cancelled", None, None, "true"),
        ("failure", "failure", 899, "retry after"),
        ("failure", "failure", 901, "true"),
        ("failure", None, 900, "retry after"),
        ("failure", None, 901, "true"),
        ("failure", "setup", 901, "true"),
        ("timed_out", "skipped", 30, "true"),
        ("timed_out", "cancelled", 901, "true"),
        ("failure", "success", 901, "a prior upload may have run"),
        ("success", "skipped", 901, "a prior upload may have run"),
        ("success", "success", 901, "a prior upload may have run"),
    ],
)
@pytest.mark.parametrize("earlier_run", [True, False], ids=["other-tag", "rerun"])
def test_retry_when_an_upload_never_started_or_failed_before_writing(
    run: Any,
    monkeypatch: pytest.MonkeyPatch,
    earlier_run: bool,
    conclusion: str,
    step: str | None,
    elapsed: int | None,
    expected: str,
) -> None:
    """Only a confirmed non-start or sustained absence after cache expiry can retry."""
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1" if earlier_run else "2")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    original = MODULE.gh_json
    steps = []
    if step == "setup":
        steps.append({"name": "Set up job", "conclusion": "failure"})
    elif step:
        steps.append({"name": "Upload to PyPI", "conclusion": step})
    job = {
        "id": 101,
        "name": "Upload to PyPI",
        "run_attempt": 1,
        "conclusion": conclusion,
        "runner_id": 0 if elapsed is None else 1,
        "steps": steps,
        "completed_at": "2026-01-01T00:00:00Z",
    }

    def history(endpoint: str, *_args: str, **kwargs: Any) -> Any:
        if "/jobs?" in endpoint:
            return [{"jobs": [job], "total_count": 1}]
        result = original(endpoint, **kwargs)
        if earlier_run and "branch=1.2.3&" in endpoint:
            result["workflow_runs"].append({"id": 41, "head_branch": "1.2.3"})
            result["total_count"] += 1
        return result

    monkeypatch.setattr(MODULE, "gh_json", history)
    monkeypatch.setattr(MODULE.time, "time", lambda: 1767225600 + (elapsed or 0))
    pypi = PyPI(ABSENT)
    assert_that(run(pypi)).contains(expected)
    if expected == "true":
        assert_that(pypi.reads).is_equal_to(MODULE.ABSENT_READS)
    assert_that(run(PyPI(PARTIAL))).contains("PyPI holds")


@pytest.mark.parametrize(
    ("change", "earlier", "expected"),
    [
        pytest.param({"runner_id": None}, None, "true", id="null"),
        pytest.param(
            {"runner_id": None, "runner_name": None, "completed_at": None},
            None,
            "true",
            id="unassigned-without-finish-time",
        ),
        pytest.param(
            {"runner_id": None, "runner_name": False},
            None,
            "retry after",
            id="invalid-runner-name",
        ),
        pytest.param({"runner_id": 0.0}, None, "retry after", id="float"),
        pytest.param({"runner_id": 0, "runner_name": ""}, None, "true", id="zero"),
        pytest.param({}, None, "retry after", id="absent"),
        pytest.param({"runner_id": False}, None, "retry after", id="false"),
        pytest.param({"runner_id": "0"}, None, "retry after", id="string"),
        pytest.param({"runner_id": 7}, None, "retry after", id="assigned"),
        pytest.param(
            {"runner_id": None, "runner_name": "runner-7"},
            None,
            "retry after",
            id="null-with-runner-name",
        ),
        pytest.param(
            {"runner_id": None, "steps": None},
            None,
            "unreadable PyPI job history",
            id="null-with-malformed-steps",
        ),
        pytest.param(
            {
                "runner_id": None,
                "steps": [{"name": "Upload to PyPI", "conclusion": "cancelled"}],
            },
            None,
            "retry after",
            id="null-with-interrupted-upload",
        ),
        pytest.param(
            {
                "runner_id": None,
                "steps": [{"name": "Upload to PyPI", "conclusion": "success"}],
            },
            None,
            "a prior upload may have run",
            id="null-with-finished-upload",
        ),
        pytest.param(
            {"runner_id": None, "conclusion": None},
            None,
            "a prior upload may have run",
            id="null-with-unknown-outcome",
        ),
        pytest.param(
            {"runner_id": None},
            "success",
            "a prior upload may have run",
            id="null-after-success",
        ),
    ],
)
def test_only_an_unassigned_job_skips_the_cache_wait(
    run: Any,
    monkeypatch: pytest.MonkeyPatch,
    change: dict[str, Any],
    earlier: str | None,
    expected: str,
) -> None:
    """A null or zero runner proves a non-start only if nothing contradicts it."""
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "3")
    original = MODULE.gh_json
    job = {
        "id": 101,
        "name": "Upload to PyPI",
        "run_attempt": 2,
        "conclusion": "cancelled",
        "steps": [],
        "completed_at": "2026-01-01T00:00:00Z",
    }
    jobs = [{**job, **change}]
    if earlier:
        jobs.append(
            {**job, "id": 102, "run_attempt": 1, "conclusion": earlier, "runner_id": 7},
        )

    def history(endpoint: str, *_args: str, **kwargs: Any) -> Any:
        if "/jobs?" in endpoint:
            return [{"jobs": jobs, "total_count": len(jobs)}]
        return original(endpoint, **kwargs)

    monkeypatch.setattr(MODULE, "gh_json", history)
    # Thirty seconds after completion, well inside the cache window.
    monkeypatch.setattr(MODULE.time, "time", lambda: 1767225630)
    pypi = PyPI(ABSENT)
    assert_that(run(pypi)).contains(expected)
    if expected == "true":
        assert_that(pypi.reads).is_equal_to(MODULE.ABSENT_READS)


@pytest.mark.parametrize(
    ("status", "conclusion", "count", "attempt", "expected"),
    [
        ("completed", "cancelled", 0, 1, "true"),
        ("completed", "startup_failure", 0, 1, "true"),
        ("completed", "cancelled", 1, 1, "incomplete PyPI job history"),
        ("completed", "success", 0, 1, "incomplete PyPI job history"),
        ("completed", "cancelled", 0, 2, "true"),
        ("completed", "startup_failure", 0, 2, "true"),
        ("in_progress", None, 0, 1, "incomplete PyPI job history"),
    ],
)
def test_empty_job_history_requires_confirmed_non_start(
    run: Any,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    conclusion: str | None,
    count: int,
    attempt: int,
    expected: str,
) -> None:
    """A complete history with no jobs rules out an upload on any attempt."""
    original = MODULE.gh_json

    def history(endpoint: str, *args: str, **kwargs: Any) -> Any:
        if "/runs/41/jobs" in endpoint:
            return [{"jobs": [], "total_count": count}]
        result = original(endpoint, *args, **kwargs)
        if "branch=v1.2.3&" in endpoint:
            result["workflow_runs"].append(
                {
                    "id": 41,
                    "head_branch": "v1.2.3",
                    "status": status,
                    "conclusion": conclusion,
                    "run_attempt": attempt,
                },
            )
            result["total_count"] += 1
        return result

    monkeypatch.setattr(MODULE, "gh_json", history)
    pypi = PyPI(ABSENT)
    assert_that(run(pypi)).contains(expected)
    if expected == "true":
        assert_that(pypi.reads).is_equal_to(MODULE.ABSENT_READS)


@pytest.mark.parametrize(
    ("prior", "count", "expected"),
    [
        pytest.param(None, 1, "true", id="no-earlier-jobs"),
        pytest.param(None, 2, "incomplete PyPI job history", id="truncated"),
        pytest.param("Build", 2, "incomplete PyPI job history", id="missing-upload"),
        pytest.param("Upload to PyPI", 2, "a prior upload may have run", id="success"),
    ],
)
def test_rerun_after_a_jobless_attempt(
    run: Any,
    monkeypatch: pytest.MonkeyPatch,
    prior: str | None,
    count: int,
    expected: str,
) -> None:
    """An empty attempt must neither hide an older upload nor block a first one."""
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "3")
    original = MODULE.gh_json

    def history(endpoint: str, *args: str, **kwargs: Any) -> Any:
        if "/runs/42/jobs" not in endpoint:
            return original(endpoint, **kwargs)
        assert_that(endpoint).contains("filter=all")
        assert_that(args).contains("--paginate", "--slurp")
        jobs = [{"id": 101, "name": "Upload to PyPI", "run_attempt": 3}]
        if prior:
            jobs.append(
                {"id": 102, "name": prior, "run_attempt": 1, "conclusion": "success"},
            )
        return [{"jobs": jobs, "total_count": count}]

    monkeypatch.setattr(MODULE, "gh_json", history)
    pypi = PyPI(ABSENT)
    assert_that(run(pypi)).contains(expected)
    if expected == "true":
        assert_that(pypi.reads).is_equal_to(MODULE.ABSENT_READS)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("complete", "true"),
        ("success", "a prior upload may have run"),
        ("overlap", "incomplete PyPI job history"),
        ("changed-total", "incomplete PyPI job history"),
        ("empty-page", "incomplete PyPI job history"),
        ("missing-id", "incomplete PyPI job history"),
        ("boolean-id", "incomplete PyPI job history"),
    ],
)
def test_rerun_checks_every_job_page_before_trusting_absence(
    run: Any,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    expected: str,
) -> None:
    """Two attempts can span 112 jobs, with the prior upload on page two."""
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    original = MODULE.gh_json
    jobs: list[dict[str, Any]] = [
        {"id": index + 10, "name": "Build", "run_attempt": 2 if index < 56 else 1}
        for index in range(112)
    ]
    jobs[51].update(name="Upload to PyPI", conclusion=None)
    jobs[107].update(name="Upload to PyPI", conclusion="skipped")
    pages = [
        {"total_count": 112, "jobs": jobs[:100]},
        {"total_count": 112, "jobs": jobs[100:]},
    ]
    if change == "success":
        jobs[107]["conclusion"] = "success"
    elif change == "overlap":
        jobs[100]["id"] = jobs[99]["id"]
    elif change == "changed-total":
        pages[1]["total_count"] = 113
    elif change == "empty-page":
        pages.append({"total_count": 112, "jobs": []})
    elif change == "missing-id":
        del jobs[100]["id"]
    elif change == "boolean-id":
        jobs[100]["id"] = True

    def history(endpoint: str, *_args: str, **kwargs: Any) -> Any:
        if "/runs/42/jobs" in endpoint:
            return pages
        return original(endpoint, **kwargs)

    monkeypatch.setattr(MODULE, "gh_json", history)
    assert_that(run(PyPI(ABSENT))).contains(expected)


def test_duplicate_publication_runs_cannot_hide_an_upload(
    run: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The current run twice cannot establish that no other run exists."""
    original = MODULE.gh_json

    def history(endpoint: str, **kwargs: Any) -> Any:
        result = original(endpoint, **kwargs)
        if "branch=v1.2.3&" in endpoint:
            result["workflow_runs"] *= 2
            result["total_count"] = 2
        return result

    monkeypatch.setattr(MODULE, "gh_json", history)
    assert_that(run(PyPI(ABSENT))).contains("incomplete PyPI run history")
