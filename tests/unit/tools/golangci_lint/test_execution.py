"""Unit tests for the golangci-lint plugin execution paths (mocked subprocess)."""

from __future__ import annotations

import subprocess  # nosec B404 - subprocess is used for TimeoutExpired in mocked tool execution tests
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.models.core.tool_outcome import FixPartial
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.golangci_lint.golangci_lint_issue import GolangciLintIssue
from lintro.tools.golangci_lint.definition import GolangciLintPlugin, _merge_fix_results
from tests.unit.tools.golangci_lint.conftest import (
    GOLANGCI_JSON_NO_ISSUES,
    GOLANGCI_JSON_ONE_ISSUE,
    GOLANGCI_JSON_TWO_ISSUES,
)


@pytest.mark.parametrize("stage", [0, 1, 2], ids=["initial", "fix", "recheck"])
@pytest.mark.parametrize("report", ['{"Issues": null}', "", " \n\t "])
def test_invalid_report_cannot_verify_a_go_fix(
    golangci_lint_plugin: GolangciLintPlugin,
    tmp_path: Path,
    stage: int,
    report: str,
) -> None:
    """A null or absent report never verifies a fix, even on exit zero."""
    _make_go_module(tmp_path)
    outputs = [
        (False, GOLANGCI_JSON_ONE_ISSUE),
        (True, GOLANGCI_JSON_NO_ISSUES),
        (True, GOLANGCI_JSON_NO_ISSUES),
    ]
    outputs[stage] = (True, report)
    with patch.object(golangci_lint_plugin, "_run_subprocess", side_effect=outputs):
        result = golangci_lint_plugin.fix([str(tmp_path)], {})

    assert_that(result.success).is_false()
    # An absent report is golangci-lint failing to run, not a parse failure.
    assert_that(result.parse_failures_count).is_equal_to(
        1 if report.strip() else None,
    )
    assert_that(result.execution_failed).is_true()
    assert_that(result.inspected_files).is_none()
    assert_that(result.residual_unknown).is_true()
    if stage:
        assert_that(result.initial_issues).extracting("file").is_equal_to(
            [str(tmp_path / "main.go")],
        )


def test_fix_retains_findings_newly_reported_by_module_recheck(
    golangci_lint_plugin: GolangciLintPlugin,
    tmp_path: Path,
) -> None:
    """Module aggregation retains a larger residual and its rebased issue paths."""
    _make_go_module(tmp_path)
    with patch.object(
        golangci_lint_plugin,
        "_run_subprocess",
        side_effect=[
            (False, GOLANGCI_JSON_ONE_ISSUE),
            (True, GOLANGCI_JSON_NO_ISSUES),
            (False, GOLANGCI_JSON_TWO_ISSUES),
        ],
    ):
        result = golangci_lint_plugin.fix([str(tmp_path)], {})

    assert_that(result.success).is_false()
    assert_that(result.initial_issues).is_length(1)
    assert_that(result.initial_issues_count).is_equal_to(2)
    assert_that(result.fixed_issues_count).is_not_none().is_zero()
    assert_that(result.remaining_issues_count).is_equal_to(2)
    assert_that(result.issues_count).is_equal_to(2)
    assert_that(result.issues).extracting("code").is_equal_to(
        ["errcheck", "ineffassign"],
    )
    assert_that(result.issues).extracting("file").is_equal_to(
        [str(tmp_path / "main.go")] * 2,
    )


def test_merge_preserves_unmeasured_fix_counts() -> None:
    """An unmeasured module must not become a measured zero during aggregation."""
    measured = ToolResult(
        name="golangci_lint",
        initial_issues_count=3,
        fixed_issues_count=1,
        remaining_issues_count=2,
    )
    unmeasured = ToolResult(name="golangci_lint", issues_count=1)

    result = _merge_fix_results(name="golangci_lint", results=[measured, unmeasured])

    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.initial_issues_count).is_none()
    assert_that(result.fixed_issues_count).is_none()
    assert_that(result.remaining_issues_count).is_none()
    assert_that(result.issues).is_empty()
    assert_that(result.initial_issues).is_empty()
    assert_that(result.outcome.accounting).is_equal_to(FixPartial())


