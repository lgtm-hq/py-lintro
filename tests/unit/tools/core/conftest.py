"""Fixtures for tools/core tests."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from loguru import logger

from lintro.tools.core.install_strategies import node_project
from lintro.tools.core.install_strategies.node_project import (
    YARN_COREPACK_CHECK_SKIP_VARS,
)


@pytest.fixture
def isolated_yarn_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Make Yarn 1's ``packageManager`` lookup depend on ``tmp_path`` alone.

    Yarn reads the nearest field all the way to the filesystem root, so a
    ``package.json`` above pytest's temporary directory, or ``COREPACK_ROOT``
    in the environment, would change what a test sees. This clears both skip
    variables and ends the upward walk at ``tmp_path``.

    Args:
        tmp_path: Pytest's built-in temporary path fixture.
        monkeypatch: Pytest monkeypatch fixture.
    """
    for name in YARN_COREPACK_CHECK_SKIP_VARS:
        monkeypatch.delenv(name, raising=False)

    def bounded(directory: Path) -> tuple[Path, ...]:
        chain = (directory, *directory.parents)
        if tmp_path not in chain:
            return (directory,)
        return chain[: chain.index(tmp_path) + 1]

    monkeypatch.setattr(node_project, "_yarn_search_dirs", bounded)


@pytest.fixture
def logged_warnings() -> Generator[list[str], None, None]:
    """Collect loguru WARNING-level messages emitted during a test.

    Yields:
        list[str]: Messages logged at WARNING or above.
    """
    messages: list[str] = []
    sink_id = logger.add(
        lambda message: messages.append(str(message).strip()),
        level="WARNING",
        format="{message}",
    )
    try:
        yield messages
    finally:
        logger.remove(sink_id)


@pytest.fixture
def temp_python_file(tmp_path: Path) -> Path:
    """Create a temporary Python file with long lines for testing.

    Args:
        tmp_path: Pytest's built-in temporary path fixture.

    Returns:
        Path: Path to the temporary Python file.
    """
    file_path = tmp_path / "test_file.py"
    # Create a file with lines of varying lengths
    # NOTE: Long lines below are intentional test data for E501 detection
    content = '''"""Test module."""

x = 1
y = 2

# This is a long comment line that definitely exceeds the 88 character limit and should trigger E501 detection
long_string = "This is a very long string literal that definitely exceeds the 88 character limit for testing purposes"
'''
    file_path.write_text(content)
    return file_path
