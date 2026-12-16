"""Tests for the shared per-file fix runner (issue #2311).

The runner's happy paths are exercised by the per-tool suites; these tests
cover the execution-failure and verification branches that a tool's own tests
do not reach, using the definitions that drive each verify mode.
"""

from __future__ import annotations

import subprocess  # nosec B404 - only TimeoutExpired is constructed here
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.models.core.tool_result import ToolResult
from lintro.parsers.dotenv_linter.dotenv_linter_parser import (
    parse_dotenv_linter_output,
)
from lintro.tools.core.fix_runner import (
    PerFileFixPolicy,
    VerifyMode,
    run_per_file_fix,
)
from lintro.tools.dotenv_linter.definition import DotenvLinterPlugin
from lintro.tools.shfmt.definition import ShfmtPlugin
from lintro.tools.sqlfluff.definition import SqlfluffPlugin
from tests.unit.tools.subprocess_helpers import subprocess_result

#: A minimal shfmt diff, enough for the parser to report one issue.
SHFMT_DIFF: str = """--- script.sh.orig
+++ script.sh
@@ -1,2 +1,2 @@
 #!/bin/bash
-echo  "hi"
+echo "hi"
"""


def _sqlfluff_violations(count: int) -> str:
    """Render ``count`` sqlfluff violations in the JSON format the plugin asks for.

    Args:
        count: How many violations the lint run should report.

    Returns:
        A sqlfluff JSON lint report.
    """
    violations = ",\n".join(f"""            {{
                "start_line_no": {line},
                "start_line_pos": 1,
                "end_line_no": {line},
                "end_line_pos": 6,
                "code": "LT01",
                "description": "Keywords must be upper case.",
                "name": "capitalisation.keywords"
            }}""" for line in range(1, count + 1))
    return f"""[
    {{
        "filepath": "query.sql",
        "violations": [
{violations}
        ]
    }}
]"""


#: One dotenv-linter finding in its default text format.
DOTENV_FINDING: str = ".env:1 LowercaseKey: The foo key should be in uppercase\n"


def _fix_with_verification(plugin: DotenvLinterPlugin, path: Path) -> ToolResult:
    """Run the per-file runner with an explicit ``AFTER_SUCCESS`` policy.

    No built-in drives ``AFTER_SUCCESS`` since #2607 (every built-in declares
    ``CHECK`` and leaves the residual to the run-level verify pass), but the
    mode stays public API for external plugins, so the runner branch is
    exercised with the policy spelled out here rather than through a tool.

    Args:
        plugin: The dotenv-linter plugin supplying commands and parser.
        path: The file to fix.

    Returns:
        The aggregated fix result.
    """
    ctx = plugin.prepare(paths=[str(path)], options={}, no_files_message="none")
    assert not isinstance(ctx, ToolResult)
    return run_per_file_fix(
        ctx,
        plugin=plugin,
        check_command=plugin._check_command,
        fix_command=plugin._fix_command,
        parse=lambda output: parse_dotenv_linter_output(output=output),
        policy=PerFileFixPolicy(
            check_failure_message="dotenv-linter check failed",
            verify=VerifyMode.AFTER_SUCCESS,
            verify_failure_message="dotenv-linter recheck failed",
            report_verify_output=True,
        ),
    )


@pytest.fixture(autouse=True)
def _stub_version_check() -> Iterator[None]:
    """Stub the version precheck for the whole test, not just construction.

    Yields:
        None: While ``verify_tool_version`` is patched out.
    """
    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        yield


@pytest.fixture
def shell_script(tmp_path: Path) -> Path:
    """Write a shell script for the shfmt-backed cases.

    Args:
        tmp_path: Temporary directory for the file.

    Returns:
        Path to the created script.
    """
    script = tmp_path / "script.sh"
    script.write_text('#!/bin/bash\necho  "hi"\n')
    return script


def test_check_step_execution_error_is_reported_as_a_failure(
    shell_script: Path,
) -> None:
    """An OS error while detecting issues fails the file without fix metrics.

    Args:
        shell_script: Shell script the runner is pointed at.
    """
    plugin = ShfmtPlugin()
    with patch.object(
        plugin,
        "_run_subprocess_result",
        side_effect=OSError("no shfmt"),
    ):
        result = plugin.fix([str(shell_script)], {})

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(0)
    assert_that(result.output).is_not_none().contains("no shfmt")
    assert_that(result.inspected_files).is_false()


def test_fix_command_timeout_keeps_issues_with_unknown_counts(
    shell_script: Path,
) -> None:
    """A timeout during the fix keeps the detected issues, counts unknown.

    A timeout stays a timeout: it is not also an execution failure (#3401).

    Args:
        shell_script: Shell script the runner is pointed at.
    """
    plugin = ShfmtPlugin()
    with patch.object(
        plugin,
        "_run_subprocess_result",
        side_effect=[
            subprocess_result(False, SHFMT_DIFF),
            subprocess.TimeoutExpired(cmd=["shfmt"], timeout=1),
        ],
    ):
        result = plugin.fix([str(shell_script)], {})

    assert_that(result.success).is_false()
    assert_that(result.timed_out).is_true()
    assert_that(result.execution_failed).is_false()
    assert_that(result.inspected_files).is_false()
    assert_that(result.initial_issues_count).is_equal_to(1)
    assert_that(result.fixed_issues_count).is_none()
    assert_that(result.remaining_issues_count).is_none()
    assert_that(result.issues).is_length(1)


