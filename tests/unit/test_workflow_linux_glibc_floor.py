"""Workflow wiring contracts: the Linux binary's glibc floor (#3622)."""

from __future__ import annotations

import re
from typing import Any

from assertpy import assert_that

from lintro_build.builtin_index import resolve_paths
from tests.unit.workflow_wiring_helpers import (
    _BUILD_BINARY_WORKFLOW,
    _REPO_ROOT,
    _REUSE_GUARD,
    _expand_step,
    _expand_steps,
    _load_workflow,
    _normalize_github_expr,
)

_FLOOR_STEPS = ("Check glibc floor", "Smoke-test on glibc floor distro")

# The finalized binary both floor steps check, as the caller passes it.
_FINALIZED_BINARY = "dist/nuitka/lintro-linux-${{ matrix.arch }}"


def _effective(step: dict[str, Any]) -> dict[str, Any]:
    """Return the single step a workflow step runs, inlining a local action.

    #3071 moved the Linux build phases into shared composite actions, each of
    which runs one script, so the script and its env now live there.

    Args:
        step: One step of the Linux binary job.

    Returns:
        The one effective step, with the caller's inputs substituted.
    """
    expanded = _expand_step(step)
    assert_that(expanded).described_as(str(step.get("name"))).is_length(1)
    return expanded[0]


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
    build = _effective(
        next(step for step in steps if step.get("name") == "Build binary"),
    )
    host_runs = " ".join(str(step.get("run") or "") for step in _expand_steps(steps))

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
        effective = _effective(step)
        assert_that(effective["env"]["BINARY"]).described_as(step_name).is_equal_to(
            _FINALIZED_BINARY,
        )
        assert_that(effective["run"]).described_as(step_name).contains('"$BINARY"')
        assert_that(names.index(step_name)).described_as(step_name).is_greater_than(
            names.index("Finalize binary"),
        )
        assert_that(names.index(step_name)).described_as(step_name).is_less_than(
            names.index("Attest build provenance"),
        )
    assert_that(_effective(by_name["Check glibc floor"])["run"]).contains(
        "scripts/build/glibc_floor.py check",
    )
    assert_that(
        _effective(by_name["Smoke-test on glibc floor distro"])["run"],
    ).contains("scripts/build/smoke_floor_distro.sh")
    assert_that(_normalize_github_expr(by_name["Finalize binary"]["if"])).is_equal_to(
        _REUSE_GUARD,
    )


def test_linux_allowlist_covers_the_container_registries() -> None:
    """harden-runner keeps its audit policy and lists the image registry.

    Both images (builder and floor distro) come from quay.io, whose blob
    pulls redirect to its CDN hosts, so no Docker Hub host is listed.
    """
    harden = next(
        step
        for step in _linux_steps()
        if str(step.get("uses", "")).startswith("step-security/harden-runner@")
    )
    endpoints = str(harden["with"]["allowed-endpoints"]).split()

    assert_that(harden["with"]["egress-policy"]).is_equal_to("audit")
    assert_that(endpoints).contains(
        "quay.io:443",
        "cdn.quay.io:443",
        "cdn01.quay.io:443",
        "cdn02.quay.io:443",
        "cdn03.quay.io:443",
    )
    assert_that([e for e in endpoints if "docker" in e]).is_empty()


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


def test_floor_steps_do_not_depend_on_the_build_step() -> None:
    """A rerun that reuses the release asset can still run both floor steps.

    On reuse ``Build binary`` (the only ``uv sync``, inside the container) is
    skipped, so nothing it writes may be needed by the floor steps. The floor
    smoke reads the gitignored ``_builtin_index.py``; an ungated host step
    must generate it before both floor steps on every attempt.
    """
    steps = _linux_steps()
    names = [step.get("name") for step in steps]
    by_name = {step.get("name"): step for step in steps}
    generate = by_name["Generate builtin tool index"]

    assert_that(generate.get("if")).is_none()
    assert_that(_effective(generate)["run"]).is_equal_to(
        "python3 scripts/ci/generate-builtin-tool-index.py",
    )
    for step_name in _FLOOR_STEPS:
        step = by_name[step_name]
        assert_that(step.get("if")).described_as(step_name).is_none()
        assert_that(str(step)).described_as(step_name).does_not_contain("steps.")
        assert_that(names.index("Generate builtin tool index")).is_less_than(
            names.index(step_name),
        )
    # Every step before the floor steps that a reuse attempt skips is one
    # that only makes sense after a fresh compile.
    first_floor_step = min(names.index(name) for name in _FLOOR_STEPS)
    skipped_on_reuse = {
        str(step.get("name"))
        for step in steps[:first_floor_step]
        if _normalize_github_expr(str(step.get("if", ""))) == _REUSE_GUARD
    }
    assert_that(skipped_on_reuse).is_equal_to(
        {
            "Build binary",
            "Verify binary",
            "Smoke-test tool registry",
            "Finalize binary",
        },
    )


def test_generated_index_is_the_one_the_floor_smoke_reads() -> None:
    """The host step writes the file the floor smoke's driver parses."""
    generator = (
        _REPO_ROOT / "scripts" / "ci" / "generate-builtin-tool-index.py"
    ).read_text(
        encoding="utf-8",
    )
    smoke = (_REPO_ROOT / "scripts" / "build" / "smoke_floor_distro.sh").read_text(
        encoding="utf-8",
    )
    driver = (_REPO_ROOT / "scripts" / "ci" / "smoke-test-binary.py").read_text(
        encoding="utf-8",
    )

    assert_that(generator).contains("resolve_paths(REPO_ROOT)")
    assert_that(resolve_paths(_REPO_ROOT)[1]).is_equal_to(
        _REPO_ROOT / "lintro" / "plugins" / "_builtin_index.py",
    )
    assert_that(smoke).contains("scripts/ci/smoke-test-binary.py")
    assert_that(driver).contains(
        'REPO_ROOT / "lintro" / "plugins" / "_builtin_index.py"',
    )


def test_floor_scripts_never_cut_a_pipe_short() -> None:
    """No floor script pipes into ``head``.

    ``head`` closes the pipe once it has its lines; under ``pipefail`` the
    writer (docker) then fails with a broken pipe before the binary is
    tested. The scripts use an ``awk`` expression that reads everything.
    """
    for name in (
        "build_linux_in_manylinux.sh",
        "manylinux_build.sh",
        "smoke_floor_distro.sh",
        "floor_distro_lintro.sh",
    ):
        text = (_REPO_ROOT / "scripts" / "build" / name).read_text(encoding="utf-8")
        code = "\n".join(
            line for line in text.splitlines() if not line.lstrip().startswith("#")
        )
        assert_that(re.search(r"\|\s*head\b", code)).described_as(name).is_none()
