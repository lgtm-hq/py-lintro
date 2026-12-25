"""Tests for RustfmtPlugin.fix method initial_issues population."""

from __future__ import annotations

import subprocess  # nosec B404 - only TimeoutExpired is constructed here
from pathlib import Path
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.tools.rustfmt.definition import RustfmtPlugin


def test_fix_populates_initial_issues(
    rustfmt_plugin: RustfmtPlugin,
    tmp_path: Path,
) -> None:
    """Fix populates initial_issues when issues are found and fixed.

    Args:
        rustfmt_plugin: The RustfmtPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    cargo_toml = tmp_path / "Cargo.toml"
    cargo_toml.write_text('[package]\nname = "test"\nversion = "0.1.0"')

    test_file = tmp_path / "src" / "main.rs"
    test_file.parent.mkdir(parents=True, exist_ok=True)
    test_file.write_text("fn main(){}")

    call_count = 0

    def mock_run(
        cmd: list[str],
        timeout: int,
        cwd: str | None = None,
    ) -> tuple[bool, str]:
        """Mock subprocess for check→fix.

        Args:
            cmd: Command list.
            timeout: Timeout in seconds.
            cwd: Working directory.

        Returns:
            Tuple of (success, output).
        """
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return (False, "Diff in src/main.rs:1:")
        elif call_count == 2:
            return (True, "")
        else:
            return (True, "")

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(rustfmt_plugin, "_run_subprocess", side_effect=mock_run):
            result = rustfmt_plugin.fix([str(test_file)], {})

    assert_that(result.success).is_true()
    assert_that(result.initial_issues).is_not_none()
    assert_that(result.initial_issues).is_length(1)
    assert_that(result.initial_issues_count).is_equal_to(1)
    assert_that(result.fixed_issues_count).is_equal_to(1)
    assert_that(result.remaining_issues_count).is_equal_to(0)


def test_fix_initial_issues_empty_when_no_issues(
    rustfmt_plugin: RustfmtPlugin,
    tmp_path: Path,
) -> None:
    """Fix keeps initial_issues empty when no issues are detected.

    Args:
        rustfmt_plugin: The RustfmtPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    cargo_toml = tmp_path / "Cargo.toml"
    cargo_toml.write_text('[package]\nname = "test"\nversion = "0.1.0"')

    test_file = tmp_path / "src" / "main.rs"
    test_file.parent.mkdir(parents=True, exist_ok=True)
    test_file.write_text("fn main() {}\n")

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            rustfmt_plugin,
            "_run_subprocess",
            return_value=(True, ""),
        ):
            result = rustfmt_plugin.fix([str(test_file)], {})

    assert_that(result.success).is_true()
    assert_that(result.initial_issues).is_empty()


