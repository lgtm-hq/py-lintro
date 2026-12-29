"""A missing OSV-Scanner with nothing to scan must not report a failure to start."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.models.core.tool_result import ToolResult
from lintro.tools.osv_scanner.definition import OsvScannerPlugin


@pytest.fixture
def gate() -> ToolResult:
    """Build the version gate's result for a missing scanner.

    Returns:
        ToolResult: A non-strict unavailable result.
    """
    return ToolResult(
        name="osv_scanner",
        success=True,
        unavailable_reason="not found in PATH",
        inspected_files=False,
    )


@pytest.fixture
def missing_scanner(gate: ToolResult) -> Iterator[OsvScannerPlugin]:
    """Provide a plugin whose version gate reports the scanner as missing.

    Args:
        gate: The version gate's result.

    Yields:
        OsvScannerPlugin: The plugin.
    """
    with patch(
        "lintro.tools.osv_scanner.definition.verify_tool_version",
        return_value=gate,
    ):
        yield OsvScannerPlugin()


@pytest.mark.parametrize("name", ["LICENSE", "notes.txt", ".gitignore", "app.py"])
def test_file_without_a_package_source_is_no_files(
    name: str,
    missing_scanner: OsvScannerPlugin,
    tmp_path: Path,
) -> None:
    """Only the named files count, not lockfiles elsewhere in the project.

    Args:
        name: File to check.
        missing_scanner: Plugin without a scanner.
        tmp_path: Project directory holding an unrelated lockfile.
    """
    (tmp_path / "uv.lock").write_text("version = 1\n")
    (tmp_path / name).write_text("x\n")

    result = missing_scanner.check([str(tmp_path / name)], {})

    assert_that(result.no_files).is_true()
    assert_that(result.unavailable).is_false()


@pytest.mark.parametrize(
    "name",
    ["uv.lock", "requirements-dev.txt", "package-lock.json", "app.cdx.json"],
)
@pytest.mark.parametrize("scan_directory", [False, True], ids=["file", "directory"])
def test_package_source_keeps_the_unavailable_result(
    name: str,
    scan_directory: bool,
    missing_scanner: OsvScannerPlugin,
    gate: ToolResult,
    tmp_path: Path,
) -> None:
    """A lockfile, manifest or SBOM is work the missing scanner did not do.

    Args:
        name: Package source to check.
        scan_directory: Whether the directory is passed instead of the file.
        missing_scanner: Plugin without a scanner.
        gate: The version gate's result.
        tmp_path: Project directory.
    """
    (tmp_path / name).write_text("x\n")
    target = tmp_path if scan_directory else tmp_path / name

    assert_that(missing_scanner.check([str(target)], {})).is_same_as(gate)


def test_gate_that_fails_the_run_is_kept(tmp_path: Path) -> None:
    """Strict mode and a refused scanner keep their failure on any file.

    Args:
        tmp_path: Project directory.
    """
    refused = ToolResult(
        name="osv_scanner",
        success=False,
        unavailable_reason="known-bad version",
        inspected_files=False,
    )
    (tmp_path / "notes.txt").write_text("x\n")

    with patch(
        "lintro.tools.osv_scanner.definition.verify_tool_version",
        return_value=refused,
    ):
        result = OsvScannerPlugin().check([str(tmp_path / "notes.txt")], {})

    assert_that(result).is_same_as(refused)
