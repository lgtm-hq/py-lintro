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
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.utils import npx_integrity
from lintro.utils.npx_call import npx_shell_safe_command
from lintro.utils.npx_install_lock import shared_install_lock_now
from lintro.utils.npx_integrity import (
    NpxIntegrityError,
    await_settled,
    cache_entries,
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


def test_a_settled_unfinished_entry_goes_without_a_long_wait(cache: Path) -> None:
    """An entry nothing writes into is removed after one quiet period.

    Args:
        cache: Per-pin npm cache.
    """
    _unfinished_entry(cache)
    started = time.monotonic()

    with npx_shell_safe_command(_command(cache), timeout=10.0):
        entries_at_spawn = [e.name for e in cache_entries(cache)]
        waited = time.monotonic() - started

    assert_that(entries_at_spawn).is_empty()
    assert_that(waited).is_less_than(_QUIET + 2.0)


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

    await_settled(cache / "_npx", time.monotonic() + 5.0)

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
