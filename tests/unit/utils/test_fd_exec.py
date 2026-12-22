"""Starting a tool inside a directory held by descriptor (#423, Trivy).

The tool is started through a launcher process that receives the descriptor
with ``pass_fds``, enters it with ``fchdir`` and replaces itself with the
tool, so no Python code runs between fork and exec in lintro's threaded
process.
"""

from __future__ import annotations

import os
import subprocess  # nosec B404 - runs the launcher under test, shell=False
import sys
import time
from pathlib import Path

import pytest
from assertpy import assert_that

import lintro.utils.fd_exec as fd_exec
from lintro.plugins.subprocess_executor import SubprocessResult, run_subprocess
from lintro.utils.fd_exec import passing_fds

pytestmark = pytest.mark.skipif(
    not hasattr(os, "fchdir"),
    reason="POSIX only",
)

#: Program that prints the device and inode of its working directory.
_PRINT_CWD = "import os; s = os.stat('.'); print(s.st_dev, s.st_ino)"

_REPO = Path(__file__).resolve().parents[3]


def _run(fd: int, cmd: list[str], timeout: float = 30) -> SubprocessResult:
    """Run ``cmd`` in the held directory through the interpreter launcher.

    Args:
        fd: Descriptor of the held directory.
        cmd: The program.
        timeout: Seconds before it is stopped.

    Returns:
        The finished launcher.
    """
    launch = fd_exec.launcher_command(fd, cmd, compiled=False)
    with passing_fds((fd,)):
        return run_subprocess(launch, timeout)


def test_program_starts_in_the_held_directory_after_a_swap(tmp_path: Path) -> None:
    """Names above and at the held directory change; the program does not move.

    Args:
        tmp_path: Temporary directory.
    """
    base = tmp_path.resolve()
    held = base / "parent" / "scan"
    held.mkdir(parents=True)
    (base / "other" / "scan").mkdir(parents=True)
    expected = os.stat(held)
    fd = os.open(held, os.O_RDONLY | os.O_DIRECTORY)
    try:
        (base / "parent").rename(base / "parent-old")
        (base / "parent").symlink_to(base / "other", target_is_directory=True)
        result = _run(fd, [sys.executable, "-c", _PRINT_CWD])
    finally:
        os.close(fd)

    assert_that(result.returncode).is_equal_to(0)
    assert_that(result.stdout.split()).is_equal_to(
        [str(expected.st_dev), str(expected.st_ino)],
    )


def test_program_does_not_inherit_the_held_descriptor(tmp_path: Path) -> None:
    """The launcher closes the descriptor before it becomes the program.

    Args:
        tmp_path: Temporary directory.
    """
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        result = _run(fd, [sys.executable, "-c", f"import os; os.fstat({fd})"])
    finally:
        os.close(fd)

    assert_that(result.returncode).is_not_equal_to(0)
    assert_that(result.stderr).contains("Bad file descriptor")


def test_launcher_becomes_the_program(tmp_path: Path) -> None:
    """The program keeps the launcher's process id and exit status.

    Args:
        tmp_path: Temporary directory.
    """
    script = "import os, sys; print(os.getpid()); sys.exit(7)"
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        launch = fd_exec.launcher_command(
            fd,
            [sys.executable, "-c", script],
            compiled=False,
        )
        proc = subprocess.Popen(  # nosec B603 - fixed argv, shell=False
            launch,
            pass_fds=(fd,),
            stdout=subprocess.PIPE,
            text=True,
        )
        out, _ = proc.communicate(timeout=30)
    finally:
        os.close(fd)

    assert_that(proc.returncode).is_equal_to(7)
    assert_that(out.strip()).is_equal_to(str(proc.pid))


def test_timeout_kills_the_program_itself(tmp_path: Path) -> None:
    """A timeout stops the program, not only a wrapper around it.

    Args:
        tmp_path: Temporary directory.
    """
    pid_file = tmp_path / "pid"
    script = (
        f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); "
        "time.sleep(60)"
    )
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            _run(fd, [sys.executable, "-c", script], timeout=3)
    finally:
        os.close(fd)

    pid = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    alive = True
    while alive and time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            alive = False
        else:
            time.sleep(0.1)
    assert_that(alive).is_false()


def test_missing_program_exits_127(tmp_path: Path) -> None:
    """A program that cannot be started is named, with a shell's status.

    Args:
        tmp_path: Temporary directory.
    """
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        result = _run(fd, ["lintro-no-such-program-423"])
    finally:
        os.close(fd)

    assert_that(result.returncode).is_equal_to(127)
    assert_that(result.stderr).contains("cannot run lintro-no-such-program-423")


def test_compiled_entry_matches_the_interpreter_launcher(tmp_path: Path) -> None:
    """The binary's entry point runs the same launcher as ``python -c``.

    ``python -m lintro`` runs ``lintro/__main__.py``, the compiled binary's
    entry point, with the argument a compiled binary gets.

    Args:
        tmp_path: Temporary directory.
    """
    expected = os.stat(tmp_path)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with passing_fds((fd,)):
            result = run_subprocess(
                [
                    sys.executable,
                    "-m",
                    "lintro",
                    fd_exec.LAUNCH_ARG,
                    str(fd),
                    "--",
                    sys.executable,
                    "-c",
                    _PRINT_CWD,
                ],
                30,
                cwd=str(_REPO),
            )
    finally:
        os.close(fd)

    assert_that(result.returncode).is_equal_to(0)
    assert_that(result.stdout.split()).is_equal_to(
        [str(expected.st_dev), str(expected.st_ino)],
    )


def test_compiled_binary_launches_itself() -> None:
    """A compiled binary has no ``-c``; it runs itself as the launcher."""
    launch = fd_exec.launcher_command(5, ["trivy", "fs", "."], compiled=True)

    assert_that(launch).is_equal_to(
        [sys.executable, fd_exec.LAUNCH_ARG, "5", "--", "trivy", "fs", "."],
    )


def test_no_code_runs_between_fork_and_exec() -> None:
    """No lintro subprocess call installs a ``preexec_fn``."""
    sources = (_REPO / "lintro").rglob("*.py")
    users = [p for p in sources if "preexec_fn" in p.read_text(encoding="utf-8")]

    assert_that(users).is_empty()


def test_descriptors_are_handed_on_only_inside_the_block(tmp_path: Path) -> None:
    """Outside ``passing_fds`` a spawn hands no descriptor on, as before.

    Args:
        tmp_path: Temporary directory.
    """
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    probe = [sys.executable, "-c", f"import os; os.fstat({fd})"]
    try:
        with passing_fds((fd,)):
            inside = run_subprocess(probe, 30)
        outside = run_subprocess(probe, 30)
    finally:
        os.close(fd)

    assert_that(inside.returncode).is_equal_to(0)
    assert_that(outside.returncode).is_not_equal_to(0)
