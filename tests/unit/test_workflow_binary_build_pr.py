"""Workflow wiring contracts: the pull-request binary build (#3071).

The release (``build-binaries.yml``) and pull requests
(``binary-build-pr.yml``) build the Linux binaries through the same shared
composite actions. These tests pin that both callers share those steps, that
the pull-request workflow stays read-only, and that the path list which
selects the build covers every script the build runs.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from assertpy import assert_that

from lintro_build.builtin_index import resolve_paths
from lintro_build.versions.paths import GeneratorPaths
from tests.module_helpers import load_fresh_module
from tests.unit.workflow_wiring_helpers import (
    _BINARY_PR_WORKFLOW,
    _BUILD_BINARY_WORKFLOW,
    _LOCAL_ACTION_PREFIX,
    _REPO_ROOT,
    _SHA_PIN_RE,
    _expand_steps,
    _load_workflow,
    _normalize_github_expr,
    _tools_dockerfile_uv_version,
)

_CLASSIFIER = _REPO_ROOT / "scripts" / "ci" / "binary-build-pr.py"

_SHARED_ACTION_DIR = ".github/actions/binary"

# The build phases #3071 moved into shared actions, as the callers name them.
_SHARED_PHASES = (
    "Set up build host",
    "Build binary",
    "Verify binary",
    "Smoke-test tool registry",
    "Finalize binary",
    "Generate builtin tool index",
    "Check glibc floor",
    "Smoke-test on glibc floor distro",
)

# Steps both Linux jobs run as plain script calls around the compile.
_SHARED_SCRIPT_STEPS = (
    "Start memory sampler",
    "Stop memory sampler",
    "Collect OOM evidence",
)

_SCRIPT_REF_RE = re.compile(r"scripts/[A-Za-z0-9_./-]+\.(?:sh|py)")
_SCRIPT_DIR_REF_RE = re.compile(r"\$\{?SCRIPT_DIR\}?/([A-Za-z0-9_./-]+\.(?:sh|py))")


@pytest.fixture
def classifier(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Load the classifier script as a module.

    Args:
        monkeypatch: Unregisters the module after the test.

    Returns:
        The loaded ``binary-build-pr.py``.
    """
    return load_fresh_module(
        monkeypatch,
        path=_CLASSIFIER,
        name="binary_build_pr_contract",
    )


def _job(workflow_name: str) -> dict[str, Any]:
    """Return the Linux build job of one caller.

    Args:
        workflow_name: ``build-binaries.yml`` or ``binary-build-pr.yml``.

    Returns:
        The ``build-linux`` job.
    """
    job: dict[str, Any] = _load_workflow(name=workflow_name)["jobs"]["build-linux"]
    return job


def _steps_by_name(workflow_name: str) -> dict[str, dict[str, Any]]:
    """Index the Linux build job's steps by name.

    Args:
        workflow_name: The caller under test.

    Returns:
        Step name to step.
    """
    return {str(step.get("name")): step for step in _job(workflow_name)["steps"]}


def _allowlist(job: dict[str, Any]) -> list[str]:
    """Return the harden-runner allowlist of a job.

    Args:
        job: A workflow job whose first step is harden-runner.

    Returns:
        The allowed endpoints, in order.
    """
    return str(job["steps"][0]["with"]["allowed-endpoints"]).split()


def _scripts_run_by(text: str, *, origin: Path | None) -> set[Path]:
    """Return the repository scripts a run line or script file refers to.

    Args:
        text: A ``run:`` line or a script's source.
        origin: The script the text comes from, for ``$SCRIPT_DIR`` paths.

    Returns:
        Existing script files, as absolute paths.
    """
    found = {_REPO_ROOT / match for match in _SCRIPT_REF_RE.findall(text)}
    if origin is not None:
        found |= {
            (origin.parent / match).resolve()
            for match in _SCRIPT_DIR_REF_RE.findall(text)
        }
    return {path for path in found if path.is_file()}


