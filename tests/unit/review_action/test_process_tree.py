"""Round 2 supervision: the deadline stops the whole review tree (r4941053381)."""

from __future__ import annotations

import os
import sys
import textwrap
import time
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

from actions.review import review

#: A leader that exits on TERM, with a TERM-ignoring child in its own group
#: and a TERM-ignoring grandchild in a session of its own, as an agent CLI
#: started by ``cli_transport`` (``start_new_session=True``) would be.
TOPOLOGY = textwrap.dedent(
    """\
    import os, signal, subprocess, sys, time
    stubborn = (
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN);"
        " time.sleep(600)"
    )
    same_group = subprocess.Popen([sys.executable, "-c", stubborn])
    own_session = subprocess.Popen(
        [sys.executable, "-c", stubborn], start_new_session=True,
    )
    pids = [os.getpid(), same_group.pid, own_session.pid]
    with open(sys.argv[1], "w") as handle:
        handle.write(" ".join(map(str, pids)))
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    time.sleep(600)
    """,
)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _start(tmp_path: Path) -> tuple[Any, list[int]]:
    script = tmp_path / "topology.py"
    script.write_text(TOPOLOGY)
    pids_file = tmp_path / "pids"
    process = review.spawn(
        [sys.executable, str(script), str(pids_file)],
        cwd=tmp_path,
        env={"PATH": os.environ.get("PATH", "")},
        session=True,
        quiet=True,
    )
    deadline = time.monotonic() + 20
    while not pids_file.exists() or len(pids_file.read_text().split()) < 3:
        assert_that(time.monotonic()).is_less_than(deadline)
        time.sleep(0.05)
    return process, [int(pid) for pid in pids_file.read_text().split()]


def _wait_dead(pids: list[int]) -> list[int]:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and any(_alive(pid) for pid in pids):
        time.sleep(0.1)
    return [pid for pid in pids if _alive(pid)]


@pytest.mark.skipif(not Path("/bin/ps").exists(), reason="needs /bin/ps")
def test_stop_tree_kills_children_in_other_groups_and_sessions(
    tmp_path: Path,
) -> None:
    """The leader exits on TERM; both stubborn descendants still die."""
    process, pids = _start(tmp_path)
    try:
        review.stop_tree(process, tmp_path, grace=1)
    finally:
        survivors = _wait_dead(pids)
        for pid in survivors:
            os.kill(pid, 9)
    assert_that(survivors).is_empty()
    assert_that(process.returncode).is_not_none()


@pytest.mark.skipif(not Path("/bin/ps").exists(), reason="needs /bin/ps")
def test_supervise_deadline_stops_the_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The deadline path, not only an explicit stop, reaches the whole tree."""
    monkeypatch.setattr(review, "_KILL_GRACE_SECONDS", 1)
    process, pids = _start(tmp_path)
    try:
        outcome = review.supervise(process, tmp_path, seconds=1)
    finally:
        survivors = _wait_dead(pids)
        for pid in survivors:
            os.kill(pid, 9)
    assert_that(outcome).is_equal_to("timeout")
    assert_that(survivors).is_empty()
