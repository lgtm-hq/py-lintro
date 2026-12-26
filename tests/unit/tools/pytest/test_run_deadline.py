"""Collection and execution share one monotonic run deadline (#3886)."""

from __future__ import annotations

import os
import signal
import sys
import textwrap
import time
from collections.abc import Generator
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.models.core.subprocess_result import SubprocessResult
from lintro.plugins.base import BaseToolPlugin
from lintro.utils.process_tree import requested_process_tree

if TYPE_CHECKING:
    from lintro.models.core.tool_result import ToolResult
    from lintro.tools.pytest.definition import PytestPlugin


def _check_with_collection_taking(
    plugin: PytestPlugin,
    seconds: float,
    *,
    timeout: int = 10,
) -> tuple[ToolResult, list[tuple[bool, float]]]:
    """Run ``check`` with a clock that only collection advances.

    Args:
        plugin: PytestPlugin instance to run.
        seconds: How long collection appears to take.
        timeout: Run timeout for the invocation.

    Returns:
        The result, and for each pytest subprocess whether it was a collection
        and the deadline it was given.
    """
    now = [1000.0]
    runs: list[tuple[bool, float]] = []

    def run(
        _plugin: BaseToolPlugin,
        cmd: list[str],
        timeout: float,
        *_args: object,
        **_kwargs: object,
    ) -> SubprocessResult:
        collecting = "--collect-only" in cmd
        runs.append((collecting, timeout))
        if collecting:
            now[0] += seconds
        output = "collected 3 items" if collecting else "3 passed in 0.1s"
        return SubprocessResult(returncode=0, stdout=output, stderr="", output=output)

    def clock() -> float:
        return now[0]

    with (
        patch.object(plugin, "_verify_tool_version", return_value=None),
        patch.object(
            plugin,
            "_get_executable_command",
            side_effect=lambda **_kwargs: ["pytest"],
        ),
        patch.object(plugin, "_parse_output", return_value=[]),
        patch.object(BaseToolPlugin, "_run_subprocess_result", new=run),
        patch("lintro.tools.pytest.definition.monotonic", new=clock),
    ):
        result = plugin.check(["tests"], {"timeout": timeout})

    return result, runs


def test_execution_gets_what_collection_left(
    sample_pytest_plugin: PytestPlugin,
) -> None:
    """Time spent collecting comes out of the execution deadline.

    Args:
        sample_pytest_plugin: The PytestPlugin instance to test.
    """
    result, runs = _check_with_collection_taking(sample_pytest_plugin, 4.0)

    assert_that(result.timed_out).is_false()
    assert_that(runs).is_equal_to([(True, 10), (False, 6.0)])


@pytest.mark.parametrize("seconds", [10.0, 12.5], ids=["zero_left", "overrun"])
def test_spent_deadline_fails_without_starting_the_tests(
    sample_pytest_plugin: PytestPlugin,
    seconds: float,
) -> None:
    """With no budget left the run times out instead of getting a fresh one.

    Args:
        sample_pytest_plugin: The PytestPlugin instance to test.
        seconds: How long collection appears to take.
    """
    result, runs = _check_with_collection_taking(sample_pytest_plugin, seconds)

    assert_that(result.timed_out).is_true()
    assert_that(result.success).is_false()
    assert_that(result.output).contains("timed out after 10s")
    assert_that(runs).is_equal_to([(True, 10)])


def test_every_pytest_subprocess_owns_its_process_tree(
    sample_pytest_plugin: PytestPlugin,
) -> None:
    """The plugin opts its subprocesses into tree termination.

    Args:
        sample_pytest_plugin: The PytestPlugin instance to test.
    """
    requested: list[bool] = []

    def run(
        _plugin: BaseToolPlugin,
        _cmd: list[str],
        *_args: object,
        **_kwargs: object,
    ) -> SubprocessResult:
        requested.append(requested_process_tree() is not None)
        return SubprocessResult(returncode=0, stdout="", stderr="", output="")

    with patch.object(BaseToolPlugin, "_run_subprocess_result", new=run):
        sample_pytest_plugin._run_subprocess(["pytest"])

    assert_that(requested).is_equal_to([True])
    assert_that(requested_process_tree()).is_none()