def _make_go_module(root: Path) -> None:
    """Create a minimal Go module with a source file under ``root``.

    Args:
        root: Directory to populate with go.mod and main.go.
    """
    (root / "go.mod").write_text("module example.com/fixture\n\ngo 1.21\n")
    (root / "main.go").write_text("package main\n\nfunc main() {}\n")


def test_stderr_warning_follows_stdout_report(
    golangci_lint_plugin: GolangciLintPlugin,
    tmp_path: Path,
) -> None:
    """The non-streaming subprocess boundary appends warnings after JSON."""
    _make_go_module(tmp_path)
    with patch(
        "subprocess.run",
        return_value=subprocess.CompletedProcess(
            args=["golangci-lint", "run"],
            returncode=0,
            stdout=GOLANGCI_JSON_NO_ISSUES,
            stderr="WARN [runner] Can't run linter x\n",
        ),
    ):
        result = golangci_lint_plugin.check([str(tmp_path)], {})

    assert_that(result.success).is_true()
    assert_that(result.parse_failures_count or 0).is_zero()
    assert_that(result.inspected_files).is_true()


def test_check_reports_issues(
    golangci_lint_plugin: GolangciLintPlugin,
    tmp_path: Path,
) -> None:
    """Check parses issues from golangci-lint JSON output.

    Args:
        golangci_lint_plugin: Plugin under test.
        tmp_path: Temporary directory for the Go module.
    """
    _make_go_module(tmp_path)

    # golangci-lint exits non-zero when issues are found.
    with patch.object(
        golangci_lint_plugin,
        "_run_subprocess",
        return_value=(False, GOLANGCI_JSON_TWO_ISSUES),
    ):
        result = golangci_lint_plugin.check([str(tmp_path)], {})

    assert_that(result.issues_count).is_equal_to(2)
    assert_that(result.success).is_false()
    assert_that(result.issues).is_not_none()
    issues = cast(list[GolangciLintIssue], result.issues)
    assert_that([i.code for i in issues]).contains(
        "errcheck",
        "ineffassign",
    )


def test_check_clean_module(
    golangci_lint_plugin: GolangciLintPlugin,
    tmp_path: Path,
) -> None:
    """Check succeeds with zero issues on a clean module.

    Args:
        golangci_lint_plugin: Plugin under test.
        tmp_path: Temporary directory for the Go module.
    """
    _make_go_module(tmp_path)

    with patch.object(
        golangci_lint_plugin,
        "_run_subprocess",
        return_value=(True, GOLANGCI_JSON_NO_ISSUES),
    ):
        result = golangci_lint_plugin.check([str(tmp_path)], {})

    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)


def test_check_skips_without_go_mod(
    golangci_lint_plugin: GolangciLintPlugin,
    tmp_path: Path,
) -> None:
    """Check skips cleanly when a Go file has no enclosing module.

    Args:
        golangci_lint_plugin: Plugin under test.
        tmp_path: Temporary directory with a .go file but no go.mod.
    """
    (tmp_path / "main.go").write_text("package main\n\nfunc main() {}\n")

    called = False

    def _fail(*_args: Any, **_kwargs: Any) -> tuple[bool, str]:
        nonlocal called
        called = True
        return (True, "")

    with patch.object(golangci_lint_plugin, "_run_subprocess", side_effect=_fail):
        result = golangci_lint_plugin.check([str(tmp_path)], {})

    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)
    assert_that(result.output).is_not_none().contains("go.mod")
    assert_that(called).is_false()


def test_check_no_go_files(
    golangci_lint_plugin: GolangciLintPlugin,
    tmp_path: Path,
) -> None:
    """Check returns an early no-files result when no Go files are present.

    Args:
        golangci_lint_plugin: Plugin under test.
        tmp_path: Temporary directory with a non-Go file.
    """
    (tmp_path / "readme.txt").write_text("not go\n")
    result = golangci_lint_plugin.check([str(tmp_path)], {})
    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)


