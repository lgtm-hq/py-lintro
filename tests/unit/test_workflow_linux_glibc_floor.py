"""Workflow wiring contracts: the Linux binary's glibc floor (#3622)."""

from __future__ import annotations

from typing import Any

from assertpy import assert_that

from tests.unit.workflow_wiring_helpers import (
    _BUILD_BINARY_WORKFLOW,
    _REPO_ROOT,
    _REUSE_GUARD,
    _load_workflow,
    _normalize_github_expr,
)

_FLOOR_STEPS = ("Check glibc floor", "Smoke-test on glibc floor distro")


def _linux_steps() -> list[dict[str, Any]]:
    """Return the steps of the Linux binary job.

    Returns:
        The job's steps, in order.
    """
    workflow = _load_workflow(name=_BUILD_BINARY_WORKFLOW)
    steps: list[dict[str, Any]] = workflow["jobs"]["build-linux"]["steps"]
    return steps


def test_build_binaries_runs_on_no_ubuntu_24_04_runner() -> None:
    """The Linux legs moved to 26.04; the runner no longer sets the floor."""
    text = (_REPO_ROOT / ".github" / "workflows" / _BUILD_BINARY_WORKFLOW).read_text(
        encoding="utf-8",
    )
    workflow = _load_workflow(name=_BUILD_BINARY_WORKFLOW)
    runners = [
        entry["runner"]
        for entry in workflow["jobs"]["build-linux"]["strategy"]["matrix"]["include"]
    ]

    assert_that(text).does_not_contain("ubuntu-24.04")
    assert_that(runners).contains_only("ubuntu-26.04", "ubuntu-26.04-arm")


def test_linux_compile_runs_in_the_builder_container() -> None:
    """Only the compile moves into the container; no host sync remains.

    A host ``uv sync`` would create ``.venv`` inside the checkout that the
    builder mounts, and the container must never use a host-built environment.
    """
    steps = _linux_steps()
    build = next(step for step in steps if step.get("name") == "Build binary")
    host_runs = " ".join(str(step.get("run") or "") for step in steps)

    assert_that(build["run"]).contains("scripts/build/build_linux_in_manylinux.sh")
    assert_that(build["env"]["BUILD_ARCH"]).is_equal_to("${{ matrix.arch }}")
    assert_that(host_runs).does_not_contain("uv sync")
    assert_that(host_runs).does_not_contain("uv run")
    # A `container:` job would move harden-runner, the memory sampler and the
    # attestation into the builder image too.
    job = _load_workflow(name=_BUILD_BINARY_WORKFLOW)["jobs"]["build-linux"]
    assert_that(job).does_not_contain_key("container")


def test_glibc_floor_steps_run_on_every_attempt_before_attestation() -> None:
    """The floor gate and floor smoke check fresh and reused binaries alike.

    They sit after ``Finalize binary`` (so they see the shipped file, which a
    reused asset is placed at too) and before the attestation and the
    same-run checksum, so the reuse invariant still covers them.
    """
    steps = _linux_steps()
    names = [step.get("name") for step in steps]
    by_name = {step.get("name"): step for step in steps}

    for step_name in _FLOOR_STEPS:
        step = by_name[step_name]
        assert_that(step.get("if")).described_as(step_name).is_none()
        assert_that(step["run"]).described_as(step_name).contains(
            '"dist/nuitka/lintro-linux-$BUILD_ARCH"',
        )
        assert_that(names.index(step_name)).described_as(step_name).is_greater_than(
            names.index("Finalize binary"),
        )
        assert_that(names.index(step_name)).described_as(step_name).is_less_than(
            names.index("Attest build provenance"),
        )
    assert_that(by_name["Check glibc floor"]["run"]).contains(
        "scripts/build/glibc_floor.py check",
    )
    assert_that(by_name["Smoke-test on glibc floor distro"]["run"]).contains(
        "scripts/build/smoke_floor_distro.sh",
    )
    assert_that(_normalize_github_expr(by_name["Finalize binary"]["if"])).is_equal_to(
        _REUSE_GUARD,
    )


def test_linux_allowlist_covers_the_container_registries() -> None:
    """harden-runner keeps its audit policy and lists the image registries."""
    harden = next(
        step
        for step in _linux_steps()
        if str(step.get("uses", "")).startswith("step-security/harden-runner@")
    )
    endpoints = str(harden["with"]["allowed-endpoints"]).split()

    assert_that(harden["with"]["egress-policy"]).is_equal_to("audit")
    assert_that(endpoints).contains(
        "quay.io:443",
        "cdn01.quay.io:443",
        "registry-1.docker.io:443",
        "auth.docker.io:443",
        "production.cloudflare.docker.com:443",
    )


def test_floor_scripts_are_executable() -> None:
    """Every script the Linux job calls for #3622 exists and is executable."""
    for name in (
        "glibc_floor.py",
        "build_linux_in_manylinux.sh",
        "manylinux_build.sh",
        "smoke_floor_distro.sh",
        "floor_distro_lintro.sh",
    ):
        script = _REPO_ROOT / "scripts" / "build" / name
        assert_that(script.is_file()).described_as(name).is_true()
        assert_that(script.stat().st_mode & 0o111).described_as(name).is_not_zero()
