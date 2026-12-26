"""Contract tests for the baked AI agent CLI image.

The value these guard is drift between three places that must agree but have
no runtime link: the binaries lintro's CLI transports look up
(``lintro/ai/providers/cli_contracts.py``), the binaries the ai-tools image
actually bakes (``scripts/utils/install-ai-tools.sh``), and the build/publish
wiring that ships them.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from assertpy import assert_that

from lintro.ai.providers.cli_contracts import cli_contracts

_REPO_ROOT = Path(__file__).resolve().parents[2]
_AI_TOOLS_DOCKERFILE = _REPO_ROOT / "docker" / "ai-tools.Dockerfile"
_TOOLS_DOCKERFILE = _REPO_ROOT / "docker" / "tools.Dockerfile"
_ROOT_DOCKERFILE = _REPO_ROOT / "Dockerfile"
_INSTALLER = _REPO_ROOT / "scripts" / "utils" / "install-ai-tools.sh"
_RENOVATE = _REPO_ROOT / "renovate.json"
_WORKFLOWS = _REPO_ROOT / ".github" / "workflows"
_LINTRO_TOOLS_FROM = re.compile(
    r"^FROM ghcr\.io/lgtm-hq/lintro-tools:latest@sha256:([a-f0-9]{64}) AS ",
)

# Cursor ships the agent CLI only as a tarball behind https://cursor.com/install
# — no registry, no release feed, and no checksum sidecar — so there is nothing
# for Renovate to query and the version and its two hashes move by hand.
_ARGS_WITHOUT_RENOVATE_DATASOURCE = frozenset(
    {
        "CURSOR_AGENT_VERSION",
        "CURSOR_AGENT_SHA256_X64",
        "CURSOR_AGENT_SHA256_ARM64",
    },
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _load_workflow(*, name: str) -> dict[str, Any]:
    data = yaml.safe_load(_read(_WORKFLOWS / name))
    assert_that(data).is_instance_of(dict)
    return cast(dict[str, Any], data)


def _dockerfile_args(text: str) -> set[str]:
    return set(re.findall(r"^ARG (\w+)=", text, flags=re.MULTILINE))


def _ai_stage_body() -> str:
    """Return the root Dockerfile's ``ai`` stage, excluding later stages.

    Returns:
        The stage body, from its ``FROM`` line up to the next stage.
    """
    body = _read(_ROOT_DOCKERFILE).split("FROM full AS ai\n", maxsplit=1)[1]
    return re.split(r"^FROM ", body, maxsplit=1, flags=re.MULTILINE)[0]


def _from_line(*, stage: str) -> str:
    """Return the ``FROM`` line declaring *stage* in the root Dockerfile.

    Args:
        stage: Stage name as written after ``AS``.

    Returns:
        The single matching ``FROM`` line. A missing stage fails the test by
        raising, which is the intended signal.
    """
    return next(
        line
        for line in _read(_ROOT_DOCKERFILE).splitlines()
        if line.startswith("FROM ") and line.endswith(f" AS {stage}")
    )


def _lintro_tools_digest(*, dockerfile: Path) -> str:
    """Return the digest-pinned lintro-tools FROM digest in *dockerfile*.

    Args:
        dockerfile: Dockerfile that must contain exactly one lintro-tools pin.

    Returns:
        The 64-character sha256 digest.
    """
    matches = [
        match.group(1)
        for line in _read(dockerfile).splitlines()
        if (match := _LINTRO_TOOLS_FROM.match(line))
    ]
    assert_that(matches).is_length(1)
    return matches[0]


def _contract_binaries() -> list[str]:
    return sorted({contract.binary for contract in cli_contracts().values()})


@pytest.mark.parametrize("binary", _contract_binaries())
def test_installer_bakes_every_declared_cli_binary(binary: str) -> None:
    """Every binary a CLI transport looks up gets a shim in the image.

    Args:
        binary: Executable name declared by a provider's CLI contract.
    """
    installer = _read(_INSTALLER)

    assert_that(installer).contains(f'write_shim "{binary}"')


@pytest.mark.parametrize("binary", _contract_binaries())
def test_installer_verifies_every_declared_cli_binary(binary: str) -> None:
    """A baked binary that cannot run fails the image build, not a review.

    Args:
        binary: Executable name declared by a provider's CLI contract.
    """
    installer = _read(_INSTALLER)

    assert_that(installer).contains(f"{binary} --version")


def test_ai_tools_image_builds_on_the_pinned_tools_base() -> None:
    """The AI image extends lintro-tools; the node stage only lends its npm.

    The node stage must be the exact image the tools runtime is copied from, so
    the repository pins one Node.js (#3619).
    """
    from_lines = [
        line
        for line in _read(_AI_TOOLS_DOCKERFILE).splitlines()
        if line.startswith("FROM ")
    ]

    tools_node_from = next(
        line
        for line in _read(_TOOLS_DOCKERFILE).splitlines()
        if line.startswith("FROM node:")
    )
    assert_that(from_lines).is_length(2)
    assert_that(from_lines[0]).is_equal_to(
        tools_node_from.replace(" AS node-runtime", " AS npm"),
    )
    assert_that(from_lines[1]).matches(
        r"^FROM ghcr\.io/lgtm-hq/lintro-tools:latest@sha256:[a-f0-9]{64} AS ",
    )


def test_root_and_ai_tools_dockerfiles_pin_the_same_lintro_tools_digest() -> None:
    """The app image and ai-tools base must consume the same tools layer.

    After a manifest bump the drift gate on main has no ``--allow-version-lag``.
    Pinning two different lintro-tools digests would rebuild one image on
    current tools and leave the other on the pre-bump layer (#1858).
    """
    root_digest = _lintro_tools_digest(dockerfile=_ROOT_DOCKERFILE)
    ai_digest = _lintro_tools_digest(dockerfile=_AI_TOOLS_DOCKERFILE)

    assert_that(root_digest).is_equal_to(ai_digest)


def test_ai_tools_dockerfile_passes_every_arg_to_the_installer() -> None:
    """Every declared version ARG reaches the installer that consumes it."""
    dockerfile = _read(_AI_TOOLS_DOCKERFILE)

    for arg in _dockerfile_args(dockerfile):
        assert_that(dockerfile).contains(f'{arg}="${{{arg}}}"')


def test_renovate_tracks_every_trackable_ai_tools_arg() -> None:
    """Baked CLI versions are Renovate-managed except the documented opt-out."""
    renovate = json.loads(_read(_RENOVATE))
    ai_tools_managers = [
        manager
        for manager in renovate["customManagers"]
        if "docker/ai-tools.Dockerfile" in manager["managerFilePatterns"]
    ]
    tracked = {
        match.group(1)
        for manager in ai_tools_managers
        for pattern in manager["matchStrings"]
        if (match := re.search(r"ARG (\w+)=", pattern))
    }

    declared = _dockerfile_args(_read(_AI_TOOLS_DOCKERFILE))
    assert_that(declared - tracked).is_equal_to(set(_ARGS_WITHOUT_RENOVATE_DATASOURCE))


def test_ai_tools_publish_workflow_rebuilds_on_installer_changes() -> None:
    """Editing the installer or its smoke test rebuilds the image."""
    workflow = _load_workflow(name="docker-ai-tools-publish.yml")
    triggers = workflow["on"]

    for event in ("push", "pull_request"):
        assert_that(triggers[event]["paths"]).contains(
            "docker/ai-tools.Dockerfile",
            "scripts/utils/install-ai-tools.sh",
            "scripts/ci/smoke-test-ai-tools.sh",
        )


def test_ai_tools_publish_workflow_cannot_reach_nodejs_org() -> None:
    """No Node.js is downloaded while building the AI image (#3619)."""
    workflow = _load_workflow(name="docker-ai-tools-publish.yml")
    inputs = workflow["jobs"]["ai-tools-image"]["with"]

    assert_that(inputs["egress-policy"]).is_equal_to("block")
    # Docker Hub, which serves the node image, comes from the docker preset.
    assert_that(inputs["egress-preset"]).is_equal_to("docker")
    assert_that(inputs["allowed-endpoints-mode"]).is_equal_to("append")
    assert_that(inputs["allowed-endpoints"].split()).contains(
        "registry.npmjs.org:443",
    ).does_not_contain("nodejs.org:443")


def test_ai_stage_copies_from_the_pinned_ai_tools_image() -> None:
    """The root ``ai`` stage layers the baked CLIs onto the full image."""
    assert_that(_read(_ROOT_DOCKERFILE)).contains("FROM full AS ai\n")
    assert_that(_ai_stage_body()).contains(
        "COPY --from=aitools /opt/ai-tools /opt/ai-tools",
    )
    assert_that(_from_line(stage="aitools")).matches(
        r"^FROM ghcr\.io/lgtm-hq/lintro-ai-tools:latest@sha256:[a-f0-9]{64} AS aitools$",
    )


def test_ai_stage_installs_the_ai_extra() -> None:
    """The AI variant carries the provider SDKs the API transports need."""
    assert_that(_ai_stage_body()).contains("--extra ai")


def test_ai_stage_installs_the_cursor_extra() -> None:
    """Cursor's API transport SDK ships in its own extra, synced here (#3253)."""
    assert_that(_ai_stage_body()).contains("--extra ai --extra cursor")


def test_ai_stage_imports_cursor_sdk_and_its_bridge_as_non_root() -> None:
    """The SDK spawns a bundled bridge runtime as whatever user lintro runs as.

    A root-only bridge would pass a root-run import and fail every real call
    once the entrypoint drops privileges, so the check runs as ``lintro``.
    """
    ai_stage = _ai_stage_body()

    assert_that(ai_stage).contains(
        'gosu lintro /app/.venv/bin/python -c "import cursor_sdk',
    )
    assert_that(ai_stage).contains("_vendor/bridge/bin/node")
    assert_that(ai_stage).contains("os.access(node, os.X_OK)")


def test_ai_stage_smoke_tests_every_declared_cli_as_non_root() -> None:
    """A root-only-readable CLI tree would break every real review.

    The entrypoint drops privileges to the UID owning the mounted volume, so a
    root-run check alone would pass while the image is unusable in practice.
    """
    ai_stage = _ai_stage_body()

    for binary in _contract_binaries():
        assert_that(ai_stage).contains(f"gosu lintro {binary} --version")


def test_ai_variant_publishes_to_its_own_package() -> None:
    """The AI image never shares a GHCR package with the release image.

    The reusable always emits floating ``sha-<ref>`` and branch tags, so a
    shared package would let the AI variant clobber the tags docker-ci
    promotes for the release image.
    """
    workflow = _load_workflow(name="docker-build-publish.yml")
    ai_job = workflow["jobs"]["docker-ai"]
    full_job = workflow["jobs"]["docker-full"]

    assert_that(ai_job["with"]["target"]).is_equal_to("ai")
    assert_that(ai_job["with"]["image-name"]).is_not_equal_to(
        full_job["with"]["image-name"],
    )


def test_ai_stage_is_built_on_prs() -> None:
    """The AI stage is validated before a release depends on it.

    docker-build-publish.yml never runs on PRs, so without a build here the
    stage would first be exercised during a release.
    """
    workflow = _load_workflow(name="docker-ci.yml")
    steps = workflow["jobs"]["docker-build"]["steps"]
    ai_builds = [step for step in steps if step.get("with", {}).get("target") == "ai"]

    assert_that(ai_builds).is_not_empty()
    for step in ai_builds:
        assert_that(step["with"]["push"]).is_false()
