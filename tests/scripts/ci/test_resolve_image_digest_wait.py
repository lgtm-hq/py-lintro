# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
"""Tests for the nightly image resolver's wait and fallback guard (#3821).

The nightly resolved its image at 08:39 while docker-ci for the same commit
was still running; it fell back to ``:latest`` (a release two days older) and
linted ``main`` with it, so a freshly raised trufflehog minimum failed as
"tool too old". These tests drive ``scripts/ci/resolve-image-digest.sh`` with
stubbed ``docker``, ``gh`` and ``sleep`` executables and check that the
resolver waits for the per-commit image, falls back to ``:main``, and refuses
a fallback image whose tool manifest differs from the linted commit's.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess  # nosec B404 - drives a repo shell script; shell=False
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "ci" / "resolve-image-digest.sh"

REPO = "ghcr.io/lgtm-hq/py-lintro"
HEAD = "e1c1c140bcf64a802c22bebd8dce22edb2bc3bb2"
MAIN_BUILD = "08df626f5aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
RELEASE = "a098414bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
HEAD_DIGEST = "sha256:" + "1" * 64
MAIN_DIGEST = "sha256:" + "2" * 64
LATEST_DIGEST = "sha256:" + "3" * 64
BLOB_A = "a" * 40
BLOB_B = "b" * 40
GUARD = "lintro/_tool_versions.py pyproject.toml"

# docker buildx imagetools stub. A tag in ``tags`` resolves once it has been
# looked up ``after`` times, which is how "docker-ci publishes mid-wait" is
# modelled; ``labels`` maps a digest to its OCI labels.
_DOCKER_STUB = r"""#!/usr/bin/env python3
import json, os, sys
state = json.loads(open(os.environ["STUB_STATE"]).read())
args = sys.argv[1:]
ref = next(a for a in args if "/" in a and not a.startswith("{{"))
if "{{json .}}" in args:
    digest = ref.split("@", 1)[1] if "@" in ref else ""
    labels = state["labels"].get(digest, {})
    print(json.dumps({"image": {"config": {"Labels": labels}}}))
    sys.exit(0)
counts_path = os.environ["STUB_STATE"] + ".docker"
counts = json.loads(open(counts_path).read()) if os.path.exists(counts_path) else {}
counts[ref] = counts.get(ref, 0) + 1
open(counts_path, "w").write(json.dumps(counts))
tag = state["tags"].get(ref)
if tag is None or counts[ref] <= tag.get("after", 0):
    sys.stderr.write(f"ERROR: {ref}: not found\n")
    sys.exit(1)
print(tag["digest"])
"""

# gh stub. ``runs`` is the sequence of docker-ci run statuses successive
# queries see (the last one repeats); ``blobs`` maps ref -> path -> blob sha,
# where a missing path is a 404 and the value "error" is a 500.
_GH_STUB = r"""#!/usr/bin/env python3
import json, os, sys
state = json.loads(open(os.environ["STUB_STATE"]).read())
args = sys.argv[1:]
with open(os.environ["STUB_STATE"] + ".gh", "a") as log:
    log.write(" ".join(args) + "\n")
endpoint = next(a for a in args if a.startswith("repos/"))
if endpoint.endswith("/runs"):
    calls_path = os.environ["STUB_STATE"] + ".runs"
    calls = int(open(calls_path).read()) if os.path.exists(calls_path) else 0
    open(calls_path, "w").write(str(calls + 1))
    runs = state["runs"]
    if runs:
        for status in runs[min(calls, len(runs) - 1)]:
            print(status)
    sys.exit(0)
path, _, ref = endpoint.split("/contents/", 1)[1].partition("?ref=")
blob = state["blobs"].get(ref, {}).get(path)
if blob is None:
    print('{"message":"Not Found","status":"404"}')
    sys.stderr.write("gh: Not Found (HTTP 404)\n")
    sys.exit(1)
if blob == "error":
    sys.stderr.write("gh: Server Error (HTTP 500)\n")
    sys.exit(1)
