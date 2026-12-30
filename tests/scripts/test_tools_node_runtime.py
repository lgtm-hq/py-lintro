"""Pin the tools image's Node runtime and its Renovate update policy (#3619)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from assertpy import assert_that

_ROOT = Path(__file__).resolve().parents[2]
_RECIPE = "docker/tools.Dockerfile"
_INSTRUCTIONS = (
    (_ROOT / _RECIPE).read_text(encoding="utf-8").replace("\\\n", " ").splitlines()
)


def test_only_pinned_node_is_copied_before_tool_install() -> None:
    """Check actual Docker instructions, ignoring mentions in comments."""
    stage = next(line for line in _INSTRUCTIONS if line.startswith("FROM node:"))
    assert_that(stage).matches(
        r"^FROM node:26\.\d+\.\d+-trixie-slim@sha256:[a-f0-9]{64} AS node-runtime$",
    )
    copies = [
        line
        for line in _INSTRUCTIONS
        if line.startswith("COPY ") and "--from=node-runtime" in line
    ]
    assert_that(copies).is_equal_to(
        ["COPY --from=node-runtime /usr/local/bin/node /opt/node/bin/node"],
    )
    install = next(
        line
        for line in _INSTRUCTIONS
        if line.startswith("RUN ")
        and "/app/scripts/utils/install-tools.sh --docker" in line
    )
    assert_that(_INSTRUCTIONS.index(copies[0])).is_less_than(
        _INSTRUCTIONS.index(install),
    )


def test_node_runtime_is_verified() -> None:
    """Require the runtime libraries and a check against the actual FROM tag."""
    runs = [line for line in _INSTRUCTIONS if line.startswith("RUN ")]
    packages = next(line for line in runs if "apt-get install" in line)
    assert_that(packages.split()).contains("libatomic1", "libstdc++6")
    verify = next(line for line in runs if "ldd /opt/node/bin/node" in line)
    assert_that(verify).contains(
        "ln -s /opt/node/bin/node /usr/local/bin/node",
        "source=docker/tools.Dockerfile",
        "^FROM node:",
        'test "$(node --version)" = "v${expected}"',
        "process.versions.bun",
        "not found",
        "exit missing",
    )


def test_renovate_keeps_the_node_lts_major_and_variant() -> None:
    """Allow patch and minor bumps while keeping the Debian runtime compatible."""
    config = json.loads((_ROOT / "renovate.json").read_text(encoding="utf-8"))
    rule = next(
        rule
        for rule in config["packageRules"]
        if rule.get("matchDatasources") == ["docker"]
        and rule.get("matchFileNames") == [_RECIPE, "docker/ai-tools.Dockerfile"]
        and rule.get("matchPackageNames") == ["node"]
    )
    allowed = re.compile(rule["allowedVersions"].strip("/"))
    assert_that(allowed.fullmatch("26.16.0-trixie-slim")).is_not_none()
    for tag in ("27.0.0-trixie-slim", "26.16.0-alpine", "26.16.0-trixie"):
        assert_that(allowed.fullmatch(tag)).is_none()


def test_no_install_step_asks_markdownlint_for_its_version() -> None:
    """``markdownlint-cli2 --version`` lints ``--version`` as a glob (#3974)."""
    root = Path(__file__).resolve().parents[2]
    installer = (root / "scripts/utils/install-tools.sh").read_text(encoding="utf-8")
    image = (root / "docker/tools.Dockerfile").read_text(encoding="utf-8")

    assert_that(image).contains("command -v markdownlint-cli2")
    assert_that(image + installer).does_not_contain("markdownlint-cli2 --version")
    assert_that(installer).contains('"$tool" == "markdownlint-cli2" ]] && command -v')
