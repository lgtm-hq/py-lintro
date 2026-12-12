"""The image's commitlint launcher keeps bun from fetching presets at lint time.

In the Docker image bun doubles as ``node``. Run from a repository with no
``node_modules``, bun resolves ``@commitlint/config-conventional`` by
auto-installing the latest release into its cache, which then crashes on its own
missing dependency, instead of using the pinned preset installed beside the CLI.
``install-tools.sh --docker`` therefore puts a launcher in front of the global
commitlint that runs it with ``--no-install``, as long as ``node`` is bun: the
tools image now ships real Node.js (#3619), and the launcher stays only for the
app image's bridge on the older tools digest. These tests run the real launcher
function against a stub ``bun`` and a fake commitlint, and pin the Dockerfile
wiring; the end-to-end behaviour is covered by
``tests/integration/tools/test_commitlint_integration.py`` inside the image.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404 - runs a fixed bash probe with shell=False
from pathlib import Path

import pytest
from assertpy import assert_that

_REPO_ROOT = Path(__file__).resolve().parents[2]
_INSTALL_TOOLS = _REPO_ROOT / "scripts" / "utils" / "install-tools.sh"
_DOCKERFILE = _REPO_ROOT / "Dockerfile"

_FUNCTION = "install_commitlint_offline_launcher"
_BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(_BASH is None, reason="bash is required")


def _function_source(name: str = _FUNCTION) -> str:
    """Return a function's source from the installer.

    Args:
        name: Shell function to extract.

    Returns:
        The function definition, from its name through its closing brace.
    """
    lines = _INSTALL_TOOLS.read_text(encoding="utf-8").splitlines()
    start = next(
        (i for i, line in enumerate(lines) if line.startswith(f"{name}() {{")),
        None,
    )
    assert_that(start).described_as(f"{name} definition").is_not_none()
    assert start is not None  # narrow for mypy
    end = next(i for i in range(start, len(lines)) if lines[i] == "}")
    return "\n".join(lines[start : end + 1])


def _install_launcher(
    bin_dir: Path,
    global_bin: Path,
) -> subprocess.CompletedProcess[str]:
    """Run the installer's launcher function with a stubbed ``bun``.

    Args:
        bin_dir: Directory the launcher is written to (the installer's BIN_DIR).
        global_bin: Directory the stub ``bun pm bin -g`` reports.

    Returns:
        The completed bash process.
    """
    assert _BASH is not None
    script = "\n".join(
        [
            "set -euo pipefail",
            "RED=''; NC=''",
            f"BIN_DIR={bin_dir}",
            f"bun() {{ echo {global_bin}; }}",
            _function_source(),
            _FUNCTION,
        ],
    )
    return subprocess.run(  # nosec B603 - fixed argv; paths come from tmp_path
        [_BASH, "-c", script],
        capture_output=True,
        check=False,
        text=True,
    )


def _fake_commitlint(global_bin: Path) -> None:
    """Create a stand-in global commitlint that reports how it was invoked.

    Args:
        global_bin: Directory standing in for bun's global bin.
    """
    global_bin.mkdir(parents=True, exist_ok=True)
    real = global_bin / "commitlint"
    real.write_text(
        '#!/bin/sh\nprintf "BUN_OPTIONS=%s\\nARGS=%s\\n" "$BUN_OPTIONS" "$*"\n',
        encoding="utf-8",
    )
    real.chmod(0o755)


def _run_launcher(launcher: Path, *args: str, bun_options: str | None) -> list[str]:
    """Run the launcher and return what the fake commitlint printed.

    Args:
        launcher: Installed launcher script.
        *args: Arguments to pass through.
        bun_options: Value for ``BUN_OPTIONS`` in the caller's environment, or
            None to leave it unset.

    Returns:
        The fake commitlint's output lines.
    """
    env = {k: v for k, v in os.environ.items() if k != "BUN_OPTIONS"}
    if bun_options is not None:
        env["BUN_OPTIONS"] = bun_options
    result = subprocess.run(  # nosec B603 - runs the launcher this test just wrote
        [str(launcher), *args],
        capture_output=True,
        check=True,
        env=env,
        text=True,
    )
    return result.stdout.splitlines()


def test_launcher_runs_global_commitlint_with_auto_install_disabled(
    tmp_path: Path,
) -> None:
    """The launcher execs the pinned global commitlint under ``--no-install``.

    Args:
        tmp_path: Pytest temporary directory.
    """
    bin_dir, global_bin = tmp_path / "bin", tmp_path / "global"
    bin_dir.mkdir()
    _fake_commitlint(global_bin)

    install = _install_launcher(bin_dir, global_bin)

    assert_that(install.returncode).described_as(install.stderr).is_equal_to(0)
    launcher = bin_dir / "commitlint"
    assert_that(os.access(launcher, os.X_OK)).is_true()
    output = _run_launcher(launcher, "--last", "--verbose", bun_options=None)
    assert_that(output).is_equal_to(
        ["BUN_OPTIONS=--no-install", "ARGS=--last --verbose"],
    )


def test_launcher_keeps_the_callers_bun_options(tmp_path: Path) -> None:
    """Options the caller already set for bun survive alongside ``--no-install``.

    Args:
        tmp_path: Pytest temporary directory.
    """
    bin_dir, global_bin = tmp_path / "bin", tmp_path / "global"
    bin_dir.mkdir()
    _fake_commitlint(global_bin)
    _install_launcher(bin_dir, global_bin)

    output = _run_launcher(
        bin_dir / "commitlint",
        "--version",
        bun_options="--smol",
    )

    assert_that(output[0]).is_equal_to("BUN_OPTIONS=--smol --no-install")


def test_launcher_refuses_to_shadow_commitlint_with_itself(tmp_path: Path) -> None:
    """When bun's global bin is BIN_DIR the launcher would exec itself forever.

    Args:
        tmp_path: Pytest temporary directory.
    """
    shared = tmp_path / "bin"
    _fake_commitlint(shared)
    original = (shared / "commitlint").read_text(encoding="utf-8")

    install = _install_launcher(shared, shared)

    assert_that(install.returncode).is_not_equal_to(0)
    assert_that((shared / "commitlint").read_text(encoding="utf-8")).is_equal_to(
        original,
    )


def test_launcher_fails_when_global_commitlint_is_missing(tmp_path: Path) -> None:
    """No global commitlint means no launcher: fail instead of writing a dead one.

    Args:
        tmp_path: Pytest temporary directory.
    """
    bin_dir, global_bin = tmp_path / "bin", tmp_path / "global"
    bin_dir.mkdir()
    global_bin.mkdir()

    install = _install_launcher(bin_dir, global_bin)

    assert_that(install.returncode).is_not_equal_to(0)
    assert_that((bin_dir / "commitlint").exists()).is_false()


def test_installer_adds_the_launcher_for_docker_installs_only() -> None:
    """The commitlint block installs the launcher after ``bun add -g``, in Docker."""
    script = _INSTALL_TOOLS.read_text(encoding="utf-8")
    start = script.find('if should_install "commitlint"; then')
    end = script.find("fi # commitlint", start)
    assert_that(start).described_as("commitlint install block").is_not_equal_to(-1)
    assert_that(end).described_as("'fi # commitlint' marker").is_not_equal_to(-1)
    block = script[start:end]

    add_at = block.find("bun add -g")
    guard_at = block.find('"$INSTALL_MODE" = "--docker"')
    bun_guard_at = block.find("&& node_is_bun; then")
    call_at = block.find(_FUNCTION)
    assert_that(add_at).is_not_equal_to(-1)
    assert_that(add_at).is_less_than(guard_at)
    assert_that(guard_at).is_less_than(bun_guard_at)
    assert_that(bun_guard_at).is_less_than(call_at)


@pytest.mark.parametrize(
    ("node_body", "is_bun"),
    [
        pytest.param('printf "1.4.5\\n"', True, id="bun-as-node"),
        pytest.param('printf "\\n"', False, id="real-node"),
        pytest.param("return 127", False, id="no-node"),
    ],
)
def test_launcher_is_only_for_an_image_where_bun_is_node(
    node_body: str,
    is_bun: bool,
) -> None:
    """Real Node.js never auto-installs, so it needs no launcher (#3619).

    ``node_is_bun`` asks ``node`` for ``process.versions.bun``: Bun answers
    with its version, real Node.js with an empty line.

    Args:
        node_body: Body of the stub ``node`` function.
        is_bun: Whether the installer must treat ``node`` as bun.
    """
    assert _BASH is not None
    script = "\n".join(
        [
            "set -euo pipefail",
            f"node() {{ {node_body}; }}",
            _function_source("node_is_bun"),
            "if node_is_bun; then echo bun; else echo node; fi",
        ],
    )
    result = subprocess.run(  # nosec B603 - fixed argv; script built above
        [_BASH, "-c", script],
        capture_output=True,
        check=True,
        text=True,
    )

    assert_that(result.stdout.strip()).is_equal_to("bun" if is_bun else "node")


def test_app_image_bridges_the_launcher_until_the_tools_digest_has_it() -> None:
    """The app image FROMs a digest-pinned tools image that predates the launcher.

    The bridge must reinstall commitlint, and the non-root smoke must run it, or
    the integration suite would test an image without the fix.
    """
    text = _DOCKERFILE.read_text(encoding="utf-8")
    bridge = "install-tools.sh --docker --tools "
    bridge_at = text.find(bridge)
    assert_that(bridge_at).is_not_equal_to(-1)
    tools_line = text[bridge_at + len(bridge) :].split(" ", 1)[0]
    assert_that(tools_line.split(",")).contains("commitlint")

    smoke_at = text.find("gosu lintro commitlint --version")
    assert_that(smoke_at).is_not_equal_to(-1)
    assert_that(bridge_at).is_less_than(smoke_at)
