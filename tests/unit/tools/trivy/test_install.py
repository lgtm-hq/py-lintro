"""Installer and image wiring tests for trivy."""

from __future__ import annotations

from pathlib import Path

from assertpy import assert_that

_REPO_ROOT = Path(__file__).resolve().parents[4]
_INSTALL_TOOLS = _REPO_ROOT / "scripts" / "utils" / "install-tools.sh"
_DOCKERFILE = _REPO_ROOT / "Dockerfile"
_TOOLS_DOCKERFILE = _REPO_ROOT / "docker" / "tools.Dockerfile"


def _install_block() -> str:
    """Return the trivy block of ``install-tools.sh``.

    Returns:
        The text from the ``should_install "trivy"`` guard to its closing
        ``fi # trivy`` marker.
    """
    text = _INSTALL_TOOLS.read_text(encoding="utf-8")
    start = text.index('if should_install "trivy"; then')
    return text[start : text.index("fi # trivy", start)]


def test_install_block_pins_and_verifies_the_release() -> None:
    """The binary comes from the pinned release and must match its checksum."""
    block = _install_block()

    assert_that(block).contains('get_tool_version "trivy"')
    assert_that(block).contains("trivy_${TRIVY_VERSION}_checksums.txt")
    assert_that(block).contains("Checksum entry not found")
    assert_that(block).contains("Checksum mismatch for trivy")


def test_install_block_ships_the_binary_only() -> None:
    """No vulnerability database is downloaded at install time."""
    block = _install_block()

    assert_that(block).does_not_contain("--download-db-only")
    assert_that(block).does_not_contain("trivy-db")


def test_tools_image_verifies_the_binary() -> None:
    """``docker/tools.Dockerfile`` proves trivy is on PATH."""
    text = _TOOLS_DOCKERFILE.read_text(encoding="utf-8")

    assert_that(text).contains("trivy --version")


def test_app_image_bridges_trivy_until_the_next_tools_digest() -> None:
    """The app image installs trivy itself until the tools digest carries it.

    Without the bridge the manifest-vs-image gate
    (``scripts/ci/verify-image-manifest-tools.sh``) fails with exit code 127
    for ``trivy --version``. The bridge installs the binary only; trivy stays
    opt-in and no database is baked into the image.
    """
    text = _DOCKERFILE.read_text(encoding="utf-8")
    bridge_at = text.find("install-tools.sh --docker --tools ")

    assert_that(bridge_at).is_not_equal_to(-1)
    bridge_line = text[bridge_at : text.index("\n", bridge_at)]
    assert_that(bridge_line.split("--tools ", 1)[1].split()[0].split(",")).contains(
        "trivy",
    )
    assert_that(text).does_not_contain("--download-db-only")
