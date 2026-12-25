"""Run the AI CLI installer against stubbed downloads (#3619).

The AI image used to bundle its own Node.js, fetched from nodejs.org and checked
against a checksum file from the same origin. The CLIs now run on the Node.js
the lintro-tools image already carries. These tests run the real installer with
a stub ``node`` (which also plays npm) and a stub ``curl``, then check what it
fetched, what it left under the prefix and which ``node`` the shims reach.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess  # nosec B404 - runs the repository's installer with fixed argv
import tarfile
from dataclasses import dataclass
from pathlib import Path

import pytest
from assertpy import assert_that

_INSTALLER = (
    Path(__file__).resolve().parents[2] / "scripts" / "utils" / "install-ai-tools.sh"
)

pytestmark = pytest.mark.skipif(
    any(shutil.which(name) is None for name in ("bash", "sha256sum", "tar")),
    reason="bash, sha256sum and tar are required",
)

# `node -e` is the runtime check, `node <npm-cli> install … --prefix DIR …` is the
# npm install, and anything else is an installed CLI started through its shebang.
_NODE_STUB = """#!/bin/sh
case "$1" in
-e) exit {check_exit} ;;
--version) echo v26.0.0; exit 0 ;;
*npm-cli.js)
	while [ "$1" != "--prefix" ]; do shift; done
	mkdir -p "$2/bin"
	for cli in claude codex; do
		printf '#!/usr/bin/env node\\n' >"$2/bin/$cli"
		chmod +x "$2/bin/$cli"
	done
	;;
*) echo "shared-node ran $(basename "$1")" ;;
esac
"""

_CURL_STUB = """#!/bin/sh
echo "$2" >>"{log}"
cp "{tarball}" "$4"
"""


@dataclass(frozen=True)
class Sandbox:
    """Paths and environment for one stubbed installer run.

    Attributes:
        prefix: Install prefix handed to the installer.
        node_dir: Directory holding the stub shared ``node``.
        curl_log: File listing every URL the installer fetched.
        env: Environment for the installer.
    """

    prefix: Path
    node_dir: Path
    curl_log: Path
    env: dict[str, str]


def _write_executable(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def _run(argv: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603 - fixed argv, stubbed environment
        argv,
        capture_output=True,
        check=False,
        env=env,
        text=True,
        timeout=60,
    )


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    """Build the stub runtime, stub curl and a Cursor tarball with its hash.

    Args:
        tmp_path: Pytest temporary directory.

    Returns:
        The sandbox, with a working shared ``node``.
    """
    agent = tmp_path / "package" / "cursor-agent"
    _write_executable(agent, "#!/bin/sh\necho cursor-agent\n")
    tarball = tmp_path / "agent.tar.gz"
    with tarfile.open(tarball, "w:gz") as archive:
        archive.add(agent, arcname="package/cursor-agent")
    digest = hashlib.sha256(tarball.read_bytes()).hexdigest()

    curl_log = tmp_path / "curl.log"
    stubs = tmp_path / "stubs"
    _write_executable(
        stubs / "curl",
        _CURL_STUB.format(log=curl_log, tarball=tarball),
    )
    node_dir = tmp_path / "opt-node"
    _write_executable(node_dir / "node", _NODE_STUB.format(check_exit=0))

    prefix = tmp_path / "ai-tools"
    return Sandbox(
        prefix=prefix,
        node_dir=node_dir,
        curl_log=curl_log,
        env={
            "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
            "AI_TOOLS_PREFIX": str(prefix),
            "NODE_BIN_DIR": str(node_dir),
            "NPM_CLI": str(tmp_path / "npm" / "bin" / "npm-cli.js"),
            "CLAUDE_CODE_VERSION": "2.0.0",
            "CODEX_VERSION": "0.1.0",
            "CURSOR_AGENT_VERSION": "test",
            "CURSOR_AGENT_SHA256_X64": digest,
            "CURSOR_AGENT_SHA256_ARM64": digest,
        },
    )


def test_installer_reuses_the_shared_node(sandbox: Sandbox) -> None:
    """Only Cursor's tarball is fetched, and no runtime lands in the prefix.

    Args:
        sandbox: Stubbed installer environment.
    """
    result = _run(["bash", str(_INSTALLER)], sandbox.env)

    assert_that(result.returncode).described_as(result.stderr).is_equal_to(0)
    fetched = sandbox.curl_log.read_text(encoding="utf-8").splitlines()
    assert_that(fetched).is_length(1)
    assert_that(fetched[0]).starts_with("https://downloads.cursor.com/")
    names = {path.name for path in sandbox.prefix.rglob("*")}
    assert_that(names).contains("claude", "codex", "cursor-agent")
    assert_that(names & {"node", "npx"}).is_empty()


def test_shims_ignore_a_node_earlier_on_path(sandbox: Sandbox, tmp_path: Path) -> None:
    """A ``node`` ahead on the caller's PATH never runs an agent CLI.

    Args:
        sandbox: Stubbed installer environment.
        tmp_path: Pytest temporary directory for the competing ``node``.
    """
    installed = _run(["bash", str(_INSTALLER)], sandbox.env)
    assert_that(installed.returncode).described_as(installed.stderr).is_equal_to(0)
    other = tmp_path / "repo-bin"
    _write_executable(other / "node", "#!/bin/sh\necho other-node\n")

    for cli in ("claude", "codex"):
        result = _run(
            [str(sandbox.prefix / "bin" / cli)],
            {"PATH": f"{other}{os.pathsep}{os.environ['PATH']}"},
        )
        assert_that(result.stdout.strip()).is_equal_to(f"shared-node ran {cli}")


@pytest.mark.parametrize(
    ("node_stub", "message"),
    [
        pytest.param(None, "no node in", id="missing"),
        pytest.param(
            _NODE_STUB.format(check_exit=1),
            "is not a working Node.js runtime",
            id="bun-as-node",
        ),
    ],
)
def test_installer_refuses_a_base_without_real_node(
    sandbox: Sandbox,
    node_stub: str | None,
    message: str,
) -> None:
    """A base image without real Node.js fails before anything is downloaded.

    Args:
        sandbox: Stubbed installer environment.
        node_stub: Replacement for the shared ``node``, or None to remove it.
        message: Text the error must carry.
    """
    node = sandbox.node_dir / "node"
    node.unlink()
    if node_stub is not None:
        _write_executable(node, node_stub)

    result = _run(["bash", str(_INSTALLER)], sandbox.env)

    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stderr).contains(message)
    assert_that(sandbox.curl_log.exists()).is_false()
    assert_that(sandbox.prefix.exists()).is_false()
