"""The tools image runs its Node linters on a pinned, independently verified Node.

``scripts/utils/install-node.sh`` installs the Node.js release the tools image
runs its Node-based linters on (#3619). The tarball is checked against a sha256
pinned in ``docker/tools.Dockerfile`` for each architecture, not against a
checksum file fetched from the same origin, and only ``node`` is linked onto
``PATH``: bun stays the package installer, and lintro's registry fallback must
not find an ``npx``. These tests run the real script against a fake release
served by a stub ``curl``; the image itself is verified by its build.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import subprocess  # nosec B404 - runs the installer with a fixed argv
import tarfile
from pathlib import Path

import pytest
from assertpy import assert_that

REPO_ROOT = Path(__file__).resolve().parents[2]
INSTALL_NODE = REPO_ROOT / "scripts" / "utils" / "install-node.sh"
TOOLS_DOCKERFILE = REPO_ROOT / "docker" / "tools.Dockerfile"
VERSION = "26.15.0"

_BASH = shutil.which("bash")
_SHA256SUM = shutil.which("sha256sum")

requires_shell_tools = pytest.mark.skipif(
    _BASH is None or _SHA256SUM is None,
    reason="bash and sha256sum are required",
)


def _release_tarball(*, bun: bool = False) -> bytes:
    """Build a stand-in Node.js release tarball.

    Args:
        bun: Make the fake ``node`` answer like Bun does.

    Returns:
        Gzipped tar bytes laid out like ``node-v<version>-linux-<arch>``.
    """
    bun_answer = "1.4.5" if bun else ""
    node = (
        "#!/bin/sh\n"
        f'if [ "$1" = "--version" ]; then echo v{VERSION}; exit 0; fi\n'
        f'echo "{bun_answer}"\n'
    )
    files = {
        "bin/node": node,
        "bin/npm": "#!/bin/sh\necho npm\n",
        "bin/npx": "#!/bin/sh\necho npx\n",
        "include/node/node.h": "/* header */\n",
        "share/man/man1/node.1": "man\n",
    }
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content in files.items():
            data = content.encode()
            info = tarfile.TarInfo(f"node-v{VERSION}-linux-x/{name}")
            info.size = len(data)
            info.mode = 0o755
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _run_installer(
    tmp_path: Path,
    tarball: bytes,
    *,
    pinned: str,
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    """Run install-node.sh with a stub ``curl`` serving *tarball*.

    Both architecture pins are set to *pinned*, so the test holds on any host.

    Args:
        tmp_path: Scratch directory.
        tarball: Bytes the stub ``curl`` writes for the download.
        pinned: sha256 the installer must verify against.

    Returns:
        The completed process, the install prefix and the bin directory.
    """
    assert _BASH is not None
    release = tmp_path / "release.tar.gz"
    release.write_bytes(tarball)
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    curl = stubs / "curl"
    curl.write_text(
        "#!/bin/sh\n"
        'while [ "$#" -gt 0 ]; do\n'
        '  if [ "$1" = "-o" ]; then cp "' + str(release) + '" "$2"; exit 0; fi\n'
        "  shift\n"
        "done\n"
        "exit 1\n",
        encoding="utf-8",
    )
    curl.chmod(0o755)
    prefix, bin_dir = tmp_path / "opt-node", tmp_path / "bin"
    env = {
        **os.environ,
        "PATH": f"{stubs}{os.pathsep}{os.environ.get('PATH', '')}",
        "NODE_VERSION": VERSION,
        "NODE_SHA256_X64": pinned,
        "NODE_SHA256_ARM64": pinned,
        "NODE_PREFIX": str(prefix),
        "NODE_BIN_DIR": str(bin_dir),
    }
    result = subprocess.run(  # nosec B603 - fixed argv; paths are tmp_path
        [_BASH, str(INSTALL_NODE)],
        capture_output=True,
        check=False,
        env=env,
        text=True,
    )
    return result, prefix, bin_dir


@requires_shell_tools
def test_installs_the_pinned_release_and_links_only_node(tmp_path: Path) -> None:
    """A tarball matching its pin installs, and only ``node`` reaches PATH.

    Args:
        tmp_path: Scratch directory.
    """
    tarball = _release_tarball()

    result, prefix, bin_dir = _run_installer(
        tmp_path,
        tarball,
        pinned=hashlib.sha256(tarball).hexdigest(),
    )

    assert_that(result.returncode).described_as(result.stderr).is_equal_to(0)
    assert_that(sorted(p.name for p in bin_dir.iterdir())).is_equal_to(["node"])
    assert_that((bin_dir / "node").resolve()).is_equal_to(
        (prefix / "bin" / "node").resolve(),
    )
    assert_that((prefix / "bin" / "npm").is_file()).is_true()
    assert_that((prefix / "include").exists()).is_false()
    assert_that((prefix / "share").exists()).is_false()


@requires_shell_tools
def test_a_tarball_that_does_not_match_its_pin_is_rejected(tmp_path: Path) -> None:
    """A substituted download fails the build and installs nothing.

    Args:
        tmp_path: Scratch directory.
    """
    result, _prefix, bin_dir = _run_installer(
        tmp_path,
        _release_tarball(),
        pinned="0" * 64,
    )

    assert_that(result.returncode).is_not_equal_to(0)
    assert_that((bin_dir / "node").exists()).is_false()


@requires_shell_tools
def test_a_node_that_is_bun_fails_the_install(tmp_path: Path) -> None:
    """The installer refuses to finish if ``node`` answers as Bun.

    Args:
        tmp_path: Scratch directory.
    """
    tarball = _release_tarball(bun=True)

    result, _prefix, _bin_dir = _run_installer(
        tmp_path,
        tarball,
        pinned=hashlib.sha256(tarball).hexdigest(),
    )

    assert_that(result.returncode).is_not_equal_to(0)
    assert_that(result.stderr).contains("is Bun")


@pytest.mark.parametrize("name", ["NODE_VERSION", "NODE_SHA256_X64"])
def test_a_missing_pin_is_refused(tmp_path: Path, name: str) -> None:
    """The installer never runs without a version and both hashes.

    Args:
        tmp_path: Scratch directory.
        name: Variable left unset.
    """
    assert _BASH is not None
    env = {
        **os.environ,
        "NODE_VERSION": VERSION,
        "NODE_SHA256_X64": "a" * 64,
        "NODE_SHA256_ARM64": "b" * 64,
        "NODE_PREFIX": str(tmp_path / "prefix"),
        "NODE_BIN_DIR": str(tmp_path / "bin"),
    }
    del env[name]

    result = subprocess.run(  # nosec B603 - fixed argv
        [_BASH, str(INSTALL_NODE)],
        capture_output=True,
        check=False,
        env=env,
        text=True,
    )

    assert_that(result.returncode).is_not_equal_to(0)
    assert_that(result.stderr).contains(f"{name} is required")
    assert_that((tmp_path / "prefix").exists()).is_false()


def test_tools_image_pins_node_per_architecture_and_drops_bun_as_node() -> None:
    """The tools image installs pinned real Node and no longer links bun as node."""
    text = TOOLS_DOCKERFILE.read_text(encoding="utf-8")

    assert_that(text).matches(r"ARG NODE_VERSION=\d+\.\d+\.\d+\n")
    for arch in ("X64", "ARM64"):
        assert_that(text).matches(rf"ARG NODE_SHA256_{arch}=[0-9a-f]{{64}}\n")
    assert_that(text).contains("bash /tmp/install-node.sh")
    assert_that(re.search(r"ln -sf \S*bun\S* \S*/node\b", text)).is_none()
    # The node install precedes install-tools.sh, so every `bun add -g` bin
    # with a `#!/usr/bin/env node` shebang is built and verified on real Node.
    assert_that(text.index("install-node.sh")).is_less_than(
        text.index("install-tools.sh --docker"),
    )