def test_fix_counts_fixed_issues(
    golangci_lint_plugin: GolangciLintPlugin,
    tmp_path: Path,
) -> None:
    """Fix computes initial/fixed/remaining counts across the run sequence.

    Args:
        golangci_lint_plugin: Plugin under test.
        tmp_path: Temporary directory for the Go module.
    """
    _make_go_module(tmp_path)

    # Sequence: initial check (2 issues), fix run, re-check (0 issues).
    outputs = [
        (False, GOLANGCI_JSON_TWO_ISSUES),
        (True, GOLANGCI_JSON_NO_ISSUES),
        (True, GOLANGCI_JSON_NO_ISSUES),
    ]

    with patch.object(
        golangci_lint_plugin,
        "_run_subprocess",
        side_effect=outputs,
    ):
        result = golangci_lint_plugin.fix([str(tmp_path)], {})

    assert_that(result.initial_issues_count).is_equal_to(2)
    assert_that(result.fixed_issues_count).is_equal_to(2)
    assert_that(result.remaining_issues_count).is_equal_to(0)
    assert_that(result.success).is_true()


def test_fix_failure_is_not_masked_as_success(
    golangci_lint_plugin: GolangciLintPlugin,
    tmp_path: Path,
) -> None:
    """A failed --fix run with no parseable re-check issues reports failure.

    Args:
        golangci_lint_plugin: Plugin under test.
        tmp_path: Temporary directory for the Go module.
    """
    _make_go_module(tmp_path)

    # Sequence: initial check (2 issues), fix run FAILS (config/build error with
    # non-JSON output), re-check yields no parseable issues.
    fix_error = 'level=error msg="can\'t run linter: build error"'
    outputs = [
        (False, GOLANGCI_JSON_TWO_ISSUES),
        (False, fix_error),
        (False, ""),
    ]

    with patch.object(
        golangci_lint_plugin,
        "_run_subprocess",
        side_effect=outputs,
    ):
        result = golangci_lint_plugin.fix([str(tmp_path)], {})

    assert_that(result.success).is_false()
    assert_that(result.remaining_issues_count).is_none()
    assert_that(result.residual_unknown).is_true()
    # Neither stage printed a report: an execution failure, not a parse one.
    assert_that(result.parse_failures_count).is_none()
    assert_that(result.execution_failed).is_true()
    assert_that(result.output).is_not_none().contains("build error")


def test_fix_failure_output_preserved_with_remaining_issues(
    golangci_lint_plugin: GolangciLintPlugin,
    tmp_path: Path,
) -> None:
    """A failed --fix run surfaces its output even when issues still remain.

    Regression guard: when ``golangci-lint run --fix`` exits non-zero (config/
    build/fixer error) and the follow-up check still parses remaining issues,
    the fix command's diagnostic output must not be dropped.

    Args:
        golangci_lint_plugin: Plugin under test.
        tmp_path: Temporary directory for the Go module.
    """
    _make_go_module(tmp_path)

    # Sequence: initial check (2 issues), fix run FAILS (build error), re-check
    # still parses one remaining issue.
    fix_error = 'level=error msg="can\'t run linter: build error"'
    outputs = [
        (False, GOLANGCI_JSON_TWO_ISSUES),
        (False, fix_error),
        (False, GOLANGCI_JSON_ONE_ISSUE),
    ]

    with patch.object(
        golangci_lint_plugin,
        "_run_subprocess",
        side_effect=outputs,
    ):
        result = golangci_lint_plugin.fix([str(tmp_path)], {})

    assert_that(result.success).is_false()
    # The fixer never ran to completion, so its residual is unmeasured; the
    # re-check's finding is kept.
    assert_that(result.residual_unknown).is_true()
    assert_that(result.remaining_issues_count).is_none()
    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.execution_failed).is_true()
    assert_that(result.output).is_not_none().contains("build error")


