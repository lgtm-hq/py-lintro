"""Pytest configuration for Trivy plugin tests."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from lintro.models.core.subprocess_result import SubprocessResult
from lintro.models.core.tool_result import ToolResult
from lintro.tools.trivy.definition import TrivyPlugin

#: Captured trivy output, shared with the parser tests.
FIXTURES = Path(__file__).resolve().parents[2] / "parsers" / "trivy_fixtures"

#: What a call to ``run_trivy`` returns: the result and the command run.
RunTrivy = Callable[..., tuple[ToolResult, list[str], str]]


def held_path(fd: int) -> str:
    """Return the path of the directory a descriptor holds, as it is now.

    Args:
        fd: Directory descriptor.

    Returns:
        Its current real path.
    """
    import fcntl

    get_path = getattr(fcntl, "F_GETPATH", None)
    if get_path is not None:
        raw = fcntl.fcntl(fd, get_path, bytes(1024))
        return raw.rstrip(b"\0").decode()
    return os.readlink(f"/proc/self/fd/{fd}")


@dataclass
class Launch:
    """One recorded Trivy launch.

    Attributes:
        cmd: The command.
        cwd: Path of the held directory Trivy starts in, at launch.
        cwd_fd: Its descriptor.
        copies: Bytes of the private ``--config`` and ``--ignorefile``
            copies, by flag, read at launch.
    """

    cmd: list[str]
    cwd: str
    cwd_fd: int | None
    copies: dict[str, bytes] = field(default_factory=dict)


def record_launch(
    launches: list[Launch],
    result: Callable[[], SubprocessResult],
) -> Callable[..., SubprocessResult]:
    """Return a ``_run_subprocess_result`` stand-in that records each launch.

    Args:
        launches: Where launches are recorded.
        result: Produces each call's process result.

    Returns:
        The stand-in.
    """

    def _run(cmd: list[str], **kwargs: Any) -> SubprocessResult:
        fd = kwargs.get("cwd_fd")
        copies: dict[str, bytes] = {
            flag: Path(cmd[cmd.index(flag) + 1]).read_bytes()
            for flag in ("--config", "--ignorefile")
            if flag in cmd
        }
        launches.append(
            Launch(
                cmd=list(cmd),
                cwd=held_path(fd) if fd is not None else str(kwargs.get("cwd", "")),
                cwd_fd=fd,
                copies=copies,
            ),
        )
        return result()

    return _run


@pytest.fixture
def trivy_plugin() -> Iterator[TrivyPlugin]:
    """Provide a TrivyPlugin with the version check bypassed.

    Yields:
        TrivyPlugin: A plugin instance.
    """
    with patch(
        "lintro.tools.trivy.definition.verify_tool_version",
        return_value=None,
    ):
        yield TrivyPlugin()


@pytest.fixture
def real_report() -> str:
    """Return a captured Trivy report with findings and suppressions.

    Returns:
        The report text.
    """
    return (FIXTURES / "fs_report.json").read_text(encoding="utf-8")


@pytest.fixture
def run_trivy(trivy_plugin: TrivyPlugin, tmp_path: Path) -> RunTrivy:
    """Run the plugin against ``tmp_path`` with a canned Trivy process.

    Args:
        trivy_plugin: Plugin under test.
        tmp_path: Directory to scan.

    Returns:
        A function taking ``stdout``, ``stderr`` and ``returncode`` and
        returning the result, the command and the directory Trivy starts
        in.
    """

    def _run(
        stdout: str = "",
        stderr: str = "",
        returncode: int = 0,
        paths: list[str] | None = None,
    ) -> tuple[ToolResult, list[str], str]:
        proc = SubprocessResult(
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
            output=stdout + stderr,
        )
        launches: list[Launch] = []
        with patch.object(
            trivy_plugin,
            "_run_subprocess_result",
            side_effect=record_launch(launches, lambda: proc),
        ):
            result = trivy_plugin.check(paths or [str(tmp_path)], {})
        if not launches:
            return result, [], ""
        return result, launches[-1].cmd, launches[-1].cwd

    return _run
