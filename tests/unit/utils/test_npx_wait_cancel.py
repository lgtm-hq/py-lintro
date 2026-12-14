"""An interrupted parallel run ends the npx waits in its workers at once (#3543).

Ctrl-C reaches the main thread only. A worker waiting for lintro's install
lock, npm's lock or a settling cache stops when its dispatch's interruption
event (:mod:`lintro.utils.wait_cancel`) is set, and reports an incomplete
run. Each test holds the wait open far longer than it may take, starts it in
a thread bound to its own event, sets that event once the worker is pausing,
and requires the thread to end well inside a second.
"""

from __future__ import annotations

import math
import os
import threading
import time
import types
from collections.abc import Callable
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.tools.core.npx_cache import npx_cache_dir
from lintro.utils import file_cache, npx_install_lock, npx_integrity
from lintro.utils.npx_call import npx_shell_safe_command
from lintro.utils.npx_install_lock import (
    NpxInstallLockTimeoutError,
    install_lock,
    install_lock_path,
)
from lintro.utils.npx_integrity import (
    NPM_LOCK_NAME,
    NpxIntegrityError,
    await_settled,
    verified_cache,
)
from lintro.utils.wait_cancel import pause, run_cancellable, waits_cancelled
from tests.npx_entries import tool_package, write_npx_entry

_SPEC = "prettier@3.9.4"

#: How long each wait would last without the interruption.
_LONG = 60.0

#: How long a woken worker may take to finish.
_PROMPT = 1.0


@pytest.fixture
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Lintro's per-pin cache for prettier, under a private cache root and HOME.

    Args:
        tmp_path: Temporary directory provided by pytest.
        monkeypatch: Scoped override of lintro's cache root and ``HOME``.

    Returns:
        The per-pin cache directory, resolved, not yet created.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(
        file_cache,
        "CACHE_DIR",
        Path(os.path.realpath(tmp_path)) / "lintro-cache",
    )
    return npx_cache_dir(_SPEC)


def _command(cache: Path) -> list[str]:
    """Return lintro's npx fallback shape for *cache*.

    Args:
        cache: Per-pin npm cache.

    Returns:
        The npx command.
    """
    return ["npx", "--yes", f"--cache={cache}", "--package", _SPEC, "prettier"]


def _pausing(
    monkeypatch: pytest.MonkeyPatch,
    module: types.ModuleType,
) -> threading.Event:
    """Report when *module* first pauses, by wrapping its real ``pause``.

    Args:
        monkeypatch: Scoped override of the module's ``pause``.
        module: The module whose wait the test interrupts.

    Returns:
        Set once the wait has begun pausing.
    """
    pausing = threading.Event()

    def recorded(seconds: float) -> bool:
        pausing.set()
        return pause(seconds)

    monkeypatch.setattr(module, "pause", recorded)
    return pausing


def _interrupt_wait(
    wait: Callable[[], object],
    pausing: threading.Event,
) -> tuple[BaseException | None, float]:
    """Run *wait* in a worker, interrupt it once it pauses, and time the end.

    Args:
        wait: The waiting call, as a worker of a parallel run makes it.
        pausing: Set by the wait's first pause.

    Returns:
        What the worker raised, and the seconds from the interruption to the
        worker's end.
    """
    raised: list[BaseException] = []
    cancel = threading.Event()

    def worker() -> None:
        try:
            run_cancellable(cancel, wait)
        except BaseException as exc:
            raised.append(exc)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    assert_that(pausing.wait(timeout=10)).described_as("worker waits").is_true()
    interrupted = time.monotonic()
    cancel.set()
    thread.join(timeout=_LONG / 4)
    ended = time.monotonic() - interrupted
    assert_that(thread.is_alive()).described_as("worker still waiting").is_false()
    return (raised[0] if raised else None), ended


