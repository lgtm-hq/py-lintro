"""Tests for BufPlugin check and fix method execution."""

from __future__ import annotations

from pathlib import Path
from typing import cast
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.models.core.tool_outcome import FixUnmeasured
from lintro.parsers.buf.buf_issue import BufIssue
from lintro.plugins.subprocess_executor import SubprocessResult
from lintro.tools.buf.definition import BufPlugin

_LINT_ISSUE = (
    '{"path":"a.proto","start_line":2,"start_column":1,"end_line":2,'
    '"end_column":11,"type":"PACKAGE_LOWER_SNAKE_CASE","message":"m"}'
)
_FORMAT_DIFF = "--- a.proto.orig\t2026-07-07\n+++ a.proto\t2026-07-07\n@@ -1 +1 @@\n"


def _result(returncode: int, stdout: str = "") -> SubprocessResult:
    """Build a SubprocessResult with the given exit code and stdout.

    Args:
        returncode: The simulated process exit code.
        stdout: The simulated standard output.

    Returns:
        A SubprocessResult suitable for mocking ``_run_subprocess_result``.
    """
    return SubprocessResult(
        returncode=returncode,
        stdout=stdout,
        stderr="",
        output=stdout,
    )


def test_check_success_when_clean(buf_plugin: BufPlugin, tmp_path: Path) -> None:
    """Check succeeds when lint and format both report nothing.

    Args:
        buf_plugin: The plugin under test.
        tmp_path: Temporary directory for the proto file.
    """
    proto = tmp_path / "a.proto"
    proto.write_text('syntax = "proto3";\n\npackage a.v1;\n')

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            buf_plugin,
            "_run_subprocess_result",
            side_effect=[_result(0, ""), _result(0, "")],
        ):
            result = buf_plugin.check([str(proto)], {})

    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)


def test_check_reports_lint_issues(buf_plugin: BufPlugin, tmp_path: Path) -> None:
    """Check surfaces lint violations from buf's JSON output.

    Args:
        buf_plugin: The plugin under test.
        tmp_path: Temporary directory for the proto file.
    """
    proto = tmp_path / "a.proto"
    proto.write_text('syntax = "proto3";\npackage a;\n')

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            buf_plugin,
            "_run_subprocess_result",
            side_effect=[_result(100, _LINT_ISSUE), _result(0, "")],
        ):
            result = buf_plugin.check([str(proto)], {})

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.issues).is_not_none()
    issue = cast(BufIssue, result.issues[0])
    assert_that(issue.code).is_equal_to("PACKAGE_LOWER_SNAKE_CASE")


def test_check_reports_format_issues(buf_plugin: BufPlugin, tmp_path: Path) -> None:
    """Check surfaces formatting problems from buf's diff output.

    Args:
        buf_plugin: The plugin under test.
        tmp_path: Temporary directory for the proto file.
    """
    proto = tmp_path / "a.proto"
    proto.write_text('syntax="proto3";\n')

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            buf_plugin,
            "_run_subprocess_result",
            side_effect=[_result(0, ""), _result(100, _FORMAT_DIFF)],
        ):
            result = buf_plugin.check([str(proto)], {})

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.issues).is_not_none()
    issue = cast(BufIssue, result.issues[0])
    assert_that(issue.code).is_equal_to("FORMAT")


def test_check_reports_lint_and_format_issues(
    buf_plugin: BufPlugin,
    tmp_path: Path,
) -> None:
    """Check keeps both lint and format findings in one pass.

    Args:
        buf_plugin: The plugin under test.
        tmp_path: Temporary directory for the proto file.
    """
    proto = tmp_path / "a.proto"
    proto.write_text('syntax="proto3";\npackage a;\n')

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            buf_plugin,
            "_run_subprocess_result",
            side_effect=[
                _result(100, _LINT_ISSUE),
                _result(100, _FORMAT_DIFF),
            ],
        ):
            result = buf_plugin.check([str(proto)], {})

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(2)
    assert_that(result.issues).is_not_none()
    codes = [cast(BufIssue, issue).code for issue in result.issues]
    assert_that(codes).contains("PACKAGE_LOWER_SNAKE_CASE")
    assert_that(codes).contains("FORMAT")


