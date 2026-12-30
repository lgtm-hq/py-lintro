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
    import signal, sys, threading, time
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

    if mode == "pid-1":  # A container's first process ignores a default signal.
        signal.raise_signal = lambda _signum: None
    if mode in ("sequential", "pid-1"):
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


def _expire_once(happened: Callable[[], bool], patch: pytest.MonkeyPatch) -> None:
    """Let every deadline pass once *happened* holds, however long that takes.

    Args:
        happened: The condition.
        patch: Replaces the runner's clock.
    """
    clock = SimpleNamespace(
        monotonic=lambda: time.monotonic() + (1000 if happened() else 0),
        sleep=time.sleep,
    )
    patch.setattr(process_tree, "time", clock)


@pytest.mark.parametrize("runner", list(_RUNNERS))
def test_timeout_ends_everything_a_tool_started(
    tree: _Tree,
    runner: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A timed-out tool leaves nothing running, whichever way it is called.

    Args:
        tree: Process tree under test.
        runner: Which shared runner makes the call.
        monkeypatch: Replaces the runner's clock.
    """
    _expire_once(tree.ready.exists, monkeypatch)

    with pytest.raises(subprocess.TimeoutExpired) as raised:
        _RUNNERS[runner](tree.command("quiet"))

    assert_that(raised.value.timeout).is_equal_to(60)
    assert_that(tree.grandchild_alive()).is_false()


@pytest.mark.parametrize(
    ("mode", "name"),  # By name: Windows, which skips this, has no SIGQUIT.
    [
        *product(["sequential", "pool", "watch"], ["SIGINT", "SIGTERM", "SIGQUIT"]),
        ("library-thread", "SIGINT"),
        ("pid-1", "SIGTERM"),
    ],
)
def test_a_signal_ends_lintro_and_the_tool(
    tree: _Tree,
    tmp_path: Path,
    mode: str,
    name: str,
) -> None:
    """The keys reach the terminal's foreground group, SIGTERM lintro alone.

    Args:
        tree: Process tree the tool spawns.
        tmp_path: Parent of the watched directory.
        mode: How the stand-in for lintro runs the tool.
        name: The signal.
    """
    signum = signal.Signals[name]
    folder = tmp_path / "watched"
    folder.mkdir()
    lintro = subprocess.Popen(  # nosec B603 - this interpreter, fixed script
        [sys.executable, "-c", _LINTRO, mode, str(folder), str(tree.ready)]
        # Without lintro's help, Ctrl-C ends no more than the terminal reaches.
        + tree.command("quiet" if mode == "library-thread" else "leaves-one"),
        start_new_session=True,
        stderr=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 60
        while not tree.ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert_that(tree.ready.exists()).is_true()
        if signum == signal.SIGTERM:
            lintro.send_signal(signum)
        else:
            os.killpg(lintro.pid, signum)
        lintro.wait(timeout=20)  # The tool sleeps for 60.
    finally:
        lintro.kill()
        lintro.wait()

    assert_that(tree.grandchild_alive()).is_false()
    if signum != signal.SIGINT:
        expected = 128 + signum if mode == "pid-1" else -signum
        assert_that(lintro.returncode).is_equal_to(expected)


def test_ctrl_c_while_a_finished_tool_is_cleaned_up_ends_the_rest(
    tree: _Tree,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No moment is left at which a Ctrl-C is passed on but not acted on.

    Args:
        tree: Process tree whose child exits on its own.
        monkeypatch: Presses Ctrl-C once cleanup has started.
    """
    end = process_tree._ProcessTree.end

    def pressed(self: process_tree._ProcessTree, *, kill: bool) -> None:
        # Signal 0 reaches nobody, as a Ctrl-C that the grandchild ignores.
        process_tree._CtrlCRelay(lambda _signum, _frame: None)(0, None)
        end(self, kill=kill)

    monkeypatch.setattr(process_tree._ProcessTree, "end", pressed)

    result = run_subprocess(tree.command("exits"), timeout=60)

    assert_that(result.returncode).is_equal_to(0)
    assert_that(tree.grandchild_alive()).is_false()


def test_piped_stdin_without_input_is_empty() -> None:
    """A tool that reads stdin sees its end, as ``subprocess.run`` arranges."""
    result = run_subprocess(["/bin/cat"], timeout=60, stdin=subprocess.PIPE)

    assert_that((result.returncode, result.stdout)).is_equal_to((0, ""))


def test_streaming_timeout_keeps_the_lines_so_far(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lines arrive while the tool runs, and the last newline is left out.

    Args:
        monkeypatch: Replaces the runner's clock.
    """
    seen: list[str] = []
    _expire_once(lambda: bool(seen), monkeypatch)

    with pytest.raises(subprocess.TimeoutExpired) as raised:
        run_subprocess_streaming(
            ["/bin/sh", "-c", "echo partial; exec sleep 60"],
            timeout=60,
            line_handler=seen.append,
        )

    assert_that(raised.value.output).is_equal_to("partial")


def test_failing_line_handler_loses_no_output() -> None:
    """It is called no more, and the rest is still collected."""
    seen: list[str] = []

    def fail(line: str) -> None:
        seen.append(line)
        raise ValueError(line)

    result = run_subprocess_streaming(
        ["/bin/sh", "-c", "echo one; echo two >&2"],
        timeout=60,
        line_handler=fail,
    )

    assert_that((result.stdout, seen)).is_equal_to(("one\ntwo", ["one"]))
