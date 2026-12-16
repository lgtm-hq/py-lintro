"""Unit tests for clippy plugin check execution."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

from assertpy import assert_that

from lintro.parsers.clippy.clippy_issue import ClippyIssue
from lintro.tools.clippy.definition import ClippyPlugin

_CLIPPY_ISSUE = (
    '{"reason":"compiler-message","message":{"code":{"code":"clippy::needless_return"},'
    '"level":"warning","message":"unneeded `return` statement",'
    '"spans":[{"file_name":"src/lib.rs","line_start":42,"line_end":42,'
    '"column_start":5,"column_end":15}],'
    '"rendered":"warning: unneeded `return` statement..."}}'
)


def _cargo_project(tmp_path: Path) -> Path:
    """Create a minimal Cargo project under ``tmp_path``.

    Args:
        tmp_path: Pytest temporary directory.

    Returns:
        Path to a ``main.rs`` file in that project.
    """
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "demo"\n')
    rs_file = tmp_path / "main.rs"
    rs_file.write_text("fn main() {}\n")
    return rs_file


# Tests for ClippyPlugin.check method


def test_check_without_cargo_toml_skips(
    clippy_plugin: ClippyPlugin,
    tmp_path: Path,
) -> None:
    """Check skips cleanly when no Cargo.toml is present.

    Args:
        clippy_plugin: The ClippyPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    rs_file = tmp_path / "main.rs"
    rs_file.write_text("fn main() {}\n")

    result = clippy_plugin.check([str(rs_file)], {})

    assert_that(result.success).is_true()
    assert_that(result.output).is_not_none().contains("No Cargo.toml found")


def test_check_names_the_actual_rejection_reason(
    clippy_plugin: ClippyPlugin,
    tmp_path: Path,
) -> None:
    """A package-only ancestor is reported as such, not as a missing manifest.

    Args:
        clippy_plugin: The ClippyPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "outer"\n')
    for name in ("a", "b"):
        crate = tmp_path / name
        crate.mkdir()
        (crate / "Cargo.toml").write_text(f'[package]\nname = "{name}"\n')
        (crate / "lib.rs").write_text("pub fn f() {}\n")

    result = clippy_plugin.check([str(tmp_path)], {})

    assert_that(result.success).is_true()
    assert_that(result.output).is_not_none().does_not_contain("No Cargo.toml found")
    assert_that(result.output).is_not_none().contains("only a package")
    assert_that(result.output).is_not_none().ends_with("skipping clippy.")


def test_check_with_clean_run(clippy_plugin: ClippyPlugin, tmp_path: Path) -> None:
    """Check reports success when clippy finds no issues.

    Args:
        clippy_plugin: The ClippyPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    rs_file = _cargo_project(tmp_path)

    with patch.object(clippy_plugin, "_run_subprocess", return_value=(True, "")):
        result = clippy_plugin.check([str(rs_file)], {})

    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)


def test_check_reports_parsed_issues(
    clippy_plugin: ClippyPlugin,
    tmp_path: Path,
) -> None:
    """Check surfaces Clippy JSON findings as issues, not a clean skip.

    Args:
        clippy_plugin: The ClippyPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    rs_file = _cargo_project(tmp_path)

    with patch.object(
        clippy_plugin,
        "_run_subprocess",
        return_value=(False, _CLIPPY_ISSUE),
    ):
        result = clippy_plugin.check([str(rs_file)], {})

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(1)
    issues = result.issues
    first_issue = issues[0]
    assert isinstance(first_issue, ClippyIssue)  # narrow type for mypy
    assert_that(first_issue.code).is_equal_to("clippy::needless_return")
    assert_that(first_issue.file).is_equal_to("src/lib.rs")


def test_check_keeps_raw_output_when_a_failed_run_parses_nothing(
    clippy_plugin: ClippyPlugin,
    tmp_path: Path,
) -> None:
    """A compile error is only legible as raw text, so the text survives.

    Clippy runs under ``BatchSuccess.EXIT_STATUS`` with
    ``BatchOutput.ON_EXIT_FAILURE_WITHOUT_ISSUES``: a non-zero exit with
    nothing parsed is a build or configuration failure rather than a lint, and
    dropping the output would leave the user with no diagnosis at all.

    Args:
        clippy_plugin: The ClippyPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    rs_file = _cargo_project(tmp_path)
    compile_error = "error[E0433]: failed to resolve: use of undeclared crate\n"

    with patch.object(
        clippy_plugin,
        "_run_subprocess",
        return_value=(False, compile_error),
    ):
        result = clippy_plugin.check([str(rs_file)], {})

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(0)
    assert_that(result.output).is_equal_to(compile_error)


def test_check_drops_raw_output_when_a_failed_run_parses_findings(
    clippy_plugin: ClippyPlugin,
    tmp_path: Path,
) -> None:
    """A failed lint run reports its findings, not the cargo JSON stream.

    The same policy pair suppresses the output once anything was parsed, so
    the formatter renders the issue table instead of raw diagnostic JSON.

    Args:
        clippy_plugin: The ClippyPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    rs_file = _cargo_project(tmp_path)

    with patch.object(
        clippy_plugin,
        "_run_subprocess",
        return_value=(False, _CLIPPY_ISSUE),
    ):
        result = clippy_plugin.check([str(rs_file)], {})

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.output).is_none()


def test_check_ignores_findings_when_the_command_exited_clean(
    clippy_plugin: ClippyPlugin,
    tmp_path: Path,
) -> None:
    """Under ``BatchSuccess.EXIT_STATUS`` a zero exit is a pass regardless.

    Clippy's warnings do not by themselves fail the run; the exit status is
    the whole verdict.

    Args:
        clippy_plugin: The ClippyPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    rs_file = _cargo_project(tmp_path)

    with patch.object(
        clippy_plugin,
        "_run_subprocess",
        return_value=(True, _CLIPPY_ISSUE),
    ):
        result = clippy_plugin.check([str(rs_file)], {})

    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.output).is_none()