def test_check_reports_compile_json(
    buf_plugin: BufPlugin,
    tmp_path: Path,
) -> None:
    """Compile errors in lint JSON surface through check().

    Args:
        buf_plugin: The plugin under test.
        tmp_path: Temporary directory for the proto file.
    """
    proto = tmp_path / "a.proto"
    proto.write_text("not proto\n")
    compile_json = (
        '{"path":"a.proto","start_line":1,"start_column":1,"end_line":1,'
        '"end_column":9,"type":"COMPILE","message":"syntax error"}'
    )

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            buf_plugin,
            "_run_subprocess_result",
            side_effect=[_result(100, compile_json), _result(0, "")],
        ):
            result = buf_plugin.check([str(proto)], {})

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.issues).is_not_none()
    issue = cast(BufIssue, result.issues[0])
    assert_that(issue.code).is_equal_to("COMPILE")


def test_check_passes_lint_and_format_flags(
    buf_plugin: BufPlugin,
    tmp_path: Path,
) -> None:
    """Check invokes buf lint JSON and format --diff --exit-code.

    Args:
        buf_plugin: The plugin under test.
        tmp_path: Temporary directory for the proto file.
    """
    proto = tmp_path / "a.proto"
    proto.write_text('syntax = "proto3";\n\npackage a.v1;\n')
    recorded: list[list[str]] = []

    def _capture(
        *,
        cmd: list[str],
        timeout: int,
        cwd: str | None,
    ) -> SubprocessResult:
        del timeout, cwd
        recorded.append(cmd)
        return _result(0, "")

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            buf_plugin,
            "_run_subprocess_result",
            side_effect=_capture,
        ):
            result = buf_plugin.check([str(proto)], {})

    assert_that(result.success).is_true()
    assert_that(recorded).is_length(2)
    assert_that(recorded[0]).contains("lint")
    assert_that(recorded[0]).contains("--error-format")
    assert_that(recorded[0]).contains("json")
    assert_that(recorded[1]).contains("format")
    assert_that(recorded[1]).contains("--diff")
    assert_that(recorded[1]).contains("--exit-code")


def test_check_no_proto_files(buf_plugin: BufPlugin, tmp_path: Path) -> None:
    """Check returns success when no proto files match.

    Args:
        buf_plugin: The plugin under test.
        tmp_path: Temporary directory for the non-proto file.
    """
    other = tmp_path / "notes.txt"
    other.write_text("not a proto")

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        result = buf_plugin.check([str(other)], {})

    assert_that(result.success).is_true()


@pytest.mark.parametrize("verification_error", [False, True])
def test_fix_retains_new_lint_findings_after_write(
    buf_plugin: BufPlugin,
    tmp_path: Path,
    verification_error: bool,
) -> None:
    """Growing lint reports survive both complete and failed format verification."""
    proto = tmp_path / "a.proto"
    proto.write_text('syntax = "proto3";\npackage a;\n')
    new_issue = _LINT_ISSUE.replace('"start_line":2', '"start_line":3').replace(
        '"end_line":2',
        '"end_line":3',
    )
    final_lint = "\n".join((_LINT_ISSUE, new_issue))
    with patch.object(
        buf_plugin,
        "_run_subprocess_result",
        side_effect=[
            _result(0),
            _result(100, _LINT_ISSUE),
            _result(0),
            (
                _err_result(2, "format verification failed")
                if verification_error
                else _result(0)
            ),
            _result(100, final_lint),
        ],
    ):
        result = buf_plugin.fix([str(proto)], {})

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(2)
    assert_that(result.issues).extracting("line").is_equal_to([2, 3])
    if verification_error:
        assert_that(result.outcome.accounting).is_equal_to(
            FixUnmeasured("format verification failed", initial=1),
        )
        assert_that(result.fixed_issues_count).is_none()
        assert_that(result.remaining_issues_count).is_none()
        assert_that(result.output).is_not_none().contains(
            "format verification failed",
            "2 remaining",
        )
    else:
        assert_that(result.initial_issues).is_length(1)
        assert_that(result.initial_issues_count).is_equal_to(2)
        assert_that(result.fixed_issues_count).is_not_none().is_zero()
        assert_that(result.remaining_issues_count).is_equal_to(2)