def _scripts_the_build_runs() -> set[Path]:
    """Follow every script both Linux jobs run, transitively.

    Returns:
        Every script a Linux build step runs, and every script those scripts
        call or source, as absolute paths.
    """
    pending: set[Path] = set()
    for workflow_name in (_BUILD_BINARY_WORKFLOW, _BINARY_PR_WORKFLOW):
        for step in _expand_steps(_job(workflow_name)["steps"]):
            pending |= _scripts_run_by(str(step.get("run") or ""), origin=None)
    seen: set[Path] = set()
    while pending:
        script = pending.pop()
        if script in seen:
            continue
        seen.add(script)
        pending |= _scripts_run_by(
            script.read_text(encoding="utf-8"),
            origin=script,
        )
    return seen


def test_both_callers_run_the_build_phases_through_the_shared_actions() -> None:
    """The release and the pull request share every build phase.

    Same action, same inputs, same step bound and the same order, so the
    pull request proves exactly what the release will run.
    """
    release = _steps_by_name(_BUILD_BINARY_WORKFLOW)
    pull_request = _steps_by_name(_BINARY_PR_WORKFLOW)

    for name in _SHARED_PHASES:
        uses = str(release[name].get("uses") or "")
        assert_that(uses).described_as(name).starts_with(
            f"./{_SHARED_ACTION_DIR}/",
        )
        for key in ("uses", "with", "timeout-minutes"):
            assert_that(pull_request[name].get(key)).described_as(
                f"{name}: {key}",
            ).is_equal_to(release[name].get(key))
    for name in _SHARED_SCRIPT_STEPS:
        for key in ("run", "if"):
            assert_that(pull_request[name].get(key)).described_as(
                f"{name}: {key}",
            ).is_equal_to(release[name].get(key))

    shared = (*_SHARED_PHASES, *_SHARED_SCRIPT_STEPS)
    release_order = [name for name in release if name in shared]
    pull_request_order = [name for name in pull_request if name in shared]
    assert_that(pull_request_order).is_equal_to(release_order)


def test_no_linux_job_calls_a_build_script_outside_the_shared_actions() -> None:
    """A phase script called inline would let the two callers drift apart."""
    phase_scripts = (
        "build_linux_in_manylinux.sh",
        "verify_built_binary.sh",
        "smoke-test-binary.py",
        "finalize_binary.sh",
        "generate-builtin-tool-index.py",
        "glibc_floor.py",
        "smoke_floor_distro.sh",
    )
    inline = [
        f"{workflow_name}:{step.get('name')}"
        for workflow_name in (_BUILD_BINARY_WORKFLOW, _BINARY_PR_WORKFLOW)
        for step in _job(workflow_name)["steps"]
        if any(script in str(step.get("run") or "") for script in phase_scripts)
    ]
    assert_that(inline).is_empty()


def test_shared_actions_are_composite_and_pin_their_actions() -> None:
    """Every shared action is used, runs bash and pins what it calls."""
    action_dirs = sorted(
        f"./{path.parent.relative_to(_REPO_ROOT)}"
        for path in (_REPO_ROOT / _SHARED_ACTION_DIR).glob("*/action.yml")
    )
    used = {
        str(step["uses"])
        for workflow_name in (_BUILD_BINARY_WORKFLOW, _BINARY_PR_WORKFLOW)
        for step in _job(workflow_name)["steps"]
        if str(step.get("uses", "")).startswith(_LOCAL_ACTION_PREFIX)
    }
    assert_that(used).is_equal_to(set(action_dirs))
    for action_dir in action_dirs:
        for step in _expand_steps([{"uses": action_dir}]):
            if "run" in step:
                assert_that(step.get("shell")).described_as(action_dir).is_equal_to(
                    "bash",
                )
                # Inputs reach the shell through env, never by expansion.
                assert_that(str(step["run"])).described_as(
                    action_dir,
                ).does_not_contain("${{")
            else:
                assert_that(
                    _SHA_PIN_RE.search(str(step["uses"])),
                ).described_as(action_dir).is_not_none()


