"""Unit tests for shfmt plugin execution."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

from assertpy import assert_that

from lintro.models.core.subprocess_result import SubprocessResult
from lintro.tools.shfmt.definition import ShfmtPlugin
from tests.test_samples_helpers import copy_sample
from tests.unit.tools.subprocess_helpers import subprocess_result

if TYPE_CHECKING:
    pass


# =============================================================================
# Tests for ShfmtPlugin.check method
# =============================================================================


def test_check_with_mocked_subprocess_success(
    shfmt_plugin: ShfmtPlugin,
    tmp_path: Path,
) -> None:
    """Check returns success when no issues found.

    Args:
        shfmt_plugin: The ShfmtPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    test_file = copy_sample(
        tmp_path,
        "tools",
        "shell",
        "shfmt",
        "shfmt_hello.sh",
        dest_name="test_script.sh",
    )

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            shfmt_plugin,
            "_run_subprocess_result",
            return_value=subprocess_result(True, ""),
        ):
            result = shfmt_plugin.check([str(test_file)], {})

    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)


def test_check_with_mocked_subprocess_issues(
    shfmt_plugin: ShfmtPlugin,
    tmp_path: Path,
) -> None:
    """Check returns issues when shfmt finds formatting problems.

    Args:
        shfmt_plugin: The ShfmtPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    test_file = copy_sample(
        tmp_path,
        "tools",
        "shell",
        "shfmt",
        "shfmt_violations_compact.sh",
        dest_name="test_script.sh",
    )

    shfmt_diff_output = f"""--- {test_file}
+++ {test_file}
@@ -1,4 +1,4 @@
 #!/bin/bash
-if [  "$foo" = "bar" ]; then
+if [ "$foo" = "bar" ]; then
 echo "match"
 fi"""

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            shfmt_plugin,
            "_run_subprocess_result",
            return_value=subprocess_result(False, shfmt_diff_output),
        ):
            result = shfmt_plugin.check([str(test_file)], {})

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_greater_than(0)


def test_check_with_no_shell_files(
    shfmt_plugin: ShfmtPlugin,
    tmp_path: Path,
) -> None:
    """Check returns success when no shell files found.

    Args:
        shfmt_plugin: The ShfmtPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    non_sh_file = tmp_path / "test.txt"
    non_sh_file.write_text("Not a shell file")

    with patch.object(shfmt_plugin, "_verify_tool_version", return_value=None):
        result = shfmt_plugin.check([str(non_sh_file)], {})

    assert_that(result.success).is_true()
    assert_that(result.output).is_not_none().contains("No")


# =============================================================================
# Tests for ShfmtPlugin.fix method
# =============================================================================


def test_fix_with_mocked_subprocess_success(
    shfmt_plugin: ShfmtPlugin,
    tmp_path: Path,
) -> None:
    """Fix returns success when fixes are applied.

    Args:
        shfmt_plugin: The ShfmtPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    test_file = copy_sample(
        tmp_path,
        "tools",
        "shell",
        "shfmt",
        "shfmt_violations_compact.sh",
        dest_name="test_script.sh",
    )

    shfmt_diff_output = f"""--- {test_file}
+++ {test_file}
@@ -1,4 +1,4 @@
 #!/bin/bash
-if [  "$foo" = "bar" ]; then
+if [ "$foo" = "bar" ]; then
 echo "match"
 fi"""

    call_count = 0

    def mock_run_subprocess(
        cmd: list[str],
        timeout: int,
        cwd: str | None = None,
        *args: object,
    ) -> SubprocessResult:
        """Mock subprocess that returns diff on check, success on fix.

        Args:
            cmd: Command list.
            timeout: Timeout in seconds.
            cwd: Working directory.
            *args: Remaining settings supplied by the legacy subprocess wrapper.

        Returns:
            Tuple of (success, output).
        """
        nonlocal call_count
        call_count += 1
        # First call is check with -d flag
        if "-d" in cmd:
            return subprocess_result(False, shfmt_diff_output)
        # Second call is fix with -w flag
        return subprocess_result(True, "")

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            shfmt_plugin,
            "_run_subprocess_result",
            side_effect=mock_run_subprocess,
        ):
            result = shfmt_plugin.fix([str(test_file)], {})

    assert_that(result.success).is_true()
    assert_that(result.fixed_issues_count).is_greater_than(0)
    # Verify the mock was called expected number of times (check + fix)
    assert_that(call_count).is_equal_to(2)


def test_fix_with_nothing_to_fix(
    shfmt_plugin: ShfmtPlugin,
    tmp_path: Path,
) -> None:
    """Fix returns success when no fixes needed.

    Args:
        shfmt_plugin: The ShfmtPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    test_file = copy_sample(
        tmp_path,
        "tools",
        "shell",
        "shfmt",
        "shfmt_hello.sh",
        dest_name="test_script.sh",
    )

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            shfmt_plugin,
            "_run_subprocess_result",
            return_value=subprocess_result(True, ""),
        ):
            result = shfmt_plugin.fix([str(test_file)], {})

    assert_that(result.success).is_true()
    assert_that(result.output).is_not_none().contains("No fixes needed")