def test_fix_formats_and_reports_remaining(
    buf_plugin: BufPlugin,
    tmp_path: Path,
) -> None:
    """Fix resolves formatting while leaving unfixable lint issues.

    Args:
        buf_plugin: The plugin under test.
        tmp_path: Temporary directory for the proto file.
    """
    proto = tmp_path / "a.proto"
    proto.write_text('syntax="proto3";\npackage a;\n')

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            buf_plugin,
            "_run_subprocess_result",
            side_effect=[
                _result(100, _FORMAT_DIFF),  # initial format check
                _result(100, _LINT_ISSUE),  # initial lint check
                _result(0, ""),  # write
                _result(0, ""),  # final format check (fixed)
                _result(100, _LINT_ISSUE),  # final lint check (still failing)
            ],
        ):
            result = buf_plugin.fix([str(proto)], {})

    assert_that(result.success).is_false()
    assert_that(result.initial_issues_count).is_equal_to(2)
    assert_that(result.fixed_issues_count).is_equal_to(1)
    assert_that(result.remaining_issues_count).is_equal_to(1)


def test_fix_all_clean(buf_plugin: BufPlugin, tmp_path: Path) -> None:
    """Fix reports success when nothing needed fixing.

    Args:
        buf_plugin: The plugin under test.
        tmp_path: Temporary directory for the proto file.
    """
    proto = tmp_path / "a.proto"
    proto.write_text('syntax = "proto3";\n\npackage a.v1;\n')

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            buf_plugin,
            "_run_subprocess_result",
            side_effect=[
                _result(0, ""),  # initial format check
                _result(0, ""),  # initial lint check
                _result(0, ""),  # write
                _result(0, ""),  # final format check
                _result(0, ""),  # final lint check
            ],
        ):
            result = buf_plugin.fix([str(proto)], {})

    assert_that(result.success).is_true()
    assert_that(result.initial_issues_count).is_equal_to(0)
    assert_that(result.fixed_issues_count).is_equal_to(0)


def test_fix_no_proto_files(buf_plugin: BufPlugin, tmp_path: Path) -> None:
    """Fix returns success when no proto files match.

    Args:
        buf_plugin: The plugin under test.
        tmp_path: Temporary directory for the non-proto file.
    """
    other = tmp_path / "notes.txt"
    other.write_text("not a proto")

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        result = buf_plugin.fix([str(other)], {})

    assert_that(result.success).is_true()
    assert_that(result.output).is_not_none().contains("No .proto files")


def _err_result(returncode: int, stderr: str) -> SubprocessResult:
    """Build a SubprocessResult with stderr-only failure output.

    Args:
        returncode: The simulated process exit code.
        stderr: The simulated standard error.

    Returns:
        A SubprocessResult with empty stdout.
    """
    return SubprocessResult(
        returncode=returncode,
        stdout="",
        stderr=stderr,
        output=stderr,
    )


def test_check_lint_runtime_error_is_not_clean(
    buf_plugin: BufPlugin,
    tmp_path: Path,
) -> None:
    """A buf lint failure with stderr-only output fails the check.

    Args:
        buf_plugin: The plugin under test.
        tmp_path: Temporary directory for the proto file.
    """
    proto = tmp_path / "a.proto"
    proto.write_text('syntax = "proto3";\n')

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            buf_plugin,
            "_run_subprocess_result",
            side_effect=[_err_result(1, "Failure: invalid buf.yaml")],
        ):
            result = buf_plugin.check([str(proto)], {})

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(0)
    assert_that(result.output).is_not_none().contains("invalid buf.yaml")


