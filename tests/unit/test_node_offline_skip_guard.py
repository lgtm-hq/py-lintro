"""The no-fetch Node tests may skip only while the app image predates real Node.

``tests/integration/tools/test_node_tools_offline.py`` skips inside an image
that has no ``/opt/node``, because the app image is built FROM a digest-pinned
tools image published before #3619. That skip must go in the same change that
moves the app image to a tools digest built with real Node.js; otherwise the
module would never run in CI.
"""

from __future__ import annotations

import re
from pathlib import Path

from assertpy import assert_that

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DOCKERFILE = _REPO_ROOT / "Dockerfile"
_OFFLINE_TESTS = (
    _REPO_ROOT / "tests" / "integration" / "tools" / "test_node_tools_offline.py"
)

# The last tools digest published without real Node.js on PATH.
_PRE_NODE_TOOLS_DIGEST = (
    "sha256:3641543d1046a7e05b808404ecb7732c801eb63a9fcb4b8263ced8b138031504"
)
_SKIP_MARKER = "this lintro image predates real Node.js"
_TOOLS_FROM = re.compile(
    r"^FROM ghcr\.io/lgtm-hq/lintro-tools:\S+@(sha256:[0-9a-f]{64}) AS tools$",
    re.MULTILINE,
)


def test_old_image_skip_is_dropped_when_the_tools_digest_moves() -> None:
    """A new tools digest in the root Dockerfile forbids the old-image skip."""
    digests = _TOOLS_FROM.findall(_DOCKERFILE.read_text(encoding="utf-8"))
    skip_present = _SKIP_MARKER in _OFFLINE_TESTS.read_text(encoding="utf-8")

    assert_that(digests).is_length(1)
    assert_that(
        digests[0] == _PRE_NODE_TOOLS_DIGEST or not skip_present,
    ).described_as(
        "the app image now uses a tools digest newer than the last one without "
        "real Node.js; remove the old-image skip from "
        "tests/integration/tools/test_node_tools_offline.py (and this guard) "
        "so the no-fetch tests run in CI",
    ).is_true()