def test_fix_aborts_when_initial_check_fails_without_issues(
    golangci_lint_plugin: GolangciLintPlugin,
    tmp_path: Path,
) -> None:
    """A failed initial check with no parseable issues aborts before --fix.

    When ``golangci-lint run`` errors (config/build failure) and emits no JSON,
    the baseline is not clean, so the mutating ``--fix`` phase must not run. The
    diagnostic output is surfaced and no phantom counts are reported.

    Args:
        golangci_lint_plugin: Plugin under test.
        tmp_path: Temporary directory for the Go module.
    """
    _make_go_module(tmp_path)

    check_error = 'level=error msg="can\'t run linter: build error"'
    with patch.object(
        golangci_lint_plugin,
        "_run_subprocess",
        return_value=(False, check_error),
    ) as mock_run:
        result = golangci_lint_plugin.fix([str(tmp_path)], {})

    # Only the initial check runs; --fix and the re-check are never invoked.
    assert_that(mock_run.call_count).is_equal_to(1)
    assert_that(result.success).is_false()
    # Nothing was measured, so no count is reported, not a measured zero.
    assert_that(result.initial_issues_count).is_none()
    assert_that(result.fixed_issues_count).is_none()
    assert_that(result.remaining_issues_count).is_none()
    assert_that(result.residual_unknown).is_true()
    assert_that(result.execution_failed).is_true()
    assert_that(result.output).is_not_none().contains("build error")


def test_fix_skips_without_go_mod(
    golangci_lint_plugin: GolangciLintPlugin,
    tmp_path: Path,
) -> None:
    """Fix skips cleanly when there is no enclosing Go module.

    Args:
        golangci_lint_plugin: Plugin under test.
        tmp_path: Temporary directory with a .go file but no go.mod.
    """
    (tmp_path / "main.go").write_text("package main\n\nfunc main() {}\n")

    with patch.object(
        golangci_lint_plugin,
        "_run_subprocess",
        return_value=(True, ""),
    ):
        result = golangci_lint_plugin.fix([str(tmp_path)], {})

    assert_that(result.success).is_true()
    assert_that(result.initial_issues_count).is_equal_to(0)
    assert_that(result.remaining_issues_count).is_equal_to(0)


def test_find_module_roots_returns_each_module(tmp_path: Path) -> None:
    """Two sibling modules without a parent go.mod both become roots."""
    from lintro.tools.golangci_lint.definition import _find_go_module_roots

    mod_a = tmp_path / "svc-a"
    mod_b = tmp_path / "svc-b"
    mod_a.mkdir()
    mod_b.mkdir()
    _make_go_module(mod_a)
    _make_go_module(mod_b)

    roots = _find_go_module_roots(
        [str(mod_a / "main.go"), str(mod_b / "main.go")],
    )

    assert_that(roots).is_length(2)
    assert_that([r.name for r in roots]).contains("svc-a", "svc-b")


def test_check_covers_all_selected_modules(
    golangci_lint_plugin: GolangciLintPlugin,
    tmp_path: Path,
) -> None:
    """Check runs once per module and aggregates issues across modules."""
    mod_a = tmp_path / "svc-a"
    mod_b = tmp_path / "svc-b"
    mod_a.mkdir()
    mod_b.mkdir()
    _make_go_module(mod_a)
    _make_go_module(mod_b)

    calls: list[str] = []

    def _fake_run(**kwargs: Any) -> tuple[bool, str]:
        calls.append(kwargs["cwd"])
        return (False, GOLANGCI_JSON_TWO_ISSUES)

    with patch(
        "lintro.tools.golangci_lint.definition.run_subprocess_with_timeout",
        side_effect=lambda **kwargs: _fake_run(**kwargs),
    ):
        result = golangci_lint_plugin.check(
            [str(mod_a / "main.go"), str(mod_b / "main.go")],
            {},
        )

    assert_that(calls).is_length(2)
    assert_that(result.issues_count).is_equal_to(4)
    assert_that(result.success).is_false()


def test_check_disambiguates_paths_across_modules(
    golangci_lint_plugin: GolangciLintPlugin,
    tmp_path: Path,
) -> None:
    """Findings from different module roots carry distinct absolute paths.

    Both modules report a relative ``main.go``; without rebasing they would
    collide. Each finding must be anchored to its own module root.

    Args:
        golangci_lint_plugin: Plugin under test.
        tmp_path: Temporary directory hosting two sibling modules.
    """
    mod_a = tmp_path / "svc-a"
    mod_b = tmp_path / "svc-b"
    mod_a.mkdir()
    mod_b.mkdir()
    _make_go_module(mod_a)
    _make_go_module(mod_b)

    with patch(
        "lintro.tools.golangci_lint.definition.run_subprocess_with_timeout",
        side_effect=lambda **kwargs: (False, GOLANGCI_JSON_ONE_ISSUE),
    ):
        result = golangci_lint_plugin.check(
            [str(mod_a / "main.go"), str(mod_b / "main.go")],
            {},
        )

    files = {issue.file for issue in (result.issues or [])}
    assert_that(files).is_length(2)
    for file_path in files:
        assert_that(Path(file_path).is_absolute()).is_true()
    assert_that(files).contains(str(mod_a / "main.go"), str(mod_b / "main.go"))


