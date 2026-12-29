"""Lifecycle checks for the review action's loopback server."""

from __future__ import annotations

import threading
from http.server import ThreadingHTTPServer
from unittest.mock import Mock

import pytest
from assertpy import assert_that

from tests.unit.review_action import harness


def test_idle_server_stops_and_releases_its_socket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check the idle wait and cleanup without timing a shared runner.

    Args:
        monkeypatch: Record how the real server was started.
    """
    starts: list[tuple[ThreadingHTTPServer, threading.Thread, float, Mock]] = []

    class ObservedServer(ThreadingHTTPServer):
        """Keep the real request loop and record its shutdown polling interval."""

        def serve_forever(self, poll_interval: float = 0.5) -> None:
            """Run the loop with the interval supplied by the harness.

            Args:
                poll_interval: Maximum idle wait between shutdown checks.
            """
            # A fast thread can exit before the assertion even without a join.
            thread = threading.current_thread()
            join = Mock(wraps=thread.join)
            monkeypatch.setattr(thread, "join", join)
            starts.append((self, thread, poll_interval, join))
            super().serve_forever(poll_interval=poll_interval)

    monkeypatch.setattr(harness, "ThreadingHTTPServer", ObservedServer)
    endpoint = harness.serve(harness.FakeGitHub(head_sha=harness.sha("head")))
    next(endpoint)
    with pytest.raises(StopIteration):
        next(endpoint)

    assert_that(starts).is_length(1)
    server, thread, interval, join = starts[0]
    assert_that(join.called).is_true()
    assert_that(thread.is_alive()).is_false()
    assert_that(server.fileno()).is_equal_to(-1)
    assert_that(interval).is_greater_than(0).is_less_than_or_equal_to(0.05)
