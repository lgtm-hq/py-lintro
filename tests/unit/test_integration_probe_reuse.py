"""Unit tests for reusing version probes while collecting (#3808).

Every integration module gates on its tools at import time, so collection used
to launch the same version command once per module. These tests run real stub
executables that log each launch, and pin both halves of the contract: an
identical successful probe launches once, and anything that could change the
answer launches again.
"""

from __future__ import annotations

import os
import subprocess  # nosec B404 - runs pytest on a generated suite; shell=False
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from assertpy import assert_that

from tests.integration import _tools
from tests.integration._tools import MissingToolError, probe_command, require_tool

_TOOL = "lintro-stub-tool"
_REPO_ROOT = Path(__file__).resolve().parents[2]


class StubTool:
    """A fake tool on PATH that records each time it is launched."""

    def __init__(self, *, directory: Path, log: Path) -> None:
        """Create the directory the stub is installed into.

        Args:
            directory: Directory that holds the executable.
            log: File that gains one line per launch.
        """
        directory.mkdir()
        self.directory = directory
        self._log = log

    def install(self, *, version: str, exit_code: int = 0) -> None:
        """Write the executable, replacing any earlier one.

        Args:
            version: Version the stub prints.
            exit_code: Status the stub exits with.
        """
        staged = self.directory / "staged"
        staged.write_text(
            "#!/bin/sh\n"
            f'echo launched >> "{self._log}"\n'
            f'echo "ruff {version}"\n'
            f"exit {exit_code}\n",
        )
        staged.chmod(0o755)
        staged.replace(self.directory / _TOOL)

    def launches(self) -> int:
        """Count the launches so far.

        Returns:
            Number of times any stub sharing the log has run.
        """
        return len(self._log.read_text().splitlines()) if self._log.exists() else 0


@pytest.fixture
def stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[StubTool]:
    """Install a working stub tool and make the gate believe pytest is collecting.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.

    Yields:
        StubTool: The installed stub.
    """
    tool = StubTool(directory=tmp_path / "bin", log=tmp_path / "launches.log")
    tool.install(version="1.0.0")
    monkeypatch.setenv("PATH", str(tool.directory), prepend=os.pathsep)
    monkeypatch.delenv(_tools.TOOLS_IMAGE_ENV, raising=False)
    monkeypatch.delenv(_tools.ALLOW_VERSION_LAG_ENV, raising=False)
    with _tools.reuse_collection_probes():
        yield tool


def _probe() -> str | None:
    """Probe the stub's version.

    Returns:
        The probe's output, or None when it failed.
    """
    return probe_command([_TOOL, "--version"])


def test_identical_successful_probes_launch_the_tool_once(stub: StubTool) -> None:
    """Modules gating on the same tool share one launch and one verdict.

    Args:
        stub: Installed stub tool.
    """
    marks = [require_tool(_TOOL, min_version="0.9", pin="ruff") for _ in range(3)]

    assert_that([mark.args[0] for mark in marks]).is_equal_to([False, False, False])
    assert_that(stub.launches()).is_equal_to(1)


def test_reused_output_is_still_checked_against_each_floor(stub: StubTool) -> None:
    """Reuse covers the launch only; every caller's version floor applies.

    Args:
        stub: Installed stub tool.
    """
    accepted = require_tool(_TOOL, min_version="1.0.0", pin="ruff")
    rejected = require_tool(_TOOL, min_version="2.0.0", pin="ruff")

    assert_that(accepted.args[0]).is_false()
    assert_that(rejected.args[0]).is_true()
    assert_that(stub.launches()).is_equal_to(1)


def test_failed_probes_are_never_reused(stub: StubTool) -> None:
    """A failing tool is launched each time and seen as soon as it recovers.

    Args:
        stub: Installed stub tool.
    """
    stub.install(version="1.0.0", exit_code=3)
    assert_that(_probe()).is_none()
    assert_that(_probe()).is_none()
    assert_that(stub.launches()).is_equal_to(2)

    stub.install(version="1.0.0")
    assert_that(_probe()).contains("1.0.0")