def test_pull_request_workflow_is_read_only() -> None:
    """No write scope, no OIDC, no secrets, no attestation, no upload.

    That is what makes a fork pull request safe to build: the code under test
    never holds anything worth stealing and cannot publish anything.
    """
    workflow = _load_workflow(name=_BINARY_PR_WORKFLOW)
    source = (_REPO_ROOT / ".github" / "workflows" / _BINARY_PR_WORKFLOW).read_text(
        encoding="utf-8",
    )
    # Comments may explain what is absent; the YAML itself may not use it.
    text = "\n".join(
        line for line in source.splitlines() if not line.lstrip().startswith("#")
    )

    assert_that(set(workflow["on"])).is_equal_to({"pull_request"})
    assert_that(text).does_not_contain("pull_request_target")
    assert_that(text).does_not_contain("secrets.")
    assert_that(text).does_not_contain("id-token")
    assert_that(workflow["permissions"]).is_equal_to({})
    forbidden = ("attest", "upload-artifact", "upload_release_asset.sh")
    for job_id, job in workflow["jobs"].items():
        assert_that(job["permissions"]).described_as(job_id).is_equal_to(
            {"contents": "read"},
        )
        offending = [
            str(step.get("name"))
            for step in _expand_steps(job["steps"])
            if any(
                word in f"{step.get('uses') or ''} {step.get('run') or ''}"
                for word in forbidden
            )
        ]
        assert_that(offending).described_as(job_id).is_empty()


def test_pull_request_workflow_is_bounded_and_hardened() -> None:
    """Per-PR cancel-in-progress, timeouts, pins and the release allowlist."""
    workflow = _load_workflow(name=_BINARY_PR_WORKFLOW)
    assert_that(workflow["concurrency"]["cancel-in-progress"]).is_true()
    assert_that(workflow["concurrency"]["group"]).contains(
        "github.event.pull_request.number",
    )
    for job_id, job in workflow["jobs"].items():
        assert_that(job["timeout-minutes"]).described_as(job_id).is_instance_of(int)
        first = job["steps"][0]
        assert_that(str(first["uses"])).described_as(job_id).starts_with(
            "step-security/harden-runner@",
        )
        assert_that(first["with"]["egress-policy"]).described_as(job_id).is_equal_to(
            "audit",
        )
        unpinned = [
            str(step["uses"])
            for step in _expand_steps(job["steps"])
            if step.get("uses") and not _SHA_PIN_RE.search(str(step["uses"]))
        ]
        assert_that(unpinned).described_as(job_id).is_empty()

    # #3071 changes no allowlist: the build legs reach what the release
    # Linux legs reach, and the small jobs a subset of it.
    release_hosts = _allowlist(_job(_BUILD_BINARY_WORKFLOW))
    assert_that(_allowlist(_job(_BINARY_PR_WORKFLOW))).is_equal_to(release_hosts)
    for job_id in ("changes", "result"):
        assert_that(set(_allowlist(workflow["jobs"][job_id]))).described_as(
            job_id,
        ).is_subset_of(set(release_hosts))


def test_pull_request_build_runs_both_linux_legs_like_the_release() -> None:
    """Same runner labels, arches and job budget as the release legs."""
    release = _job(_BUILD_BINARY_WORKFLOW)
    pull_request = _job(_BINARY_PR_WORKFLOW)
    for key in ("strategy", "runs-on", "timeout-minutes"):
        assert_that(pull_request[key]).described_as(key).is_equal_to(release[key])


def test_relevance_is_decided_in_the_workflow_and_fails_open() -> None:
    """Every pull request triggers; only an explicit 'false' skips the build.

    The result job always runs and judges both upstream jobs, so a pull
    request outside the path list gets a passing check and a failed,
    cancelled or wrongly skipped build gets a failing one.
    """
    workflow = _load_workflow(name=_BINARY_PR_WORKFLOW)
    assert_that(workflow["on"]["pull_request"]).does_not_contain_key(
        "paths",
        "paths-ignore",
    )

    changes = workflow["jobs"]["changes"]
    classify = changes["steps"][-1]
    assert_that(classify["run"]).is_equal_to(
        "python3 scripts/ci/binary-build-pr.py classify",
    )
    assert_that(changes["outputs"]["build"]).is_equal_to(
        f"${{{{ steps.{classify['id']}.outputs.build }}}}",
    )

    build = workflow["jobs"]["build-linux"]
    assert_that(build["needs"]).is_equal_to(["changes"])
    assert_that(_normalize_github_expr(build["if"])).is_equal_to(
        "${{ !cancelled() && needs.changes.outputs.build != 'false' }}",
    )

    result = workflow["jobs"]["result"]
    assert_that(set(result["needs"])).is_equal_to({"changes", "build-linux"})
    assert_that(_normalize_github_expr(result["if"])).is_equal_to("${{ always() }}")
    judge = result["steps"][-1]
    assert_that(judge["run"]).is_equal_to(
        "python3 scripts/ci/binary-build-pr.py verdict",
    )
    assert_that(judge["env"]).is_equal_to(
        {
            "CHANGES_RESULT": "${{ needs.changes.result }}",
            "BUILD_DECISION": "${{ needs.changes.outputs.build }}",
            "BUILD_RESULT": "${{ needs.build-linux.result }}",
        },
    )
    # The result's name is the stable check; a matrix value would split it.
    assert_that(result["name"]).does_not_contain("${{")


