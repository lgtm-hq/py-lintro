"""An entry still being written is an install in progress, not tampering (#3548).

lintro stops npx on a timeout and never signals anything npx started. Such a
process can outlive npx and keep writing into the cache entry, recreating it
after lintro removed it. The next run must not refuse that entry: before it
spawns npx it takes the exclusive install lock, waits until the entry stops
changing, removes it and installs afresh. These tests drive that path with a
thread standing in for the leftover process; nothing is spawned.
"""

from __future__ import annotations

import contextlib
import os
import subprocess  # nosec B404 - TimeoutExpired only; nothing is spawned
import sys
import threading
import time
import types
from collections.abc import Iterator
from pathlib import Path

import pytest
from assertpy import assert_that
from loguru import logger

from lintro.utils import npx_call, npx_integrity
from lintro.utils.npx_call import child_timeout, npx_shell_safe_command
from lintro.utils.npx_install_lock import install_lock, shared_install_lock_now
from lintro.utils.npx_integrity import (
    NpxIntegrityError,
    WalkDeadlineError,
    await_settled,
    cache_entries,
    entry_fingerprint,
    note_own_change,
    verified_cache,
)
from tests.npx_entries import tool_package, write_npx_entry

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="ctime is change time and directory modes apply on POSIX only",
)

_SPEC = "prettier@3.9.4"
_ENTRY = "0123456789abcdef"

#: Quiet period the tests use, so a settle takes a fraction of a second.
_QUIET = 0.3


@pytest.fixture(autouse=True)
def _short_quiet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Shorten the quiet period and keep the real home out of the checks.

    Args:
        tmp_path: Temporary directory provided by pytest.
        monkeypatch: Scoped overrides.
    """
    monkeypatch.setattr(npx_integrity, "UNFINISHED_QUIET_SECONDS", _QUIET)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


@pytest.fixture
def cache(tmp_path: Path) -> Path:
    """Per-pin npm cache, resolved, with nothing in it yet.

    Args:
        tmp_path: Temporary directory provided by pytest.

    Returns:
        The cache directory.
    """
    return Path(os.path.realpath(tmp_path)) / "npx" / _SPEC


def _command(cache: Path) -> list[str]:
    """Return lintro's npx fallback shape for *cache*.

    Args:
        cache: Per-pin npm cache.

    Returns:
        The npx command.
    """
    return ["npx", "--yes", f"--cache={cache}", "--package", _SPEC, "prettier"]


def _unfinished_entry(cache: Path) -> Path:
    """Leave an entry the way a stopped install does: no ``package-lock.json``.

    Args:
        cache: Per-pin npm cache.

    Returns:
        The entry.
    """
    entry = write_npx_entry(cache, [tool_package()], name=_ENTRY)
    (entry / "package-lock.json").unlink()
    return entry


@contextlib.contextmanager
def _leftover_writer(
    entry: Path,
    cache: Path,
    *,
    seconds: float,
) -> Iterator[list[bool]]:
    """Keep writing into *entry* by absolute path, as a leftover process would.

    Each pass recreates the entry if lintro removed it and appends a line,
    then records whether a lintro run could take the install lock shared at
    that moment.

    Args:
        entry: The ``_npx`` entry.
        cache: Per-pin npm cache.
        seconds: How long to keep writing.

    Yields:
        list[bool]: One flag per write, True when the shared lock was free.
    """
    shared_free: list[bool] = []
    stop = time.monotonic() + seconds

    def write() -> None:
        while time.monotonic() < stop:
            target = entry / "node_modules" / "prettier"
            target.mkdir(parents=True, exist_ok=True)
            with (target / "postinstall.log").open("a", encoding="utf-8") as log:
                log.write("x\n")
            with shared_install_lock_now(cache) as free:
                shared_free.append(free)
            time.sleep(0.03)

    writer = threading.Thread(target=write)
    writer.start()
    try:
        yield shared_free
    finally:
        writer.join()


def test_an_entry_without_a_lockfile_is_listed_unfinished_not_refused(
    cache: Path,
) -> None:
    """The check before a spawn lists it for the caller instead of refusing.

    Args:
        cache: Per-pin npm cache.
    """
    _unfinished_entry(cache)

    state = verified_cache(cache)

    assert_that(state.unfinished).is_equal_to((_ENTRY,))
    assert_that(dict(state.entries)).is_empty()


def test_an_entry_being_written_is_awaited_then_removed_before_npx_starts(
    cache: Path,
) -> None:
    """The run waits for the writes to stop, removes the entry, runs cold.

    The writer recreates the entry each time, as a process writing by
    absolute path does. The run holds the exclusive lock throughout, so no
    other lintro run could install meanwhile.

    Args:
        cache: Per-pin npm cache.
    """
    entry = _unfinished_entry(cache)
    started = time.monotonic()
    with _leftover_writer(entry, cache, seconds=0.8) as shared_free:
        time.sleep(0.1)  # Let the first writes land before lintro looks.
        with npx_shell_safe_command(_command(cache), timeout=10.0) as argv:
            spawned_after = time.monotonic() - started
            entries_at_spawn = [e.name for e in cache_entries(cache)]
            busy = list(shared_free)
            with shared_install_lock_now(cache) as free_at_spawn:
                pass

    assert_that(argv).contains("--call")
    assert_that(spawned_after).is_greater_than_or_equal_to(0.8)
    assert_that(entries_at_spawn).is_empty()
    # The writer kept writing while the run held the exclusive lock.
    assert_that(busy).contains(False)
    # A cold run spawns with the exclusive lock held.
    assert_that(free_at_spawn).is_false()


def _waits_logged() -> tuple[list[str], int]:
    """Collect lintro's "Waiting up to" warnings while a test runs.

    Returns:
        The list the messages land in, and the loguru sink id to remove.
    """
    messages: list[str] = []
    sink = logger.add(
        lambda message: messages.append(str(message)),
        level="WARNING",
        format="{message}",
        filter=lambda record: "Waiting up to" in record["message"],
    )
    return messages, sink


def test_a_settled_unfinished_entry_costs_one_quiet_period_not_two(
    cache: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Removing the entry is lintro's own change and starts no second wait.

    The timeout leaves room for one quiet period but not two, so a second
    wait after the cleanup fails the run instead of passing slowly.

    Args:
        cache: Per-pin npm cache.
        monkeypatch: Sets a one-second quiet period.
    """
    monkeypatch.setattr(npx_integrity, "UNFINISHED_QUIET_SECONDS", 1.0)
    _unfinished_entry(cache)
    waits, sink = _waits_logged()
    try:
        with npx_shell_safe_command(_command(cache), timeout=1.6):
            entries_at_spawn = [e.name for e in cache_entries(cache)]
    finally:
        logger.remove(sink)

    assert_that(entries_at_spawn).is_empty()
    assert_that(waits).is_length(1)