def test_check_format_runtime_error_is_not_clean(
    buf_plugin: BufPlugin,
    tmp_path: Path,
) -> None:
    """A buf format failure with no diff fails the check.

    Args:
        buf_plugin: The plugin under test.
        tmp_path: Temporary directory for the proto file.
    """
    proto = tmp_path / "a.proto"
    proto.write_text('syntax = "proto3";\n')

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            buf_plugin,
            "_run_subprocess_result",
            side_effect=[
                _result(0, ""),
                _err_result(2, "Failure: unreadable module root"),
            ],
        ):
            result = buf_plugin.check([str(proto)], {})

    assert_that(result.success).is_false()
    assert_that(result.output).is_not_none().contains("unreadable module root")


def test_fix_write_failure_surfaces_error(
    buf_plugin: BufPlugin,
    tmp_path: Path,
) -> None:
    """A failed buf format --write reports the cause, not just counts.

    Args:
        buf_plugin: The plugin under test.
        tmp_path: Temporary directory for the proto file.
    """
    proto = tmp_path / "a.proto"
    proto.write_text('syntax = "proto3";\n')

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            buf_plugin,
            "_run_subprocess_result",
            side_effect=[
                _result(1, _FORMAT_DIFF),
                _result(1, _LINT_ISSUE),
                _err_result(1, "Failure: permission denied"),
            ],
        ):
            result = buf_plugin.fix([str(proto)], {})

    assert_that(result.success).is_false()
    assert_that(result.output).is_not_none().contains("permission denied")
    assert_that(result.execution_failed).is_true()
    assert_that(result.fixed_issues_count).is_none()
    assert_that(result.issues_count).is_equal_to(2)


def _mixed_result(returncode: int, stdout: str, stderr: str) -> SubprocessResult:
    """Build a SubprocessResult with both stdout and stderr populated.

    Args:
        returncode: The simulated process exit code.
        stdout: The simulated standard output.
        stderr: The simulated standard error.

    Returns:
        A SubprocessResult carrying both streams.
    """
    return SubprocessResult(
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        output=f"{stdout}{stderr}",
    )


def test_fix_aborts_when_initial_format_probe_fails(
    buf_plugin: BufPlugin,
    tmp_path: Path,
) -> None:
    """A failing initial format probe with no diff aborts before writing.

    Args:
        buf_plugin: The plugin under test.
        tmp_path: Temporary directory for the proto file.
    """
    proto = tmp_path / "a.proto"
    proto.write_text('syntax = "proto3";\n')

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            buf_plugin,
            "_run_subprocess_result",
            side_effect=[_err_result(2, "Failure: invalid buf.yaml")],
        ) as runner:
            result = buf_plugin.fix([str(proto)], {})

    assert_that(result.success).is_false()
    assert_that(result.output).is_not_none().contains("invalid buf.yaml")
    assert_that(result.execution_failed).is_true()
    assert_that(result.fixed_issues_count).is_none()
    assert_that(runner.call_count).is_equal_to(1)


def test_fix_aborts_when_initial_lint_probe_fails(
    buf_plugin: BufPlugin,
    tmp_path: Path,
) -> None:
    """A failing initial lint probe with no findings aborts before writing.

    Args:
        buf_plugin: The plugin under test.
        tmp_path: Temporary directory for the proto file.
    """
    proto = tmp_path / "a.proto"
    proto.write_text('syntax="proto3";\n')

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            buf_plugin,
            "_run_subprocess_result",
            side_effect=[
                _result(100, _FORMAT_DIFF),
                _err_result(2, "Failure: module resolution failed"),
            ],
        ) as runner:
            result = buf_plugin.fix([str(proto)], {})

    assert_that(result.success).is_false()
    assert_that(result.output).is_not_none().contains("module resolution failed")
    assert_that(result.execution_failed).is_true()
    assert_that(result.fixed_issues_count).is_none()
    assert_that(result.remaining_issues_count).is_none()
    assert_that(result.issues_count).is_equal_to(1)
    assert_that(runner.call_count).is_equal_to(2)