def test_an_interrupt_ends_a_wait_for_another_runs_install_at_once(
    cache: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A worker waiting for another run's first install stops, incomplete.

    Args:
        cache: Per-pin npm cache, cold.
        monkeypatch: Scoped override of the lock module's pause.
    """
    pausing = _pausing(monkeypatch, npx_install_lock)

    def spawn() -> None:
        with npx_shell_safe_command(_command(cache), timeout=_LONG):
            pytest.fail("npx would have spawned after the interruption")

    with install_lock(cache, shared=False, deadline=math.inf) as held:
        raised, ended = _interrupt_wait(spawn, pausing)
        held.check()

    assert_that(ended).is_less_than(_PROMPT)
    assert_that(raised).is_instance_of(NpxInstallLockTimeoutError)
    assert_that(raised).is_instance_of(NpxIntegrityError)
    assert_that(str(raised)).contains(
        "interrupted",
        str(install_lock_path(cache)),
        "findings are incomplete",
    )
    # The worker took nothing with it: the lock is free for the next run.
    with install_lock(cache, shared=False, deadline=time.monotonic()) as free:
        free.check()


def test_an_interrupt_ends_the_settle_wait_at_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A worker waiting for writes into the cache to stop gives up at once.

    Args:
        tmp_path: Temporary directory provided by pytest.
        monkeypatch: Scoped override of the integrity module's pause.
    """
    npx_root = tmp_path / "_npx"
    (npx_root / "entry").mkdir(parents=True)
    (npx_root / "entry" / "package.json").write_text("{}", encoding="utf-8")
    pausing = _pausing(monkeypatch, npx_integrity)

    raised, ended = _interrupt_wait(
        lambda: await_settled(npx_root, time.monotonic() + _LONG, quiet=_LONG),
        pausing,
    )

    assert_that(ended).is_less_than(_PROMPT)
    assert_that(raised).is_instance_of(NpxIntegrityError)
    assert_that(str(raised)).contains(
        "interrupted",
        str(npx_root),
        "findings are incomplete",
    )


def test_an_interrupt_ends_a_wait_for_npms_lock_at_once(
    cache: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A worker waiting for npm's lock on an entry gives up at once.

    Args:
        cache: Per-pin npm cache.
        monkeypatch: Scoped override of the integrity module's pause.
    """
    entry = write_npx_entry(cache, [tool_package()])
    (entry / NPM_LOCK_NAME).mkdir()
    pausing = _pausing(monkeypatch, npx_integrity)

    raised, ended = _interrupt_wait(
        lambda: verified_cache(cache, timeout=_LONG),
        pausing,
    )

    assert_that(ended).is_less_than(_PROMPT)
    assert_that(raised).is_instance_of(NpxIntegrityError)
    assert_that(str(raised)).contains("interrupted", NPM_LOCK_NAME)


def test_without_an_interrupt_a_lock_wait_runs_to_its_deadline(cache: Path) -> None:
    """A sequential run, with no dispatch bound, waits as before.

    Args:
        cache: Per-pin npm cache, cold.
    """
    assert_that(waits_cancelled()).is_false()
    started = time.monotonic()
    with (
        install_lock(cache, shared=False, deadline=math.inf),
        pytest.raises(NpxInstallLockTimeoutError) as caught,
        install_lock(cache, shared=True, deadline=started + 0.3),
    ):
        pytest.fail("the lock was taken while another holder had it")

    assert_that(time.monotonic() - started).is_greater_than_or_equal_to(0.3)
    assert_that(str(caught.value)).contains("still installing")
    assert_that(str(caught.value)).does_not_contain("interrupted")


def test_pause_wakes_only_for_the_dispatch_it_runs_in() -> None:
    """Unbound, ``pause`` sleeps in full; bound, it wakes for its own event."""
    started = time.monotonic()
    assert_that(pause(0.02)).is_false()
    assert_that(time.monotonic() - started).is_greater_than_or_equal_to(0.02)

    interrupted, other = threading.Event(), threading.Event()
    interrupted.set()

    started = time.monotonic()
    assert_that(run_cancellable(interrupted, pause, _LONG)).is_true()
    assert_that(time.monotonic() - started).is_less_than(_PROMPT)
    assert_that(run_cancellable(other, pause, 0.01)).is_false()
    # The binding ends with the call.
    assert_that(waits_cancelled()).is_false()