def test_fix_keeps_additional_compiler_findings(
    clippy_plugin: ClippyPlugin,
    tmp_path: Path,
) -> None:
    """A re-check that exposes another warning returns both remaining findings."""
    rs_file = _cargo_project(tmp_path)
    later_issue = _CLIPPY_ISSUE.replace('"line_start":42', '"line_start":43').replace(
        '"line_end":42',
        '"line_end":43',
    )
    with patch.object(
        clippy_plugin,
        "_run_subprocess",
        side_effect=[
            (False, _CLIPPY_ISSUE),
            (True, ""),
            (False, "\n".join((_CLIPPY_ISSUE, later_issue))),
        ],
    ):
        result = clippy_plugin.fix([str(rs_file)], {})

    assert_that(result.success).is_false()
    assert_that(result.initial_issues).is_length(1)
    assert_that(result.initial_issues_count).is_equal_to(2)
    assert_that(result.fixed_issues_count).is_not_none().is_zero()
    assert_that(result.remaining_issues_count).is_equal_to(2)
    assert_that(result.issues_count).is_equal_to(2)
    assert_that(result.issues).extracting("line").is_equal_to([42, 43])
    assert_that(result.cwd).is_equal_to(str(tmp_path))


def test_fix_counts_initial_and_remaining(
    clippy_plugin: ClippyPlugin,
    tmp_path: Path,
) -> None:
    """Fix records the initial finding and a clean post-fix re-check.

    Args:
        clippy_plugin: The ClippyPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    rs_file = _cargo_project(tmp_path)

    with patch.object(
        clippy_plugin,
        "_run_subprocess",
        side_effect=[
            (False, _CLIPPY_ISSUE),
            (True, ""),
            (True, ""),
        ],
    ):
        result = clippy_plugin.fix([str(rs_file)], {})

    assert_that(result.success).is_true()
    assert_that(result.initial_issues_count).is_equal_to(1)
    assert_that(result.fixed_issues_count).is_equal_to(1)
    assert_that(result.remaining_issues_count).is_equal_to(0)
    # clippy runs from the crate root and its parser reports crate-relative
    # paths, so the run-level verify pass (#1743) needs the directory recorded
    # to tell a rewritten file from an untouched one.
    assert_that(result.cwd).is_equal_to(str(tmp_path))


def _cargo_workspace(tmp_path: Path) -> tuple[Path, Path]:
    """Create a two-member workspace with ``default-members`` set.

    Args:
        tmp_path: Pytest temporary directory.

    Returns:
        The ``lib.rs`` of each member, in ``members`` order.
    """
    (tmp_path / "Cargo.toml").write_text(
        '[workspace]\nmembers = ["a", "b"]\ndefault-members = ["a"]\n',
    )
    sources: list[Path] = []
    for name in ("a", "b"):
        source = tmp_path / name / "src"
        source.mkdir(parents=True)
        (tmp_path / name / "Cargo.toml").write_text(f'[package]\nname = "{name}"\n')
        lib = source / "lib.rs"
        lib.write_text("pub fn f() {}\n")
        sources.append(lib)
    return sources[0], sources[1]


def _recording_run(
    recorded: list[list[str]],
) -> Callable[..., tuple[bool, str]]:
    """Build a ``_run_subprocess`` stand-in that records each argv.

    Args:
        recorded: List the stand-in appends every argv to.

    Returns:
        A callable with the same clean-run result for every invocation.
    """

    def _run(*args: Any, **kwargs: Any) -> tuple[bool, str]:
        cmd: list[str] = kwargs["cmd"] if "cmd" in kwargs else args[0]
        recorded.append(list(cmd))
        return (True, "")

    return _run


def test_check_names_each_touched_package_in_a_workspace(
    clippy_plugin: ClippyPlugin,
    tmp_path: Path,
) -> None:
    """Without ``-p`` the run would honour ``default-members`` and miss ``b``.

    Args:
        clippy_plugin: The ClippyPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    first, second = _cargo_workspace(tmp_path)
    recorded: list[list[str]] = []

    with patch.object(
        clippy_plugin,
        "_run_subprocess",
        side_effect=_recording_run(recorded),
    ):
        clippy_plugin.check([str(first), str(second)], {})

    assert_that(recorded[0][:6]).is_equal_to(["cargo", "clippy", "-p", "a", "-p", "b"])


def test_fix_names_each_touched_package_in_a_workspace(
    clippy_plugin: ClippyPlugin,
    tmp_path: Path,
) -> None:
    """The fix run carries the same selection as the check run.

    Args:
        clippy_plugin: The ClippyPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    first, second = _cargo_workspace(tmp_path)
    recorded: list[list[str]] = []

    with patch.object(
        clippy_plugin,
        "_run_subprocess",
        side_effect=_recording_run(recorded),
    ):
        clippy_plugin.fix([str(first), str(second)], {})

    selections = [argv[2:6] for argv in recorded]
    assert_that(selections).is_not_empty()
    assert_that(selections).contains_only(["-p", "a", "-p", "b"])
