"""The shared runner ends all a tool started, and Ctrl-C still reaches it (#3980)."""

from __future__ import annotations

import os
import signal
import subprocess  # nosec B404 - runs this interpreter with fixed scripts
import sys
import textwrap
import time
from collections.abc import Callable
from itertools import product
from pathlib import Path
from types import SimpleNamespace

import pytest
from assertpy import assert_that

from lintro.plugins.subprocess_executor import (
    run_subprocess,
    run_subprocess_streaming,
)
from lintro.utils import process_tree
from tests.unit.utils.test_process_tree import _Tree, posix_only
from tests.unit.utils.test_process_tree import tree as tree

pytestmark = posix_only

_RUNNERS: dict[str, Callable[[list[str]], object]] = {
    "captured": lambda cmd: run_subprocess(cmd, timeout=60),
    "stdin": lambda cmd: run_subprocess(cmd, timeout=60, input_bytes=b"text\n"),
    "streaming": lambda cmd: run_subprocess_streaming(cmd, timeout=60),
}

#: Runs one tool the way a real caller of the shared runner does.
_LINTRO = textwrap.dedent(
    """
    import sys, threading, time
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path

    from lintro.plugins.subprocess_executor import run_subprocess
    from lintro.utils.process_tree import killing_trees_on_termination
    from lintro.watch.watcher import watch_paths

    mode, folder, ready, command = sys.argv[1], *map(Path, sys.argv[2:4]), sys.argv[4:]

    def tool(_batch=None):
        if not ready.exists():  # Later file events start nothing.
            run_subprocess(command, timeout=60)

    def touch():  # Until one event is seen: the observer starts in its own time.
        while not ready.exists():
            (folder / "a.py").write_text(str(time.monotonic()))
            time.sleep(0.2)

    if mode == "sequential":
        with killing_trees_on_termination():
            tool()
    elif mode == "pool":  # Parallel tools, or one tool with its own pool.
        with killing_trees_on_termination(), ThreadPoolExecutor(1) as pool:
            pool.submit(tool).result()
    elif mode == "library-thread":  # Nothing here can pass Ctrl-C on.
        with ThreadPoolExecutor(1) as pool:
            pool.submit(tool).result()
    elif mode == "watch":
        threading.Thread(target=touch, daemon=True).start()
        watch_paths([str(folder)], on_batch=tool, debounce_ms=50)
    """,
)


@pytest.mark.parametrize("runner", list(_RUNNERS))
def test_timeout_ends_everything_a_tool_started(
    tree: _Tree,
    runner: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A timed-out tool leaves nothing running, whichever way it is called.

    The deadline passes once the grandchild runs, however long that takes.

    Args:
        tree: Process tree under test.
        runner: Which shared runner makes the call.
        monkeypatch: Replaces the runner's clock.
    """

    def now() -> float:
        return time.monotonic() + (1000 if tree.ready.exists() else 0)

    clock = SimpleNamespace(monotonic=now, sleep=time.sleep)
    monkeypatch.setattr(process_tree, "time", clock)

    with pytest.raises(subprocess.TimeoutExpired) as raised:
        _RUNNERS[runner](tree.command("quiet"))

    assert_that(raised.value.timeout).is_equal_to(60)
    assert_that(tree.grandchild_alive()).is_false()


@pytest.mark.parametrize(
    ("mode", "signum"),
    [
        *product(["sequential", "pool", "watch"], [signal.SIGINT, signal.SIGTERM]),
        ("library-thread", signal.SIGINT),
    ],
)
def test_a_signal_ends_lintro_and_the_tool(
    tree: _Tree,
    tmp_path: Path,
    mode: str,
    signum: signal.Signals,
) -> None:
    """Ctrl-C goes to the terminal's foreground group, SIGTERM to lintro alone.

    Args:
        tree: Process tree the tool spawns.
        tmp_path: Parent of the watched directory.
        mode: How the stand-in for lintro runs the tool.
        signum: The signal.
    """
    folder = tmp_path / "watched"
    folder.mkdir()
    lintro = subprocess.Popen(  # nosec B603 - this interpreter, fixed script
        [sys.executable, "-c", _LINTRO, mode, str(folder), str(tree.ready)]
        + tree.command("quiet"),
        start_new_session=True,
        stderr=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 60
        while not tree.ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert_that(tree.ready.exists()).is_true()
        if signum == signal.SIGINT:
            os.killpg(lintro.pid, signum)
        else:
            lintro.send_signal(signum)
        lintro.wait(timeout=20)  # The tool sleeps for 60.
    finally:
        lintro.kill()
        lintro.wait()

    assert_that(tree.grandchild_alive()).is_false()


def test_streaming_hands_over_lines_as_they_come(tmp_path: Path) -> None:
    """The tool prints its second line only after lintro handled the first.

    Args:
        tmp_path: Directory for the file that says so.
    """
    seen: list[str] = []
    handled = tmp_path / "handled"

    def handle(line: str) -> None:
        seen.append(line)
        handled.touch()

    script = (
        "import pathlib, sys, time; print('one', flush=True)\n"
        "while not pathlib.Path(sys.argv[1]).exists(): time.sleep(0.01)\n"
        "sys.stderr.write('two')"
    )

    result = run_subprocess_streaming(
        [sys.executable, "-c", script, str(handled)],
        timeout=60,
        line_handler=handle,
    )

    assert_that(result.stdout).is_equal_to("one\ntwo")
    assert_that(seen).is_equal_to(["one", "two"])