#: Stands in for pytest. Collection may leave a sleeper behind or hang, and
#: execution records that it started, then hangs.
_FAKE_PYTEST = textwrap.dedent(
    """
    import subprocess, sys, time
    from pathlib import Path

    here, mode = Path(sys.argv[1]), sys.argv[2]
    if "--collect-only" in sys.argv:
        if mode in ("quiet-sleeper", "sleeper-on-pipes"):
            output = subprocess.DEVNULL if mode == "quiet-sleeper" else None
            sleeper = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(60)"],
                stdout=output,
                stderr=output,
            )
            (here / "sleeper").write_text(str(sleeper.pid))
        print("collected 3 items", flush=True)
        if mode != "hangs":
            sys.exit(0)
    else:
        (here / "executed").touch()
    time.sleep(60)
    """,
)


def _alive(pid: int) -> bool:
    """Report whether a process that is not our child still runs.

    Args:
        pid: Its pid.

    Returns:
        False once it is gone.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.fixture
def fake_run(
    sample_pytest_plugin: PytestPlugin,
    tmp_path: Path,
) -> Generator[PytestPlugin]:
    """Provide a plugin whose pytest is :data:`_FAKE_PYTEST`.

    Args:
        sample_pytest_plugin: The PytestPlugin instance to test.
        tmp_path: Directory the script reports through; a ``mode`` file in it
            chooses how the script behaves.

    Yields:
        PytestPlugin: The plugin.
    """
    script = tmp_path / "fake_pytest.py"
    script.write_text(_FAKE_PYTEST)

    def command(**_kwargs: object) -> list[str]:
        mode = (tmp_path / "mode").read_text()
        return [sys.executable, str(script), str(tmp_path), mode]

    with (
        patch.object(sample_pytest_plugin, "_verify_tool_version", return_value=None),
        patch.object(
            sample_pytest_plugin,
            "_get_executable_command",
            side_effect=command,
        ),
    ):
        yield sample_pytest_plugin
    sleeper = tmp_path / "sleeper"
    if sleeper.exists() and _alive(int(sleeper.read_text())):
        os.kill(int(sleeper.read_text()), signal.SIGKILL)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
@pytest.mark.parametrize("mode", ["quiet-sleeper", "sleeper-on-pipes"])
def test_nothing_started_by_collection_survives_a_timeout(
    fake_run: PytestPlugin,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    mode: str,
) -> None:
    """A sleeper left by collection neither outlives the run nor stalls it.

    Args:
        fake_run: Plugin with a scripted pytest.
        tmp_path: Directory the script reports through.
        capsys: Captures the banner with the collected count.
        mode: Whether the sleeper holds the pipes pytest wrote to.
    """
    (tmp_path / "mode").write_text(mode)

    result = fake_run.check(["tests"], {"timeout": 4})

    assert_that(result.timed_out).is_true()
    assert_that((tmp_path / "executed").exists()).is_true()
    assert_that(capsys.readouterr().out).contains("Tests: 3 ")
    sleeper = int((tmp_path / "sleeper").read_text())
    limit = time.monotonic() + 5
    while _alive(sleeper) and time.monotonic() < limit:
        time.sleep(0.02)
    assert_that(_alive(sleeper)).is_false()


def test_preparing_the_environment_counts_against_the_deadline(
    fake_run: PytestPlugin,
    tmp_path: Path,
) -> None:
    """A budget spent between the last check and the spawn starts no tests.

    Args:
        fake_run: Plugin with a scripted pytest.
        tmp_path: Directory the script reports through.
    """
    (tmp_path / "mode").write_text("plain")
    prepared: list[float] = []

    def slow(env: dict[str, str] | None) -> dict[str, str] | None:
        prepared.append(time.monotonic())
        if len(prepared) == 2:
            time.sleep(3.05)
        return env

    with patch.object(fake_run, "_cache_env", side_effect=slow):
        result = fake_run.check(["tests"], {"timeout": 3})

    assert_that(prepared).is_length(2)
    assert_that(result.timed_out).is_true()
    assert_that((tmp_path / "executed").exists()).is_false()


def test_collect_only_mode_respects_the_invocation_timeout(
    fake_run: PytestPlugin,
    tmp_path: Path,
) -> None:
    """A timeout passed for one call bounds a hanging ``collect_only`` run.

    Args:
        fake_run: Plugin with a scripted pytest.
        tmp_path: Directory the script reports through.
    """
    (tmp_path / "mode").write_text("hangs")
    fake_run.set_options(collect_only=True, timeout=20)
    started = time.monotonic()

    result = fake_run.check(["tests"], {"timeout": 1})

    assert_that(result.timed_out).is_true()
    assert_that(result.output).contains("timed out after 1s")
    assert_that(time.monotonic() - started).is_less_than(15.0)