def test_runs_on_a_root_lintro_just_created_do_not_wait(
    cache: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two cold runs in a row on a fresh cache never wait on ``_npx`` itself.

    The first run creates ``_npx``; with the production quiet period and a
    one-second limit, the second would fail if that counted as a write.

    Args:
        cache: Per-pin npm cache, not created yet.
        monkeypatch: Restores the production quiet period.
    """
    monkeypatch.setattr(npx_integrity, "UNFINISHED_QUIET_SECONDS", 2.0)
    waits, sink = _waits_logged()
    try:
        for _ in range(2):
            with npx_shell_safe_command(_command(cache), timeout=1.0) as argv:
                assert_that(argv).contains("--call")
    finally:
        logger.remove(sink)

    assert_that(str(cache / "_npx")).is_directory()
    assert_that(waits).is_empty()


def test_an_entry_recreated_after_lintros_own_change_is_still_seen(
    cache: Path,
) -> None:
    """Only the root's times are lintro's; a new entry below it is a write.

    Args:
        cache: Per-pin npm cache.
    """
    npx_root = cache / "_npx"
    npx_root.mkdir(parents=True)
    note_own_change(npx_root)
    (npx_root / _ENTRY / "node_modules").mkdir(parents=True)

    with pytest.raises(NpxIntegrityError, match="still being written"):
        await_settled(npx_root, time.monotonic() + 0.3, quiet=5.0)


def test_files_vanishing_mid_scan_keep_the_wait_going(cache: Path) -> None:
    """A writer creating and unlinking files is never mistaken for rest.

    Args:
        cache: Per-pin npm cache.
    """
    package = _unfinished_entry(cache) / "node_modules" / "prettier"
    stop = threading.Event()

    def churn() -> None:
        while not stop.is_set():
            names = [package / f"tmp{index}" for index in range(20)]
            for name in names:
                name.write_text("x")
            for name in names:
                name.unlink()

    writer = threading.Thread(target=churn)
    writer.start()
    started = time.monotonic()
    try:
        with pytest.raises(NpxIntegrityError, match="still being written"):
            await_settled(cache / "_npx", time.monotonic() + 0.6, quiet=2.0)
        waited = time.monotonic() - started
    finally:
        stop.set()
        writer.join()

    assert_that(waited).is_greater_than_or_equal_to(0.55)


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root ignores directory permissions",
)
def test_a_cache_the_wait_cannot_read_fails_the_run_as_incomplete(
    cache: Path,
) -> None:
    """A persistent read error is reported at once, never taken as rest.

    Args:
        cache: Per-pin npm cache.
    """
    locked = _unfinished_entry(cache) / "node_modules" / "prettier"
    locked.chmod(0o000)
    started = time.monotonic()
    try:
        with pytest.raises(NpxIntegrityError) as refusal:
            await_settled(cache / "_npx", time.monotonic() + 10.0, quiet=2.0)
    finally:
        locked.chmod(0o755)

    assert_that(time.monotonic() - started).is_less_than(2.0)
    assert_that(str(refusal.value)).contains(
        "cannot read its npm cache",
        "lintro did not run the tool",
    )


def _counting_clock(
    monkeypatch: pytest.MonkeyPatch,
    *,
    step: float,
) -> list[float]:
    """Give :mod:`lintro.utils.npx_integrity` a clock that ticks per read.

    Only that module sees it; wall-clock time and sleeping stay real.

    Args:
        monkeypatch: Scoped override of the module's ``time``.
        step: Seconds each read advances the clock.

    Returns:
        Every value the clock returned, in order.
    """
    reads: list[float] = []

    def monotonic() -> float:
        reads.append(len(reads) * step)
        return reads[-1]

    monkeypatch.setattr(
        npx_integrity,
        "time",
        types.SimpleNamespace(
            monotonic=monotonic,
            time_ns=time.time_ns,
            time=time.time,
            sleep=time.sleep,
        ),
    )
    return reads


def _wide_tree(cache: Path, count: int) -> Path:
    """Build an unfinished entry holding *count* directories.

    Args:
        cache: Per-pin npm cache.
        count: Directories to create.

    Returns:
        ``<cache>/_npx``.
    """
    entry = cache / "_npx" / _ENTRY
    for index in range(count):
        (entry / f"dir{index:03d}").mkdir(parents=True)
    return cache / "_npx"


def test_a_walk_given_a_deadline_stops_partway(
    cache: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fingerprint walk checks the deadline per item, not at the end.

    Args:
        cache: Per-pin npm cache.
        monkeypatch: Installs the counting clock.
    """
    npx_root = _wide_tree(cache, 40)
    whole = entry_fingerprint(npx_root)
    reads = _counting_clock(monkeypatch, step=1.0)

    with pytest.raises(WalkDeadlineError):
        entry_fingerprint(npx_root, deadline=5.0)

    assert_that(whole).is_length(42)
    assert_that(reads).is_length(6)


def test_a_walk_checks_the_deadline_before_opening_queued_empty_directories(
    cache: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Queued empty subdirectories cannot overrun the deadline unchecked.

    Args:
        cache: Per-pin npm cache.
        monkeypatch: Installs the counting clock and counts scandir opens.
    """
    npx_root = _wide_tree(cache, 40)
    reads = _counting_clock(monkeypatch, step=1.0)
    real_scandir = os.scandir
    opened: list[str] = []

    def counting_scandir(
        path: str,
    ) -> contextlib.AbstractContextManager[Iterator[os.DirEntry[str]]]:
        opened.append(path)
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", counting_scandir)

    with pytest.raises(WalkDeadlineError):
        entry_fingerprint(npx_root, deadline=45.0)

    # Opened _npx, _ENTRY, and only 2 of the 40 queued empty directories.
    assert_that(opened).is_length(4)
    assert_that(reads).is_length(46)


def test_the_settle_wait_cannot_overrun_its_deadline_inside_the_walk(
    cache: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A tree too big for the budget fails the wait mid-walk, as incomplete.

    The clock crosses the deadline a few items into a 40-directory walk;
    the wait must stop there rather than finish the walk first.

    Args:
        cache: Per-pin npm cache.
        monkeypatch: Installs the counting clock.
    """
    npx_root = _wide_tree(cache, 40)
    reads = _counting_clock(monkeypatch, step=1.0)

    with pytest.raises(NpxIntegrityError) as refusal:
        await_settled(npx_root, 3.0, quiet=100.0)

    assert_that(str(refusal.value)).contains(
        "still being written",
        "lintro did not run the tool",
    )
    # The walk itself stopped at the deadline, before the pass could end.
    assert_that(refusal.value.__cause__).is_instance_of(WalkDeadlineError)
    assert_that(max(reads)).is_less_than(10.0)


def test_the_repair_loop_stops_at_the_deadline_between_passes(
    cache: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pass that removed an entry does not start another past the deadline.

    The wait itself is skipped here, so only the loop's own check can end
    it; without that check the next pass would find the cache clean and
    return.

    Args:
        cache: Per-pin npm cache.
        monkeypatch: Skips the settle wait in the repair loop.
    """
    _unfinished_entry(cache)
    monkeypatch.setattr(npx_call, "await_settled", lambda *_args, **_kwargs: None)
    before = verified_cache(cache)

    with (
        install_lock(cache, shared=False, deadline=time.monotonic() + 5.0) as held,
        pytest.raises(NpxIntegrityError) as refusal,
    ):
        npx_call._settle_cold(cache, before, held, time.monotonic() - 1.0)

    assert_that(str(refusal.value)).contains(
        "kept getting unfinished installs",
        "lintro did not run the tool",
    )
    assert_that(cache_entries(cache)).is_empty()


def test_the_child_gets_only_what_the_cache_wait_left(cache: Path) -> None:
    """The child's timeout is the tool's, less the time already spent.

    Args:
        cache: Per-pin npm cache.
    """
    npx = _command(cache)
    started = time.monotonic() - 0.4

    left = child_timeout(npx, 1.0, started)

    assert_that(left).is_greater_than(0.0).is_less_than_or_equal_to(0.6)
    assert_that(child_timeout(["ruff", "check"], 1.0, started)).is_equal_to(1.0)


def test_no_child_starts_once_the_cache_wait_spent_the_timeout(
    cache: Path,
) -> None:
    """A spent budget is a timeout, raised before anything is spawned.

    Args:
        cache: Per-pin npm cache.
    """
    npx = _command(cache)

    with pytest.raises(subprocess.TimeoutExpired) as expired:
        child_timeout(npx, 1.0, time.monotonic() - 1.5)

    assert_that(expired.value.timeout).is_equal_to(1.0)
    assert_that(expired.value.cmd).is_equal_to(npx)


def test_a_broken_entry_with_a_lockfile_is_still_refused(cache: Path) -> None:
    """Only a missing lockfile reads as unfinished; tampering is refused.

    Args:
        cache: Per-pin npm cache.
    """
    entry = write_npx_entry(cache, [tool_package()], name=_ENTRY)
    (entry / "node_modules" / "prettier" / "extra.js").write_text("1\n")
    spawned: list[list[str]] = []

    with (
        pytest.raises(NpxIntegrityError, match="lintro did not run it"),
        npx_shell_safe_command(_command(cache), timeout=10.0) as argv,
    ):
        spawned.append(argv)

    assert_that(spawned).is_empty()
    assert_that([e.name for e in cache_entries(cache)]).is_equal_to([_ENTRY])


def test_writes_that_outlast_the_timeout_fail_the_run_as_incomplete(
    cache: Path,
) -> None:
    """A writer that never stops within the budget is an execution failure.

    Args:
        cache: Per-pin npm cache.
    """
    entry = _unfinished_entry(cache)
    spawned: list[list[str]] = []
    started = time.monotonic()

    with (
        _leftover_writer(entry, cache, seconds=1.5),
        pytest.raises(NpxIntegrityError) as refusal,
        npx_shell_safe_command(_command(cache), timeout=0.6) as argv,
    ):
        spawned.append(argv)

    assert_that(spawned).is_empty()
    assert_that(time.monotonic() - started).is_less_than(3.0)
    assert_that(str(refusal.value)).contains(
        "still being written",
        "lintro did not run the tool",
    )


def test_await_settled_returns_once_an_entry_disappears(cache: Path) -> None:
    """A removed entry has nothing left to settle.

    Args:
        cache: Per-pin npm cache.
    """
    started = time.monotonic()

    await_settled(cache / "_npx", time.monotonic() + 5.0, quiet=2.0)

    assert_that(time.monotonic() - started).is_less_than(0.5)


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root ignores directory permissions",
)
def test_an_unfinished_entry_lintro_cannot_remove_is_refused(cache: Path) -> None:
    """When removal fails the run is refused, never spun until the deadline.

    Args:
        cache: Per-pin npm cache.
    """
    _unfinished_entry(cache)
    npx_root = cache / "_npx"
    npx_root.chmod(0o555)
    spawned: list[list[str]] = []
    started = time.monotonic()
    try:
        with (
            pytest.raises(NpxIntegrityError) as refusal,
            npx_shell_safe_command(_command(cache), timeout=30.0) as argv,
        ):
            spawned.append(argv)
    finally:
        npx_root.chmod(0o755)

    assert_that(spawned).is_empty()
    assert_that(time.monotonic() - started).is_less_than(5.0)
    assert_that(str(refusal.value)).contains(
        "could not remove npx's unfinished install",
        str(npx_root / _ENTRY),
    )
