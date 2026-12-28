"""Workflow wiring contracts: green CI before direct publication (#3907)."""

from __future__ import annotations

import os

import pytest
from assertpy import assert_that

from tests.module_helpers import load_fresh_module
from tests.unit.workflow_wiring_helpers import (
    _BUILD_STAGE_JOBS,
    _REPO_ROOT,
    _job_ancestors,
    _job_steps,
    _load_workflow,
)

_GATE_SCRIPT = "scripts/ci/release-gate/require_ci_green.py"
_TAG_PIPELINE = "publish-pypi-on-tag.yml"


def test_gate_names_real_main_push_workflows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The gate reads the two CI files, and neither waits on the publisher."""
    module = load_fresh_module(
        monkeypatch,
        path=_REPO_ROOT / _GATE_SCRIPT,
        name="require_ci_green_wiring",
    )
    assert_that(module.REQUIRED_WORKFLOWS).is_equal_to(
        {
            "CI - Tests": ".github/workflows/test-ci.yml",
            "CI - Docker": ".github/workflows/docker-ci.yml",
        },
    )
    assert_that(os.access(_REPO_ROOT / _GATE_SCRIPT, os.X_OK)).is_true()
    for name, path in module.REQUIRED_WORKFLOWS.items():
        workflow = _load_workflow(name=path.rsplit("/", 1)[1])
        assert_that(workflow["name"]).is_equal_to(name)
        assert_that(workflow["on"]["push"]["branches"]).is_equal_to(["main"])
        assert_that(workflow["on"]).does_not_contain_key("workflow_run")


@pytest.mark.parametrize(
    ("workflow_name", "job_id", "marker"),
    [
        (_TAG_PIPELINE, "release-gate", "actions/upload-artifact@"),
        (_TAG_PIPELINE, "pypi-upload", "pypa/gh-action-pypi-publish@"),
    ],
)
def test_ci_is_read_right_before_the_irreversible_step(
    workflow_name: str,
    job_id: str,
    marker: str,
) -> None:
    """The gate directly precedes the first write and cannot be skipped alone."""
    workflow = _load_workflow(name=workflow_name)
    job = workflow["jobs"][job_id]
    steps = _job_steps(workflow, job=job_id)
    write = next(
        index
        for index, step in enumerate(steps)
        if marker in f"{step.get('uses', '')} {step.get('run', '')}"
    )
    gate = steps[write - 1]

    assert_that(str(gate.get("run"))).contains(_GATE_SCRIPT)
    assert_that(gate).does_not_contain_key("continue-on-error")
    if job_id == "pypi-upload":
        assert_that(gate["env"]["PYPI_UPLOAD"]).is_equal_to(
            "${{ steps.preflight.outputs.upload }}",
        )
        assert_that(gate).does_not_contain_key("if")
    else:
        assert_that(gate.get("if")).is_equal_to(steps[write].get("if"))
    assert_that(gate["env"]["GH_TOKEN"]).is_equal_to("${{ secrets.GITHUB_TOKEN }}")
    assert_that({**job.get("env", {}), **gate["env"]}).contains_key("RELEASE_TAG")
    assert_that(job["permissions"]["actions"]).is_equal_to("read")


def test_ci_wait_overlaps_the_builds_and_fits_the_job_timeout() -> None:
    """Builds start without waiting for CI; only the gate waits, within bounds."""
    publish = _load_workflow(name=_TAG_PIPELINE)
    waits = {
        job_id: step
        for job_id, job in publish["jobs"].items()
        for step in job.get("steps") or []
        if "--wait-minutes" in str(step.get("run"))
    }
    assert_that(list(waits)).is_equal_to(["release-gate"])
    gate = waits["release-gate"]
    wait_minutes = int(str(gate["run"]).rsplit(" ", 1)[1])
    # Reserve five minutes for PyPI and tag verification after the wait,
    # and keep the original 15-minute artifact budget outside that step.
    assert_that(gate["timeout-minutes"]).is_greater_than_or_equal_to(wait_minutes + 5)
    job_timeout = publish["jobs"]["release-gate"]["timeout-minutes"]
    assert_that(job_timeout).is_greater_than_or_equal_to(gate["timeout-minutes"] + 15)
    for job_id in _BUILD_STAGE_JOBS:
        assert_that(
            _job_ancestors(publish, job_id=job_id) & {"release-gate"},
        ).described_as(job_id).is_empty()