print(blob)
"""

_SLEEP_STUB = """#!/usr/bin/env bash
printf '%s\\n' "$1" >>"${STUB_STATE}.sleep"
"""


@dataclass
class Registry:
    """Stubbed registry, GitHub API and clock for one resolver run.

    Attributes:
        tmp_path: Directory holding the stubs and their state.
        tags: Tag ref -> ``{"digest": ..., "after": n}``.
        labels: Digest -> OCI labels.
        runs: Successive docker-ci run status lists.
        blobs: Git ref -> path -> blob sha (absent = 404, "error" = 500).
    """

    tmp_path: Path
    tags: dict[str, dict[str, Any]] = field(default_factory=dict)
    labels: dict[str, dict[str, str]] = field(default_factory=dict)
    runs: list[list[str]] = field(default_factory=list)
    blobs: dict[str, dict[str, str]] = field(default_factory=dict)

    def image(self, tag: str, digest: str, revision: str, *, after: int = 0) -> None:
        """Publish ``tag`` as ``digest`` built from ``revision``.

        Args:
            tag: Tag name under the py-lintro repository.
            digest: Manifest digest the tag resolves to.
            revision: Commit the image's revision label names.
            after: Lookups that miss before the tag appears.
        """
        self.tags[f"{REPO}:{tag}"] = {"digest": digest, "after": after}
        self.labels[digest] = {
            "org.opencontainers.image.version": tag,
            "org.opencontainers.image.revision": revision,
        }

    def _stub(self, name: str, body: str) -> Path:
        path = self.tmp_path / name
        path.write_text(body, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return path

    def run(self, **env: str) -> subprocess.CompletedProcess[str]:
        """Run the resolver against this stubbed world.

        Args:
            **env: Extra or overriding environment variables.

        Returns:
            The completed resolver process.
        """
        state = self.tmp_path / "state.json"
        state.write_text(
            json.dumps(
                {
                    "tags": self.tags,
                    "labels": self.labels,
                    "runs": self.runs,
                    "blobs": self.blobs,
                },
            ),
            encoding="utf-8",
        )
        base = {
            "PATH": os.environ["PATH"],
            "STUB_STATE": str(state),
            "COMMIT_SHA": HEAD,
            "GITHUB_REPOSITORY": "lgtm-hq/py-lintro",
            "GITHUB_OUTPUT": str(self.tmp_path / "outputs"),
            "GITHUB_STEP_SUMMARY": str(self.tmp_path / "summary"),
            "DOCKER_BIN": str(self._stub("docker", _DOCKER_STUB)),
            "GH_BIN": str(self._stub("gh", _GH_STUB)),
            "SLEEP_BIN": str(self._stub("sleep", _SLEEP_STUB)),
            "WAIT_TIMEOUT_SECONDS": "300",
            "POLL_INTERVAL_SECONDS": "60",
            "GUARD_PATHS": GUARD,
        }
        return subprocess.run(  # nosec B603 - fixed argv, shell=False
            [str(SCRIPT)],
            capture_output=True,
            text=True,
            env={**base, **env},
            timeout=60,
            check=False,
        )

    def outputs(self) -> dict[str, str]:
        """Parse the GITHUB_OUTPUT file the resolver wrote.

        Returns:
            Output name -> value.
        """
        path = self.tmp_path / "outputs"
        if not path.exists():
            return {}
        lines = path.read_text(encoding="utf-8").splitlines()
        return dict(line.split("=", 1) for line in lines)

    def sleeps(self) -> int:
        """Count the polls the resolver slept through.

        Returns:
            Number of sleep invocations.
        """
        path = self.tmp_path / "state.json.sleep"
        if not path.exists():
            return 0
        return len(path.read_text(encoding="utf-8").splitlines())

    def gh_calls(self) -> list[str]:
        """Return every gh invocation, one argv string per call.

        Returns:
            The gh call log.
        """
        path = self.tmp_path / "state.json.gh"
        if not path.exists():
            return []
        return path.read_text(encoding="utf-8").splitlines()

    def summary(self) -> str:
        """Return the job summary the resolver wrote.

        Returns:
            The summary text, empty when none was written.
        """
        path = self.tmp_path / "summary"
        return path.read_text(encoding="utf-8") if path.exists() else ""


@pytest.fixture
def world(tmp_path: Path) -> Registry:
    """Provide a stubbed world where ``:main`` and ``:latest`` both exist.

    ``:latest`` is the v0.190.0 release of the incident: present, older than
    ``:main``, and never the right answer for a nightly any more.

    Args:
        tmp_path: Per-test directory for stubs and state.

    Returns:
        The stubbed registry.
    """
    registry = Registry(tmp_path=tmp_path)
    registry.image("main", MAIN_DIGEST, MAIN_BUILD)
    registry.image("latest", LATEST_DIGEST, RELEASE)
    return registry


def _same_manifest(world: Registry) -> None:
    for ref in (HEAD, MAIN_BUILD):
        world.blobs[ref] = {
            "lintro/_tool_versions.py": BLOB_A,
            "pyproject.toml": BLOB_A,
        }


def test_per_commit_image_is_used_without_waiting(world: Registry) -> None:
    """HEAD's own image wins at once, even while a docker-ci run is open.

    The wait exists only for the image that is not there yet; a published one
    must not cost the nightly a single poll.

    Args:
        world: Stubbed registry with ``:main`` and ``:latest``.
    """
    world.image(f"sha-{HEAD}", HEAD_DIGEST, HEAD)
    world.runs = [["in_progress"]]

    result = world.run()

    assert_that(result.returncode).described_as(result.stderr).is_equal_to(0)
    assert_that(world.outputs()).contains_entry(
        {"image": f"{REPO}@{HEAD_DIGEST}"},
        {"source": "commit"},
        {"manifest-ref": HEAD},
    )
    assert_that(world.sleeps()).is_zero()
    assert_that(world.gh_calls()).is_empty()


def test_waits_for_the_per_commit_image_docker_ci_is_publishing(
    world: Registry,
) -> None:
    """A nightly that fires mid-docker-ci lints with HEAD's image (#3821).

    The incident's timeline: the image appeared twenty minutes after the
    resolver gave up. Here it appears on the third lookup while docker-ci
    reports the run in progress, and the resolver must take it instead of
    falling back.

    Args:
        world: Stubbed registry with ``:main`` and ``:latest``.
    """
    # Two lookups per round (long, then short tag); the long tag appears on
    # its third lookup, i.e. after two polls.
    world.image(f"sha-{HEAD}", HEAD_DIGEST, HEAD, after=2)
    world.runs = [["in_progress"]]

    result = world.run()

    assert_that(result.returncode).described_as(result.stderr).is_equal_to(0)
    assert_that(world.outputs()).contains_entry(
        {"image": f"{REPO}@{HEAD_DIGEST}"},
        {"source": "commit"},
        {"manifest-ref": HEAD},
    )
    assert_that(world.sleeps()).is_equal_to(2)
    # Only push runs promote a sha- tag; a PR run must never hold the wait.
    run_queries = [call for call in world.gh_calls() if "/runs" in call]
    assert_that(run_queries).is_not_empty()
    assert_that(run_queries[0]).contains(
        "repos/lgtm-hq/py-lintro/actions/workflows/docker-ci.yml/runs",
        f"head_sha={HEAD}",
        "event=push",
    )


@pytest.mark.parametrize(
    ("runs", "expected_sleeps"),
    [
        pytest.param([["in_progress"]], 5, id="run-never-finishes"),
        pytest.param([["in_progress"], ["completed"]], 1, id="run-fails-to-publish"),
        pytest.param([["completed"]], 0, id="no-run-in-flight"),
    ],
)
def test_wait_is_bounded_then_falls_back_to_main(
    world: Registry,
    runs: list[list[str]],
    expected_sleeps: int,
) -> None:
    """The wait ends on timeout or on docker-ci finishing, then uses ``:main``.

    ``:latest`` only moves on releases; ``:main`` is the newest main build and
    the closest image to HEAD that exists.

    Args:
        world: Stubbed registry with ``:main`` and ``:latest``.
        runs: Successive docker-ci run statuses.
        expected_sleeps: Polls the resolver should spend before giving up.
    """
    world.runs = runs
    _same_manifest(world)

    result = world.run()

    assert_that(result.returncode).described_as(result.stderr).is_equal_to(0)
    assert_that(world.sleeps()).is_equal_to(expected_sleeps)
    assert_that(world.outputs()).contains_entry(
        {"image": f"{REPO}@{MAIN_DIGEST}"},
        {"source": "fallback"},
        {"tag": "main"},
        {"manifest-ref": MAIN_BUILD},
    )


def test_fallback_with_a_different_tool_manifest_fails_loudly(
    world: Registry,
) -> None:
    """An older image is never paired with newer tool minimums (#3821).

    dogfood-full lints HEAD and cannot check out manifest-ref, so when the
    newest image predates a manifest change the night must fail as "no image
    matches", not as trufflehog being too old.

    Args:
        world: Stubbed registry with ``:main`` and ``:latest``.
    """
    _same_manifest(world)
    world.blobs[HEAD]["lintro/_tool_versions.py"] = BLOB_B

    result = world.run()

    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stderr).contains(
        f"No image matches {HEAD}",
        "lintro/_tool_versions.py",
    )
    assert_that(result.stderr).does_not_contain("pyproject.toml")
    assert_that(world.outputs()).is_empty()
    assert_that(world.summary()).contains("No image matches")


@pytest.mark.parametrize(
    ("env", "blob", "message"),
    [
        pytest.param({}, "error", "Could not read", id="api-error"),
        pytest.param(
            {"GITHUB_REPOSITORY": ""},
            BLOB_A,
            "GITHUB_REPOSITORY is unset",
            id="no-repository",
        ),
    ],
)
def test_fallback_guard_fails_closed(
    world: Registry,
    env: dict[str, str],
    blob: str,
    message: str,
) -> None:
    """A fallback the resolver cannot prove equivalent is refused.

    Args:
        world: Stubbed registry with ``:main`` and ``:latest``.
        env: Environment overrides for the run.
        blob: Blob the API reports for HEAD's pyproject.toml.
        message: Error text the refusal must carry.
    """
    _same_manifest(world)
    world.blobs[HEAD]["pyproject.toml"] = blob

    result = world.run(**env)

    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stderr).contains(message)
    assert_that(world.outputs()).is_empty()


def test_fallback_treats_a_file_absent_at_both_commits_as_equal(
    world: Registry,
) -> None:
    """A guarded path missing on both sides is not a difference.

    The generated-versions module stopped being committed (#2179); listing a
    path that exists at neither commit must not turn every fallback red.

    Args:
        world: Stubbed registry with ``:main`` and ``:latest``.
    """
    _same_manifest(world)

    result = world.run(GUARD_PATHS=f"{GUARD} lintro/_generated_versions.py")

    assert_that(result.returncode).described_as(result.stderr).is_equal_to(0)
    assert_that(world.outputs()).contains_entry(
        {"source": "fallback"},
        {"manifest-ref": MAIN_BUILD},
    )
