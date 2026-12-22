"""Pytest configuration for Trivy plugin tests."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import patch

import pytest

from lintro.models.core.subprocess_result import SubprocessResult
from lintro.models.core.tool_result import ToolResult
from lintro.tools.trivy.definition import TrivyPlugin

#: Captured trivy 0.77.0 output, shared with the parser tests.
FIXTURES = Path(__file__).resolve().parents[2] / "parsers" / "trivy_fixtures"

#: What a call to ``run_trivy`` returns: the result and the command run.
RunTrivy = Callable[..., tuple[ToolResult, list[str], str]]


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
        returning the result, the command and the working directory.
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
        with patch.object(
            trivy_plugin,
            "_run_subprocess_result",
            return_value=proc,
        ) as mocked:
            result = trivy_plugin.check(paths or [str(tmp_path)], {})
        args = mocked.call_args
        cmd = list(args.args[0]) if args else []
        cwd = str(args.kwargs.get("cwd", "")) if args else ""
        return result, cmd, cwd

    return _run