def test_pull_request_uv_pin_tracks_the_release_and_renovate() -> None:
    """The PR workflow's uv pin equals the release's and Renovate manages it."""
    pinned = _load_workflow(name=_BINARY_PR_WORKFLOW)["env"]["UV_VERSION"]
    assert_that(pinned).is_equal_to(
        _load_workflow(name=_BUILD_BINARY_WORKFLOW)["env"]["UV_VERSION"],
    )
    assert_that(pinned).is_equal_to(_tools_dockerfile_uv_version())
    renovate = (_REPO_ROOT / "renovate.json").read_text(encoding="utf-8")
    assert_that(renovate).contains(f'".github/workflows/{_BINARY_PR_WORKFLOW}"')


def test_path_list_covers_every_script_the_build_runs(
    classifier: ModuleType,
) -> None:
    """A script the build starts running must select the build when changed.

    Follows every script the two Linux jobs run, and every script those call
    or source, so a new helper cannot slip past the list.

    Args:
        classifier: The loaded classifier script.
    """
    relative = sorted(
        str(path.relative_to(_REPO_ROOT)) for path in _scripts_the_build_runs()
    )

    # The walk must actually reach the build, not pass on an empty set.
    assert_that(relative).contains(
        "scripts/build/build_linux_in_manylinux.sh",
        "scripts/build/manylinux_build.sh",
        "scripts/build/build_linux.py",
        "scripts/utils/utils.sh",
        "scripts/ci/smoke-test-binary.py",
        "scripts/ci/generate-tool-versions.py",
        "scripts/ci/memory-sampler.sh",
    )
    uncovered = [path for path in relative if not classifier.is_build_path(path)]
    assert_that(uncovered).is_empty()


def test_path_list_covers_the_workflows_actions_and_build_inputs(
    classifier: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The callers, the shared actions and the files the build reads select it.

    Args:
        classifier: The loaded classifier script.
        monkeypatch: Unregisters the build driver module after the test.
    """
    build_linux = load_fresh_module(
        monkeypatch,
        path=_REPO_ROOT / "scripts" / "build" / "build_linux.py",
        name="build_linux_path_list_contract",
    )
    generator = GeneratorPaths.from_repo_root(_REPO_ROOT)
    inputs = [
        generator.seed_path,
        generator.tool_versions_path,
        generator.package_json_path,
        generator.pyproject_path,
        generator.manifest_src_path,
        generator.manifest_path,
        generator.generated_path,
        resolve_paths(_REPO_ROOT)[1],
        *(
            _REPO_ROOT / entry.split("=")[0] / "any-file"
            for entry in build_linux.INCLUDE_DATA_DIRS
        ),
        *(_REPO_ROOT / entry.split("=")[0] for entry in build_linux.INCLUDE_DATA_FILES),
        *(_REPO_ROOT / _SHARED_ACTION_DIR).glob("*/action.yml"),
    ]
    expected = [str(path.relative_to(_REPO_ROOT)) for path in inputs]
    expected += [
        f".github/workflows/{_BUILD_BINARY_WORKFLOW}",
        f".github/workflows/{_BINARY_PR_WORKFLOW}",
        ".github/workflows/publish-pypi-on-tag.yml",
        "scripts/ci/binary-build-pr.py",
        "uv.lock",
        "MANIFEST.in",
        "lintro/__main__.py",
    ]

    uncovered = [path for path in expected if not classifier.is_build_path(path)]
    assert_that(uncovered).is_empty()
    # General lintro/** stays out (#3071): it would match almost every PR.
    assert_that(classifier.is_build_path("lintro/cli.py")).is_false()
    assert_that(classifier.BUILD_PATHS).does_not_contain("lintro/")