def test_check_timeout_in_one_module_preserves_others(
    golangci_lint_plugin: GolangciLintPlugin,
    tmp_path: Path,
) -> None:
    """A timeout in one module does not discard earlier modules' findings.

    The timed-out module is aggregated as an execution failure, not as a lint
    finding (matching ``create_timeout_result``'s standardized timeout
    contract, #1768), so the total count stays at the earlier module's two
    genuine findings while ``timed_out`` records the timeout.

    Args:
        golangci_lint_plugin: Plugin under test.
        tmp_path: Temporary directory hosting two sibling modules.
    """
    mod_a = tmp_path / "svc-a"
    mod_b = tmp_path / "svc-b"
    mod_a.mkdir()
    mod_b.mkdir()
    _make_go_module(mod_a)
    _make_go_module(mod_b)

    def _fake_run(**kwargs: Any) -> tuple[bool, str]:
        # svc-a sorts before svc-b, so svc-a runs first and yields findings;
        # svc-b then times out.
        if "svc-a" in kwargs["cwd"]:
            return (False, GOLANGCI_JSON_TWO_ISSUES)
        raise subprocess.TimeoutExpired(cmd="golangci-lint", timeout=1)

    with patch(
        "lintro.tools.golangci_lint.definition.run_subprocess_with_timeout",
        side_effect=lambda **kwargs: _fake_run(**kwargs),
    ):
        result = golangci_lint_plugin.check(
            [str(mod_a / "main.go"), str(mod_b / "main.go")],
            {},
        )

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(2)
    assert_that(result.timed_out).is_true()
    assert_that(result.output).is_not_none().contains("timed out")


def test_fix_initial_check_timeout_reports_no_phantom_issue(
    golangci_lint_plugin: GolangciLintPlugin,
    tmp_path: Path,
) -> None:
    """A timeout on the initial check must not invent a remaining issue.

    Args:
        golangci_lint_plugin: Plugin under test.
        tmp_path: Temporary directory for the Go module.
    """
    _make_go_module(tmp_path)

    with patch(
        "lintro.tools.golangci_lint.definition.run_subprocess_with_timeout",
        side_effect=subprocess.TimeoutExpired(cmd="golangci-lint", timeout=1),
    ):
        result = golangci_lint_plugin.fix([str(tmp_path)], {})

    assert_that(result.success).is_false()
    assert_that(result.initial_issues_count).is_equal_to(0)
    assert_that(result.remaining_issues_count).is_equal_to(0)


def _record_golangci_argv(recorded: list[list[str]]) -> Any:
    """Return a ``_run_subprocess`` stand-in that records every argv it sees.

    Recording into a plain list keeps the assertions about the command lintro
    actually builds rather than about mock bookkeeping, which
    ``scripts/ci/testing/scan_mock_only_tests.py`` rejects (#2315).

    Args:
        recorded: List the stand-in appends each argv to.

    Returns:
        A callable with ``_run_subprocess``'s signature.
    """

    def _run(cmd: list[str], **_kwargs: Any) -> tuple[bool, str]:
        recorded.append(list(cmd))
        return True, GOLANGCI_JSON_NO_ISSUES

    return _run


def test_check_invokes_golangci_lint_with_parallel_runners_allowed(
    golangci_lint_plugin: GolangciLintPlugin,
    tmp_path: Path,
) -> None:
    """check() puts ``--allow-parallel-runners`` on the real argv.

    Pinned through the public entry point rather than the private command
    builder: what matters is that the flag reaches the subprocess, because
    without it a second concurrent instance exits 3 with an empty ``Issues``
    array and the findings silently disappear (#2391).

    Args:
        golangci_lint_plugin: Plugin under test.
        tmp_path: Temporary directory for the Go module.
    """
    _make_go_module(tmp_path)
    recorded: list[list[str]] = []

    with patch.object(
        golangci_lint_plugin,
        "_run_subprocess",
        side_effect=_record_golangci_argv(recorded),
    ):
        golangci_lint_plugin.check([str(tmp_path)], {})

    assert_that(recorded).is_length(1)
    assert_that(recorded[0]).contains(
        "golangci-lint",
        "run",
        "--allow-parallel-runners",
    )


