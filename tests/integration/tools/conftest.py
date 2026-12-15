"""Shared fixtures for the per-tool integration tests."""

from __future__ import annotations

import shutil
import tempfile
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest


@pytest.fixture
def registry_requests(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[list[str]]:
    """Point every package-registry setting at a local server that records hits.

    Package resolution at lint time must never reach a registry. Asserting an
    empty request list proves that whether or not the runner has network, which
    an offline-only check cannot: with egress blocked a failed auto-install
    quietly falls back to the bundled copy, hiding the very fetch under test.
    bun's and npm's package caches are emptied so no earlier download can
    answer instead.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path_factory: Pytest temp-path factory for the empty caches.

    Yields:
        list[str]: The request paths the server has received, appended to as
            they arrive.
    """
    requests: list[str] = []

    class _Recorder(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            requests.append(self.path)
            self.send_error(404)

        do_HEAD = do_GET  # noqa: N815 - stdlib handler hook name

        def log_message(self, format: str, *args: object) -> None:
            """Silence the per-request stderr line."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    registry = f"http://127.0.0.1:{server.server_port}/"
    for name in ("BUN_CONFIG_REGISTRY", "npm_config_registry", "NPM_CONFIG_REGISTRY"):
        monkeypatch.setenv(name, registry)
    for name, prefix in (
        ("BUN_INSTALL_CACHE_DIR", "empty-bun-cache"),
        ("npm_config_cache", "empty-npm-cache"),
    ):
        monkeypatch.setenv(name, str(tmp_path_factory.mktemp(prefix)))
    try:
        yield requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def shared_tmp() -> Iterator[Path]:
    """Create a scratch directory any uid can use.

    pytest's ``tmp_path`` lives under a 0700 directory, which a dropped uid
    cannot enter.

    Yields:
        Path: A world-accessible directory, removed afterwards.
    """
    path = Path(tempfile.mkdtemp(prefix="lintro-shared-"))
    path.chmod(0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)
