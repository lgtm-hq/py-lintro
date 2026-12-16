"""The image runs commitlint on real Node.js, with no launcher in front (#3607).

The #3602 launcher ran bun's global commitlint with ``--no-install`` so bun,
which used to double as ``node``, could not fetch an unpinned preset at lint
time. It sat in ``/usr/local/bin``, and ``scripts/docker/entrypoint.sh`` puts
bun's bin directory ahead of that for every uid outside the ``tools`` group, so
``docker run --user`` and the entrypoint's ``gosu`` drop both bypassed it.

The tools image now ships real Node.js (#3619), which never installs a package
while running one, so the app image consumes that tools digest and the launcher
is gone. These tests keep it gone: the installer must not write a launcher, the
app image must not reinstall commitlint on top of the tools image, and the
app image build must fail if ``node`` is ever Bun again. The end-to-end runs as
root, as a ``--user`` uid and through the ``gosu`` drop are in
``tests/integration/tools/test_commitlint_integration.py``.
"""

from __future__ import annotations

import re
import shutil
import subprocess  # nosec B404 - runs a fixed bash probe with shell=False
from pathlib import Path

import pytest
from assertpy import assert_that

_REPO_ROOT = Path(__file__).resolve().parents[2]
_INSTALL_TOOLS = _REPO_ROOT / "scripts" / "utils" / "install-tools.sh"
_DOCKERFILE = _REPO_ROOT / "Dockerfile"

_BRIDGE = "install-tools.sh --docker --tools "
_REAL_NODE_CHECK = "node -e 'process.exit(process.versions.bun ? 1 : 0)'"
_FUNCTION_DEF = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\(\) \{", re.MULTILINE)


def _commitlint_block() -> str:
    """Return the installer's commitlint install block.

    Returns:
        The text from the commitlint ``should_install`` guard to its end marker.
    """
    script = _INSTALL_TOOLS.read_text(encoding="utf-8")
    start = script.find('if should_install "commitlint"; then')
    end = script.find("fi # commitlint", start)
    assert_that(start).described_as("commitlint install block").is_not_equal_to(-1)
    assert_that(end).described_as("'fi # commitlint' marker").is_not_equal_to(-1)
    return script[start:end]


def _full_stage() -> str:
    """Return the app image's ``full`` stage.

    Returns:
        The Dockerfile text from ``FROM tools AS full`` to the next stage.
    """
    text = _DOCKERFILE.read_text(encoding="utf-8")
    start = text.find("FROM tools AS full")
    assert_that(start).described_as("full stage").is_not_equal_to(-1)
    end = text.find("\nFROM ", start + 1)
    return text[start : end if end != -1 else len(text)]


def test_installer_defines_no_commitlint_launcher() -> None:
    """The launcher and its Bun probe are retired with Bun-as-node (#3619)."""
    defined = _FUNCTION_DEF.findall(_INSTALL_TOOLS.read_text(encoding="utf-8"))

    (
        assert_that(defined)
        .does_not_contain("install_commitlint_offline_launcher")
        .does_not_contain("node_is_bun")
    )


def test_commitlint_install_writes_nothing_in_front_of_the_global_cli() -> None:
    """The install block only adds the pinned CLI and its preset globally.

    Anything written to ``BIN_DIR`` or any bun auto-install switch would be a
    launcher again, and a launcher in ``/usr/local/bin`` loses to bun's bin
    directory for every non-root run.
    """
    block = _commitlint_block()

    assert_that(block).contains('bun add -g "@commitlint/cli@${COMMITLINT_VERSION}"')
    (
        assert_that(block)
        .does_not_contain("launcher")
        .does_not_contain("BIN_DIR")
        .does_not_contain("BUN_OPTIONS")
        .does_not_contain("--no-install")
    )


def test_app_image_does_not_reinstall_commitlint() -> None:
    """The tools digest already holds the pinned commitlint on real Node.js.

    Reinstalling it in the app image's bridge would run the installer on top
    of the tools image again for no gain, and was only there to add the
    launcher to an older digest.
    """
    stage = _full_stage()
    bridge_at = stage.find(_BRIDGE)
    assert_that(bridge_at).described_as("install-tools.sh bridge").is_not_equal_to(-1)
    bridged = stage[bridge_at + len(_BRIDGE) :].split(" ", 1)[0].split(",")

    assert_that(bridged).does_not_contain("commitlint")


def test_app_image_build_fails_when_node_is_bun() -> None:
    """The ``full`` stage refuses a tools digest where ``node`` is Bun.

    A Bun ``node`` brings #3607 back for every non-root run, so the check must
    sit in the build, ahead of the non-root commitlint smoke.
    """
    stage = _full_stage()
    check_at = stage.find(_REAL_NODE_CHECK)
    smoke_at = stage.find("gosu lintro commitlint --version")

    assert_that(check_at).described_as("real-Node check").is_not_equal_to(-1)
    assert_that(smoke_at).described_as("non-root smoke").is_not_equal_to(-1)
    assert_that(check_at).is_less_than(smoke_at)


@pytest.mark.parametrize(
    ("runtime", "accepted"),
    [
        pytest.param("node", True, id="real-node"),
        pytest.param("bun", False, id="bun-as-node"),
    ],
)
def test_real_node_check_tells_node_from_bun(
    tmp_path: Path,
    runtime: str,
    accepted: bool,
) -> None:
    """The Dockerfile's check passes for Node.js and fails for Bun as ``node``.

    Args:
        tmp_path: Pytest temporary directory for the ``node`` link.
        runtime: Executable linked as ``node``.
        accepted: Whether the check must exit 0.
    """
    bash = shutil.which("bash")
    target = shutil.which(runtime)
    if bash is None or target is None:
        pytest.skip(f"bash and {runtime} are required")
    (tmp_path / "node").symlink_to(target)

    result = subprocess.run(  # nosec B603 - fixed argv; command taken from this repo
        [bash, "-c", f'PATH="{tmp_path}:$PATH"; {_REAL_NODE_CHECK}'],
        capture_output=True,
        check=False,
        text=True,
        timeout=60,
    )

    assert_that(result.returncode == 0).described_as(result.stderr).is_equal_to(
        accepted,
    )