def test_fix_invokes_golangci_lint_with_parallel_runners_allowed(
    golangci_lint_plugin: GolangciLintPlugin,
    tmp_path: Path,
) -> None:
    """fix() carries the same flag on every golangci-lint invocation.

    Args:
        golangci_lint_plugin: Plugin under test.
        tmp_path: Temporary directory for the Go module.
    """
    _make_go_module(tmp_path)
    recorded: list[list[str]] = []

    with patch.object(
        golangci_lint_plugin,
        "_run_subprocess",
        side_effect=_record_golangci_argv(recorded),
    ):
        golangci_lint_plugin.fix([str(tmp_path)], {})

    assert_that(recorded).is_not_empty()
    for argv in recorded:
        assert_that(argv).contains("golangci-lint", "run", "--allow-parallel-runners")
    assert_that([argv for argv in recorded if "--fix" in argv]).is_not_empty()


@pytest.mark.parametrize("operation", ["check", "fix"])
def test_dependency_only_module_has_no_lintable_source(
    golangci_lint_plugin: GolangciLintPlugin,
    tmp_path: Path,
    operation: str,
) -> None:
    """A command dependency lock must not invoke a source-code linter.

    Args:
        golangci_lint_plugin: Plugin under test.
        tmp_path: Dependency-only module directory.
        operation: Check or fix entry point.
    """
    (tmp_path / "go.mod").write_text("module example.com/tools\n\ngo 1.21\n")
    with patch.object(
        golangci_lint_plugin,
        "_run_subprocess",
        side_effect=AssertionError("a dependency lock has no source to lint"),
    ):
        result = getattr(golangci_lint_plugin, operation)([str(tmp_path)], {})
    assert_that(result.success).is_true()
    assert_that(result.no_files).is_true()
    assert_that(result.output).contains("No go.mod with Go source")


@pytest.mark.parametrize("directory", ["vendor", "testdata", ".hidden", "_ignored"])
def test_ignored_directories_do_not_make_a_module_lintable(
    tmp_path: Path,
    directory: str,
) -> None:
    """Go-ignored source trees must not turn a dependency lock into a package.

    Args:
        tmp_path: Dependency-only module directory.
        directory: Directory omitted by Go recursive package selection.
    """
    from lintro.tools.golangci_lint.definition import _find_go_module_roots

    (tmp_path / "go.mod").write_text("module example.com/tools\n\ngo 1.21\n")
    child = tmp_path / directory
    child.mkdir()
    (child / "ignored.go").write_text("package ignored\n")
    assert_that(_find_go_module_roots([str(tmp_path / "go.mod")])).is_empty()


def test_nested_source_does_not_make_its_dependency_only_parent_lintable(
    tmp_path: Path,
) -> None:
    """A nested module is linted without invoking its empty parent module.

    Args:
        tmp_path: Parent dependency-only module directory.
    """
    from lintro.tools.golangci_lint.definition import _find_go_module_roots

    (tmp_path / "go.mod").write_text("module example.com/tools\n\ngo 1.21\n")
    child = tmp_path / "child"
    child.mkdir()
    _make_go_module(child)
    roots = _find_go_module_roots([str(tmp_path / "go.mod"), str(child / "main.go")])
    assert_that(roots).is_equal_to([child])


def test_unreadable_module_is_not_reported_as_empty(tmp_path: Path) -> None:
    """Failure to discover packages must fail rather than skip the module.

    Args:
        tmp_path: Module directory whose scan will fail.
    """
    from lintro.tools.golangci_lint.definition import _module_has_go_sources

    with (
        patch("os.scandir", side_effect=PermissionError("unreadable module")),
        pytest.raises(PermissionError, match="unreadable module"),
    ):
        _module_has_go_sources(tmp_path)