def test_fix_command_execution_error_keeps_issues_with_unknown_counts(
    shell_script: Path,
) -> None:
    """An OS error during the fix keeps the detected issues, counts unknown.

    The fix may have written before it failed, so nothing measured what
    remains (#3401).

    Args:
        shell_script: Shell script the runner is pointed at.
    """
    plugin = ShfmtPlugin()
    with patch.object(
        plugin,
        "_run_subprocess_result",
        side_effect=[subprocess_result(False, SHFMT_DIFF), OSError("write failed")],
    ):
        result = plugin.fix([str(shell_script)], {})

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.initial_issues_count).is_equal_to(1)
    assert_that(result.remaining_issues_count).is_none()
    assert_that(result.issues).is_length(1)
    assert_that(result.output).is_not_none().contains("write failed")
    assert_that(result.inspected_files).is_true()


def test_undeclared_fix_exit_is_an_execution_error(
    shell_script: Path,
) -> None:
    """A non-zero fix exit the policy does not declare is a failed fix.

    shfmt declares no findings status, so its exit 1 measured nothing: the
    detected issues are kept and the counts stay unknown (#3401).

    Args:
        shell_script: Shell script the runner is pointed at.
    """
    plugin = ShfmtPlugin()
    with patch.object(
        plugin,
        "_run_subprocess_result",
        side_effect=[
            subprocess_result(False, SHFMT_DIFF),
            subprocess_result(False, "shfmt: cannot write"),
        ],
    ):
        result = plugin.fix([str(shell_script)], {})

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.fixed_issues_count).is_none()
    assert_that(result.remaining_issues_count).is_none()
    assert_that(result.issues).is_length(1)
    assert_that(result.output).is_not_none().contains("cannot write", "exit code 1")


def test_verification_failure_conservatively_keeps_the_initial_issues(
    tmp_path: Path,
) -> None:
    """A broken verification run is neither "all fixed" nor "nothing fixed".

    It measured nothing, so the initial issues are kept and the fix counts
    stay unknown (#3401).

    Args:
        tmp_path: Temporary directory for the dotenv file.
    """
    env_file = tmp_path / ".env"
    env_file.write_text("foo=1\n")
    plugin = DotenvLinterPlugin()
    with patch.object(
        plugin,
        "_run_subprocess_result",
        side_effect=[
            subprocess_result(False, DOTENV_FINDING),
            subprocess_result(True, ""),
            subprocess_result(False, "dotenv-linter: cannot read"),
        ],
    ):
        result = _fix_with_verification(plugin, env_file)

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.initial_issues_count).is_equal_to(1)
    assert_that(result.fixed_issues_count).is_none()
    assert_that(result.remaining_issues_count).is_none()
    assert_that(result.issues).extracting("code").is_equal_to(["LowercaseKey"])


def test_verification_after_a_successful_fix_scores_the_survivors(
    tmp_path: Path,
) -> None:
    """VerifyMode.AFTER_SUCCESS re-reads the file to count what survived.

    Args:
        tmp_path: Temporary directory for the dotenv file.
    """
    # A project marker pins the anchor: without it ``get_execution_cwd``
    # returns the files' common ancestor, so the assertion below would pin the
    # no-marker fallback rather than the discovered root a real run resolves.
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\n')
    package_dir = tmp_path / "src"
    package_dir.mkdir()
    env_file = package_dir / ".env"
    env_file.write_text("foo=1\n")
    plugin = DotenvLinterPlugin()
    with patch.object(
        plugin,
        "_run_subprocess_result",
        side_effect=[
            subprocess_result(False, DOTENV_FINDING),
            subprocess_result(True, ""),
            subprocess_result(True, ""),
        ],
    ):
        result = _fix_with_verification(plugin, env_file)

    assert_that(result.success).is_true()
    assert_that(result.initial_issues_count).is_equal_to(1)
    assert_that(result.fixed_issues_count).is_equal_to(1)
    assert_that(result.remaining_issues_count).is_equal_to(0)
    # The stamped directory is the project root the per-file paths were
    # resolved from — the marker directory, not the file's own parent; the
    # run-level verify pass anchors relative issue paths there (#1743), so
    # dropping the stamp must fail a test.
    assert_that(result.cwd).is_equal_to(str(tmp_path))


def test_a_failed_fix_command_reports_every_initial_issue_as_remaining(
    tmp_path: Path,
) -> None:
    """A fix command that exits non-zero never scores a partial success.

    Since #1743 no policy re-lints after a failed fix: the run-level verify
    pass is the authority on what survived, and erring towards "nothing was
    fixed" here keeps the pre-verify number from under-reporting.

    Args:
        tmp_path: Temporary directory for the SQL file.
    """
    query = tmp_path / "query.sql"
    query.write_text("select 1\n")
    plugin = SqlfluffPlugin()
    with patch.object(
        plugin,
        "_run_subprocess_result",
        side_effect=[
            subprocess_result(False, _sqlfluff_violations(3)),
            subprocess_result(False, "1 unfixable violation"),
        ],
    ):
        result = plugin.fix([str(query)], {})

    assert_that(result.success).is_false()
    assert_that(result.initial_issues_count).is_equal_to(3)
    assert_that(result.fixed_issues_count).is_equal_to(0)
    assert_that(result.remaining_issues_count).is_equal_to(3)
    assert_that(result.issues).is_length(3)


def test_a_verifying_policy_requires_a_verification_failure_message() -> None:
    """A silent verify failure must not be able to read as a clean fix."""
    with pytest.raises(ValueError, match="verify_failure_message is required"):
        PerFileFixPolicy(
            check_failure_message="mytool check failed",
            verify=VerifyMode.AFTER_SUCCESS,
        )