def test_fix_trusts_a_successful_fix_and_makes_no_private_recheck(
    rustfmt_plugin: RustfmtPlugin,
    tmp_path: Path,
) -> None:
    """A successful ``cargo fmt`` reports every pre-fix diff as fixed (#2607).

    The residual is measured once by the run-level verify pass, so ``fix``
    runs exactly two subprocesses: the pre-fix check and the write. A third
    call would be the private recheck this test forbids.

    Args:
        rustfmt_plugin: The RustfmtPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    source = _cargo_crate(tmp_path)
    side_effect = [
        (False, "Diff in src/main.rs:1:\nDiff in src/lib.rs:1:"),
        (True, ""),
    ]

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            rustfmt_plugin,
            "_run_subprocess",
            side_effect=side_effect,
        ) as run:
            result = rustfmt_plugin.fix([str(source)], {})

    assert_that(run.call_count).is_equal_to(2)
    assert_that(result.success).is_true()
    assert_that(result.initial_issues).is_length(2)
    assert_that(result.initial_issues_count).is_equal_to(2)
    assert_that(result.fixed_issues_count).is_equal_to(2)
    assert_that(result.remaining_issues_count).is_equal_to(0)
    assert_that(result.issues).is_empty()


def _cargo_crate(tmp_path: Path) -> Path:
    """Create a minimal crate so ``find_cargo_root`` resolves to ``tmp_path``.

    Args:
        tmp_path: Temporary directory to build the crate in.

    Returns:
        Path: The Rust source file inside the crate.
    """
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "test"\nversion = "0.1.0"',
        encoding="utf-8",
    )
    source = tmp_path / "src" / "main.rs"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("fn main(){}", encoding="utf-8")
    return source


_DIFF = "Diff in src/main.rs:1:"
_TIMEOUT = subprocess.TimeoutExpired(cmd=["cargo", "fmt"], timeout=30)


@pytest.mark.parametrize(
    ("scenario", "side_effect"),
    [
        ("clean_fix", [(False, _DIFF), (True, "")]),
        ("failed_fix", [(False, _DIFF), (False, "error: could not write")]),
        ("timeout_on_initial_check", [_TIMEOUT]),
        ("timeout_on_fix", [(False, _DIFF), _TIMEOUT]),
    ],
)
def test_every_fix_result_records_the_crate_root_as_its_cwd(
    rustfmt_plugin: RustfmtPlugin,
    tmp_path: Path,
    scenario: str,
    side_effect: list[object],
) -> None:
    """Rustfmt runs from the crate root, so its results must say so.

    The parser reports paths like ``src/main.rs``, relative to the crate root.
    The run-level verify pass (#1743) resolves each issue's file against
    ``ToolResult.cwd`` to decide whether that file was rewritten, and falls
    back to the process directory when it is unset — which would silently stop
    matching. Every issue-bearing return path is covered, because a fix that
    drops the stamp on one of them is a fix that drops it.

    Args:
        rustfmt_plugin: The RustfmtPlugin instance to test.
        tmp_path: Temporary directory path for test files.
        scenario: Name of the return path being exercised.
        side_effect: Subprocess results (or timeouts) for that path.
    """
    del scenario
    source = _cargo_crate(tmp_path)

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            rustfmt_plugin,
            "_run_subprocess",
            side_effect=side_effect,
        ):
            result = rustfmt_plugin.fix([str(source)], {})

    assert_that(result.cwd).is_equal_to(str(tmp_path))


def test_every_fix_subprocess_runs_from_the_crate_root(
    rustfmt_plugin: RustfmtPlugin,
    tmp_path: Path,
) -> None:
    """``cargo fmt`` is only meaningful from the crate root.

    ``fix`` runs two subprocesses — the pre-fix check and the write; the
    residual is the verify pass's job (#2607) — and each must be launched
    from the directory holding ``Cargo.toml``. Run from anywhere else, ``cargo fmt`` formats a different
    crate or none at all, and the paths its parser reports stop lining up with
    the ``cwd`` stamped on the result. The stamp is pinned above; this pins the
    execution it describes.

    Args:
        rustfmt_plugin: The RustfmtPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    source = _cargo_crate(tmp_path)
    seen_cwds: list[str | None] = []

    def _record(
        cmd: list[str],
        timeout: int,
        cwd: str | None = None,
    ) -> tuple[bool, str]:
        """Record the working directory and report a clean run.

        Args:
            cmd: Command list.
            timeout: Timeout in seconds.
            cwd: Working directory the plugin asked for.

        Returns:
            Tuple of (success, output).
        """
        del cmd, timeout
        seen_cwds.append(cwd)
        return (True, "")

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            rustfmt_plugin,
            "_run_subprocess",
            side_effect=_record,
        ):
            rustfmt_plugin.fix([str(source)], {})

    # Two invocations, every one of them from the crate root.
    assert_that(seen_cwds).is_length(2)
    assert_that(set(seen_cwds)).is_equal_to({str(tmp_path)})


@pytest.mark.parametrize("fix_success", [True, False])
def test_unexplained_probe_failure_is_not_a_measured_zero(
    rustfmt_plugin: RustfmtPlugin,
    tmp_path: Path,
    fix_success: bool,
) -> None:
    """A pre-fix check that fails without a diff leaves every count unknown.

    Args:
        rustfmt_plugin: The RustfmtPlugin instance to test.
        tmp_path: Temporary directory path for test files.
        fix_success: Whether the following ``cargo fmt`` succeeds.
    """
    source = _cargo_crate(tmp_path)

    with (
        patch(
            "lintro.plugins.execution_preparation.verify_tool_version",
            return_value=None,
        ),
        patch.object(
            rustfmt_plugin,
            "_run_subprocess",
            side_effect=[(False, "error: toolchain broke"), (fix_success, "")],
        ),
    ):
        result = rustfmt_plugin.fix([str(source)], {})

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.residual_unknown).is_true()
    assert_that(result.initial_issues_count).is_none()
    assert_that(result.fixed_issues_count).is_none()
    assert_that(result.remaining_issues_count).is_none()
    assert_that(result.output).contains("toolchain broke")


def test_fix_timeout_after_failed_probe_is_not_a_measured_zero(
    rustfmt_plugin: RustfmtPlugin,
    tmp_path: Path,
) -> None:
    """A fix that times out after a failed check leaves every count unknown.

    Args:
        rustfmt_plugin: The RustfmtPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    source = _cargo_crate(tmp_path)

    with (
        patch(
            "lintro.plugins.execution_preparation.verify_tool_version",
            return_value=None,
        ),
        patch.object(
            rustfmt_plugin,
            "_run_subprocess",
            side_effect=[(False, "error: toolchain broke"), _TIMEOUT],
        ),
    ):
        result = rustfmt_plugin.fix([str(source)], {})

    assert_that(result.success).is_false()
    assert_that(result.timed_out).is_true()
    assert_that(result.output).contains("timed out")
    assert_that(result.cwd).is_equal_to(str(tmp_path))
    assert_that(result.initial_issues_count).is_none()
    assert_that(result.fixed_issues_count).is_none()
    assert_that(result.remaining_issues_count).is_none()