def test_fix_reports_format_error_when_lint_has_remaining_issues(
    buf_plugin: BufPlugin,
    tmp_path: Path,
) -> None:
    """A failed format re-check is reported even when lint has findings.

    Args:
        buf_plugin: The plugin under test.
        tmp_path: Temporary directory for the proto file.
    """
    proto = tmp_path / "a.proto"
    proto.write_text('syntax="proto3";\npackage a;\n')

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            buf_plugin,
            "_run_subprocess_result",
            side_effect=[
                _result(100, _FORMAT_DIFF),  # initial format check
                _result(100, _LINT_ISSUE),  # initial lint check
                _result(0, ""),  # write
                _err_result(2, "Failure: format verify blew up"),  # final format
                _mixed_result(100, _LINT_ISSUE, "warning: noisy"),  # final lint
            ],
        ):
            result = buf_plugin.fix([str(proto)], {})

    assert_that(result.success).is_false()
    assert_that(result.output).is_not_none().contains("format verify blew up")
    assert_that(result.output).is_not_none().does_not_contain("warning: noisy")
    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.outcome.accounting).is_equal_to(
        FixUnmeasured("Failure: format verify blew up", initial=2),
    )


def test_fix_reports_both_verification_errors(
    buf_plugin: BufPlugin,
    tmp_path: Path,
) -> None:
    """Both verification failures are surfaced when neither pass parses.

    Args:
        buf_plugin: The plugin under test.
        tmp_path: Temporary directory for the proto file.
    """
    proto = tmp_path / "a.proto"
    proto.write_text('syntax="proto3";\n')

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            buf_plugin,
            "_run_subprocess_result",
            side_effect=[
                _result(100, _FORMAT_DIFF),  # initial format check
                _result(0, ""),  # initial lint check
                _result(0, ""),  # write
                _err_result(2, "Failure: format verify blew up"),  # final format
                _err_result(2, "Failure: lint verify blew up"),  # final lint
            ],
        ):
            result = buf_plugin.fix([str(proto)], {})

    assert_that(result.success).is_false()
    assert_that(result.output).is_not_none().contains("format verify blew up")
    assert_that(result.output).is_not_none().contains("lint verify blew up")


def test_check_runs_buf_from_the_project_root(
    buf_plugin: BufPlugin,
    tmp_path: Path,
) -> None:
    """Buf runs from the project root with ``.`` as the module input.

    The cwd comes from ``get_execution_cwd()`` (nearest project marker), not
    the selected files' directory, and the run is narrowed with ``--path``
    relative to that root.

    Args:
        buf_plugin: The plugin under test.
        tmp_path: Temporary directory used as the project root.
    """
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "fixture"\n')
    proto_dir = tmp_path / "proto" / "a" / "v1"
    proto_dir.mkdir(parents=True)
    proto = proto_dir / "thing.proto"
    proto.write_text('syntax = "proto3";\n\npackage a.v1;\n')

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            buf_plugin,
            "_run_subprocess_result",
            side_effect=[_result(0, ""), _result(0, "")],
        ) as runner:
            result = buf_plugin.check([str(proto)], {})

    assert_that(result.success).is_true()
    lint_call = runner.call_args_list[0].kwargs
    assert_that(lint_call["cwd"]).is_equal_to(str(tmp_path))
    cmd = lint_call["cmd"]
    assert_that(cmd).contains("lint")
    # The module input is the project root, expressed as ``.``.
    assert_that(cmd[cmd.index("lint") + 1]).is_equal_to(".")
    assert_that(cmd).contains("--path")
    assert_that(cmd[cmd.index("--path") + 1]).is_equal_to("proto/a/v1/thing.proto")
