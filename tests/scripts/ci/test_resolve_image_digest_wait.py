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

from lintro_build.versions.generate import REQUIREMENTS_PYPI_SOURCES
from lintro_build.versions.paths import GeneratorPaths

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
# The script's default GUARD_PATHS, which a test reaches by passing an empty
# GUARD_PATHS.
DEFAULT_GUARD = (
    "lintro/_tool_versions.py",
    "lintro/_tool_packages.py",
    "lintro/tools/manifest.src.json",
    "pyproject.toml",
    "uv.lock",
    "package.json",
    "bun.lock",
    "requirements-semgrep.txt",
    "Dockerfile",
    "scripts/utils/install-tools.sh",
    "scripts/utils/install-semgrep.sh",
    "scripts/utils/utils.sh",
    "scripts/ci/generate-tool-versions.py",
    "scripts/ci/generate-builtin-tool-index.py",
    "lintro_build/",
)
# The script's default REQUIRED_GUARD_PATHS.
DEFAULT_REQUIRED = (
    "lintro/_tool_versions.py",
    "lintro/tools/manifest.src.json",
    "lintro_build/versions/",
)
# Files a commit holds under the guarded lintro_build/ directory. The tree
# listing names files only, so a directory is guarded through these.
BUILD_FILES = (
    "lintro_build/__init__.py",
    "lintro_build/versions/generate.py",
    "lintro_build/versions/inputs.py",
)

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
# queries see (the last one repeats; the string "error" is a 500). ``blobs``
# maps a commit to its files (path -> blob sha) and answers the recursive
# git/trees listing the way ``--jq`` renders it; a commit missing from
# ``blobs`` is a 404 and the value "error" is a 500.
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
    current = runs[min(calls, len(runs) - 1)] if runs else []
    if current == "error":
        sys.stderr.write("gh: Server Error (HTTP 500)\n")
        sys.exit(1)
    for status in current:
        print(status)
    sys.exit(0)
ref = endpoint.split("/git/trees/", 1)[1].split("?", 1)[0]
files = state["blobs"].get(ref)
if files is None:
    sys.stderr.write("gh: Not Found (HTTP 404)\n")
    sys.exit(1)
if files == "error":
    sys.stderr.write("gh: Server Error (HTTP 500)\n")
    sys.exit(1)
for path, sha in files.items():
    print(f"{sha} {path}")