def test_a_tool_removed_after_a_success_still_fails_the_image(
    stub: StubTool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An earlier success cannot hide a tool that has gone missing (#465).

    Args:
        stub: Installed stub tool.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setenv(_tools.TOOLS_IMAGE_ENV, "1")
    assert_that(require_tool(_TOOL).args[0]).is_false()

    (stub.directory / _TOOL).unlink()

    with pytest.raises(MissingToolError):
        require_tool(_TOOL)


def test_a_replaced_executable_is_probed_again(stub: StubTool) -> None:
    """New contents at the same path report their own version.

    Args:
        stub: Installed stub tool.
    """
    assert_that(_probe()).contains("1.0.0")
    stub.install(version="2.0.0")
    assert_that(_probe()).contains("2.0.0")


def test_a_path_change_probes_the_newly_resolved_tool(
    stub: StubTool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A tool that now shadows the first one on PATH is the one reported.

    Args:
        stub: Installed stub tool.
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    assert_that(_probe()).contains("1.0.0")
    shadow = StubTool(directory=tmp_path / "shadow", log=tmp_path / "launches.log")
    shadow.install(version="3.0.0")
    monkeypatch.setenv("PATH", str(shadow.directory), prepend=os.pathsep)
    assert_that(_probe()).contains("3.0.0")


@pytest.mark.parametrize(
    "variant",
    [
        lambda path: probe_command([_TOOL, "version"]),
        lambda path: probe_command([_TOOL, "--version"], cwd=str(path)),
        lambda path: probe_command([_TOOL, "--version"], timeout=9.0),
    ],
    ids=["version-args", "cwd", "timeout"],
)
def test_a_different_invocation_is_not_reused(
    stub: StubTool,
    tmp_path: Path,
    variant: Callable[[Path], str | None],
) -> None:
    """Other arguments, directories and budgets each get their own launch.

    Args:
        stub: Installed stub tool.
        tmp_path: Pytest temporary directory.
        variant: Probe that differs from the first one in a single input.
    """
    _probe()
    assert_that(variant(tmp_path)).contains("1.0.0")
    assert_that(stub.launches()).is_equal_to(2)


def test_working_directory_and_environment_changes_probe_again(
    stub: StubTool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Inherited state counts too: rustup picks a toolchain from either one.

    Args:
        stub: Installed stub tool.
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    _probe()
    monkeypatch.chdir(tmp_path)
    _probe()
    assert_that(stub.launches()).is_equal_to(2)

    monkeypatch.setenv("RUSTUP_TOOLCHAIN", "stub")
    _probe()
    assert_that(stub.launches()).is_equal_to(3)


def test_nested_collection_has_its_own_probes(stub: StubTool) -> None:
    """A nested collection does not inherit or replace the outer results.

    Args:
        stub: Installed stub tool.
    """
    _probe()
    with _tools.reuse_collection_probes():
        _probe()
        _probe()
    _probe()
    assert_that(stub.launches()).is_equal_to(2)


def _run_suite(suite: Path, *, restricted: bool = False) -> None:
    """Collect and execute a disposable suite with the real gate hooks.

    Args:
        suite: Directory containing the generated tests.
        restricted: Whether to opt into the CI collection setting.
    """
    (suite / "conftest.py").write_text(
        "from tests.conftest import pytest_addoption, pytest_collection\n",
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    env["PYTHONPATH"] = str(_REPO_ROOT)
    env["PYTEST_CURRENT_TEST"] = "inherited from an outer pytest run"
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    args = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", str(suite)]
    if restricted:
        args.append("--no-npx-fetch-retries")
    executed = subprocess.run(  # nosec B603 - fixed argv, shell=False
        args,
        capture_output=True,
        text=True,
        check=False,
        timeout=45,
        cwd=suite,
        env=env,
    )
    assert_that(executed.returncode).described_as(
        executed.stdout + executed.stderr,
    ).is_equal_to(0)


def test_a_real_collection_shares_the_launch_and_its_tests_do_not(
    stub: StubTool,
    tmp_path: Path,
) -> None:
    """Under real pytest, two gated modules launch once and a test relaunches.

    Args:
        stub: Installed stub tool.
        tmp_path: Pytest temporary directory.
    """
    suite = tmp_path / "suite"
    suite.mkdir()
    gate = (
        "from tests.integration._tools import probe_command, require_tool\n"
        f'pytestmark = require_tool("{_TOOL}")\n'
    )
    (suite / "test_first.py").write_text(f"{gate}def test_first(): pass\n")
    (suite / "test_second.py").write_text(
        f"{gate}def test_second():\n"
        f'    assert probe_command(["{_TOOL}", "--version"])\n',
    )
    _run_suite(suite)
    # One launch during collection plus one during the test. Without reuse
    # there would be three, and reuse leaking into the test would give one.
    assert_that(stub.launches()).is_equal_to(2)


@pytest.mark.parametrize("restricted", [False, True], ids=["default", "restricted"])
def test_npx_retries_are_scoped_to_collection(
    tmp_path: Path,
    restricted: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the restricted Python matrix avoids retries during npx discovery.

    Args:
        tmp_path: Disposable test suite and executables.
        restricted: Whether to opt into the CI collection setting.
        monkeypatch: Pytest environment fixture.
    """
    suite = tmp_path / "suite"
    suite.mkdir()
    log = tmp_path / "commands"
    for name in ("npx", "bunx"):
        tool = tmp_path / name
        tool.write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\necho 1.0.0\n')
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
    (suite / "test_tools.py").write_text(
        "from tests.integration._tools import probe_command\n"
        "for runner in ('npx', 'bunx'):\n"
        "    assert probe_command([runner, '--yes', 'demo', '--version'])\n"
        "def test_runtime():\n"
        "    assert probe_command(['npx', '--yes', 'demo', '--version'])\n",
    )
    _run_suite(suite, restricted=restricted)
    assert_that(log.read_text().splitlines()).is_equal_to(
        [
            ("npx --fetch-retries=0" if restricted else "npx")
            + " --yes demo --version",
            "bunx --yes demo --version",
            "npx --yes demo --version",
        ],
    )