"""

# Records each poll; sleeps for real only when a test needs the wall-clock
# deadline to pass.
_SLEEP_STUB = """#!/usr/bin/env bash
printf '%s\\n' "$1" >>"${STUB_STATE}.sleep"
if [[ -n "${STUB_REAL_SLEEP:-}" ]]; then sleep "$1"; fi
"""


@dataclass
class Registry:
    """Stubbed registry, GitHub API and clock for one resolver run.

    Attributes:
        tmp_path: Directory holding the stubs and their state.
        tags: Tag ref -> ``{"digest": ..., "after": n}``.
        labels: Digest -> OCI labels.
        runs: Successive docker-ci run status lists ("error" = 500).
        blobs: Commit -> path -> blob sha (absent = 404, "error" = 500).
    """

    tmp_path: Path
    tags: dict[str, dict[str, Any]] = field(default_factory=dict)
    labels: dict[str, dict[str, str]] = field(default_factory=dict)
    runs: list[list[str] | str] = field(default_factory=list)
    blobs: dict[str, dict[str, str] | str] = field(default_factory=dict)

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


def _same_manifest(world: Registry) -> dict[str, str]:
    guarded = [path for path in DEFAULT_GUARD if not path.endswith("/")]
    files = dict.fromkeys([*guarded, *BUILD_FILES], BLOB_A) | {"README.md": BLOB_B}
    head_files = dict(files)
    world.blobs[MAIN_BUILD] = dict(files)
    world.blobs[HEAD] = head_files
    return head_files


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


def test_an_api_error_mid_wait_keeps_waiting(world: Registry) -> None:
    """A transient Actions API error does not end the wait.

    Two failed status queries in a row stay under MAX_API_ERRORS, so the
    resolver keeps polling and takes the image docker-ci publishes next.

    Args:
        world: Stubbed registry with ``:main`` and ``:latest``.
    """
    # Long-tag lookups: initial miss, then polls 1-2 miss and poll 3 hits.
    world.image(f"sha-{HEAD}", HEAD_DIGEST, HEAD, after=3)
    world.runs = [["in_progress"], "error", "error", ["in_progress"]]

    result = world.run()

    assert_that(result.returncode).described_as(result.stderr).is_equal_to(0)
    assert_that(world.outputs()).contains_entry(
        {"source": "commit"},
        {"manifest-ref": HEAD},
    )
    assert_that(world.sleeps()).is_equal_to(3)


@pytest.mark.parametrize(
    ("runs", "expected_sleeps", "message"),
    [
        pytest.param(
            [["in_progress"], ["completed"]],
            1,
            "finished without publishing an image",
            id="run-fails-to-publish",
        ),
        pytest.param(
            [["in_progress"], "error"],
            3,
            "after 3 consecutive Actions API errors",
            id="api-keeps-failing",
        ),
        pytest.param([["completed"]], 0, "falling back to :main", id="no-run"),
    ],
)
def test_wait_ends_early_then_falls_back_to_main(
    world: Registry,
    runs: list[list[str] | str],
    expected_sleeps: int,
    message: str,
) -> None:
    """The wait ends when docker-ci can no longer help, then uses ``:main``.

    ``:latest`` only moves on releases; ``:main`` is the newest main build and
    the closest image to HEAD that exists. Each way out logs one accurate
    reason, never the timeout's.

    Args:
        world: Stubbed registry with ``:main`` and ``:latest``.
        runs: Successive docker-ci run statuses.
        expected_sleeps: Polls the resolver should spend before giving up.
        message: Warning that names why the wait ended.
    """
    world.runs = runs
    _same_manifest(world)

    result = world.run()

    assert_that(result.returncode).described_as(result.stderr).is_equal_to(0)
    assert_that(world.sleeps()).is_equal_to(expected_sleeps)
    assert_that(result.stdout).contains(message)
    assert_that(result.stdout).does_not_contain("still running after")
    assert_that(world.outputs()).contains_entry(
        {"image": f"{REPO}@{MAIN_DIGEST}"},
        {"source": "fallback"},
        {"tag": "main"},
        {"manifest-ref": MAIN_BUILD},
    )


def test_wait_stops_at_the_wall_clock_deadline(world: Registry) -> None:
    """A docker-ci run that never finishes holds the nightly only so long.

    The deadline is wall-clock time, so the polls themselves count against
    it, not just the sleeps between them.

    Args:
        world: Stubbed registry with ``:main`` and ``:latest``.
    """
    world.runs = [["in_progress"]]
    _same_manifest(world)

    result = world.run(
        WAIT_TIMEOUT_SECONDS="2",
        POLL_INTERVAL_SECONDS="1",
        STUB_REAL_SLEEP="1",
    )

    assert_that(result.returncode).described_as(result.stderr).is_equal_to(0)
    assert_that(world.sleeps()).is_between(1, 2)
    assert_that(result.stdout).contains("was still running after 2s")
    assert_that(world.outputs()).contains_entry(
        {"image": f"{REPO}@{MAIN_DIGEST}"},
        {"source": "fallback"},
        {"tag": "main"},
        {"manifest-ref": MAIN_BUILD},
    )


@pytest.mark.parametrize(
    "changed",
    [
        pytest.param("lintro/_tool_versions.py", id="tool-minimums"),
        # e1c1c140 itself: a lintro-tools digest bump in the Dockerfile with
        # no manifest change still gives the image different binaries.
        pytest.param("Dockerfile", id="tools-digest-only"),
    ],
)
def test_fallback_with_different_tools_fails_loudly(
    world: Registry,
    changed: str,
) -> None:
    """An older image is never paired with newer tools (#3821).

    dogfood-full lints HEAD and cannot check out manifest-ref, so when the
    newest image predates a change to the tools the night must fail as "no
    image matches", not as trufflehog being too old.

    Args:
        world: Stubbed registry with ``:main`` and ``:latest``.
        changed: The one guarded file that differs at HEAD.
    """
    _same_manifest(world)[changed] = BLOB_B

    result = world.run(GUARD_PATHS="")

    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stderr).contains(f"No image matches {HEAD}", changed)
    assert_that(result.stderr).does_not_contain("pyproject.toml")
    # One tree listing per commit; no file content is downloaded.
    assert_that(" ".join(world.gh_calls())).does_not_contain("/contents/")
    assert_that(world.outputs()).is_empty()
    assert_that(world.summary()).contains("No image matches")


@pytest.mark.parametrize(
    ("env", "trees", "message"),
    [
        pytest.param({}, "error", "Could not list the files", id="api-error"),
        # A wrong repository or a token without contents access: every path
        # would be "absent" at both commits, which must not read as equal.
        pytest.param({}, "missing", "Could not list the files", id="no-such-tree"),
        pytest.param(
            {},
            "no-manifest",
            "lintro/_tool_versions.py is missing",
            id="manifest-absent-at-both",
        ),
        pytest.param(
            {"GITHUB_REPOSITORY": ""},
            "same",
            "GITHUB_REPOSITORY is unset",
            id="no-repository",
        ),
    ],
)
def test_fallback_guard_fails_closed(
    world: Registry,
    env: dict[str, str],
    trees: str,
    message: str,
) -> None:
    """A fallback the resolver cannot prove equivalent is refused.

    Args:
        world: Stubbed registry with ``:main`` and ``:latest``.
        env: Environment overrides for the run.
        trees: How the API answers the two tree listings.
        message: Error text the refusal must carry.
    """
    files = _same_manifest(world)
    if trees == "error":
        world.blobs[HEAD] = "error"
    elif trees == "missing":
        world.blobs.clear()
    elif trees == "no-manifest":
        for ref in (HEAD, MAIN_BUILD):
            world.blobs[ref] = {"pyproject.toml": files["pyproject.toml"]}

    result = world.run(**env)

    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stderr).contains(message)
    assert_that(world.outputs()).is_empty()


def _script_default(variable: str) -> tuple[str, ...]:
    """Read a ``${VARIABLE:-default}`` path list out of the resolver script.

    Args:
        variable: Environment variable whose default to read.

    Returns:
        The default's whitespace-separated paths.
    """
    marker = f"${{{variable}:-"
    text = SCRIPT.read_text(encoding="utf-8")
    return tuple(text.split(marker, 1)[1].split("}", 1)[0].split())


def test_default_guard_covers_every_image_and_generator_input() -> None:
    """The default guard names every file the image's tool set comes from.

    The lists here mirror the script's, so each one is checked against the
    script itself, then against the two places new inputs appear: the paths
    the version generator reads and the files the Dockerfile copies in to
    install tools and regenerate the manifest (#3828).
    """
    guard = _script_default("GUARD_PATHS")
    required = _script_default("REQUIRED_GUARD_PATHS")
    assert_that(guard).is_equal_to(DEFAULT_GUARD)
    assert_that(required).is_equal_to(DEFAULT_REQUIRED)

    def guarded(path: str) -> bool:
        return any(
            path.startswith(entry) if entry.endswith("/") else path == entry
            for entry in guard
        )

    paths = GeneratorPaths.from_repo_root(ROOT)
    generator_inputs = [
        paths.seed_path,
        paths.tool_versions_path,
        paths.package_json_path,
        paths.pyproject_path,
        paths.manifest_src_path,
        *(ROOT / name for name in REQUIREMENTS_PYPI_SOURCES.values()),
        *(ROOT / "lintro_build").rglob("*.py"),
    ]
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    copied = [
        source
        for line in dockerfile.splitlines()
        if line.startswith("COPY ") and "--from" not in line
        for source in line.split()[1:-1]
        if source.startswith(("scripts/ci/", "scripts/utils/", "lintro_build"))
        or "/" not in source
    ]
    inputs = [path.relative_to(ROOT).as_posix() for path in generator_inputs]

    assert_that(copied).contains("scripts/utils/utils.sh", "lintro_build/")
    for path in [*inputs, *copied]:
        assert_that(guarded(path)).described_as(path).is_true()
    for path in required:
        assert_that(guarded(path)).described_as(path).is_true()


def _drift(files: dict[str, str], change: str, path: str) -> None:
    """Make ``path`` differ at HEAD: modified, added or removed.

    Args:
        files: HEAD's files, path -> blob sha.
        change: ``modified``, ``added`` or ``removed``.
        path: The file to change.
    """
    if change == "removed":
        del files[path]
    else:
        files[path] = BLOB_B


@pytest.mark.parametrize(
    ("change", "path", "reported"),
    [
        # A raised minimum lives in the manifest source alone: the rendered
        # manifest and _tool_versions.py need not move with it.
        pytest.param(
            "modified",
            "lintro/tools/manifest.src.json",
            "lintro/tools/manifest.src.json",
            id="minimum-only",
        ),
        pytest.param(
            "modified",
            "scripts/ci/generate-tool-versions.py",
            "scripts/ci/generate-tool-versions.py",
            id="versions-shim",
        ),
        pytest.param(
            "modified",
            "scripts/ci/generate-builtin-tool-index.py",
            "scripts/ci/generate-builtin-tool-index.py",
            id="builtin-index-shim",
        ),
        pytest.param(
            "modified",
            "scripts/utils/utils.sh",
            "scripts/utils/utils.sh",
            id="install-helpers",
        ),
        pytest.param(
            "modified",
            "lintro_build/versions/inputs.py",
            "lintro_build/",
            id="generator-file-modified",
        ),
        pytest.param(
            "added",
            "lintro_build/versions/sub/new_source.py",
            "lintro_build/",
            id="generator-file-added",
        ),
        pytest.param(
            "removed",
            "lintro_build/versions/inputs.py",
            "lintro_build/",
            id="generator-file-removed",
        ),
        pytest.param(
            "modified",
            "lintro_build/__init__.py",
            "lintro_build/",
            id="build-package-modified",
        ),
    ],
)
def test_fallback_with_a_drifted_manifest_input_fails_loudly(
    world: Registry,
    change: str,
    path: str,
    reported: str,
) -> None:
    """Drift in a manifest source or a generator refuses the fallback (#3828).

    The verify job regenerates the manifest at the image's build commit, so a
    change to its source, to the generators or to the install helpers gives
    the linted commit a tool set the fallback image was not built for, even
    while ``lintro/_tool_versions.py`` is identical at both commits.

    Args:
        world: Stubbed registry with ``:main`` and ``:latest``.
        change: How the file differs at HEAD.
        path: The file that differs.
        reported: The guarded path the refusal must name.
    """
    _drift(_same_manifest(world), change, path)

    result = world.run(GUARD_PATHS="")

    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stderr).contains(
        f"No image matches {HEAD}",
        f"differ between the two commits: {reported}\n",
    )
    assert_that(world.outputs()).is_empty()
    assert_that(world.summary()).contains("No image matches", f"`{reported}`")


def test_fallback_after_a_docs_only_commit_is_still_allowed(
    world: Registry,
) -> None:
    """A commit that touches no guarded path keeps its fallback image.

    Under the script's full default guard, docs added, changed and removed at
    HEAD must not cost the night its coverage.

    Args:
        world: Stubbed registry with ``:main`` and ``:latest``.
    """
    files = _same_manifest(world)
    files["README.md"] = BLOB_A
    files["docs/guide.md"] = BLOB_B
    world.blobs[MAIN_BUILD] = {**world.blobs[MAIN_BUILD], "docs/old.md": BLOB_B}  # type: ignore[dict-item]

    result = world.run(GUARD_PATHS="")

    assert_that(result.returncode).described_as(result.stderr).is_equal_to(0)
    assert_that(result.stderr).is_empty()
    assert_that(world.outputs()).contains_entry(
        {"image": f"{REPO}@{MAIN_DIGEST}"},
        {"source": "fallback"},
        {"manifest-ref": MAIN_BUILD},
    )


@pytest.mark.parametrize(
    "missing",
    [
        pytest.param("lintro/tools/manifest.src.json", id="manifest-source"),
        pytest.param("lintro_build/versions/", id="generator-directory"),
    ],
)
def test_fallback_without_a_required_input_at_both_commits_fails_closed(
    world: Registry,
    missing: str,
) -> None:
    """A required input absent at both commits is not "equal" (#3828).

    A tree with no manifest source, or with no file under the generator
    directory, is what a wrong or half-readable repository looks like.

    Args:
        world: Stubbed registry with ``:main`` and ``:latest``.
        missing: The required path neither commit holds.
    """
    files = {
        path: sha
        for path, sha in _same_manifest(world).items()
        if not path.startswith(missing)
    }
    world.blobs[HEAD] = dict(files)
    world.blobs[MAIN_BUILD] = dict(files)

    result = world.run(GUARD_PATHS="")

    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stderr).contains(f"{missing} is missing")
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
