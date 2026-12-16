"""Unit tests for gitleaks plugin error handling and edge cases."""

from __future__ import annotations

import subprocess  # nosec B404 - subprocess is used to drive the tool/CLI under test; invocations use shell=False
from pathlib import Path
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.tools.gitleaks.definition import GitleaksPlugin
from tests.test_samples_helpers import copy_sample


def test_check_with_timeout(
    gitleaks_plugin: GitleaksPlugin,
    tmp_path: Path,
) -> None:
    """Check handles timeout correctly.

    Args:
        gitleaks_plugin: The GitleaksPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    test_file = copy_sample(
        tmp_path,
        "tools",
        "security",
        "gitleaks",
        "gitleaks_test_module.py",
        dest_name="test_module.py",
    )

    with patch.object(
        gitleaks_plugin,
        "_run_subprocess_result",
        side_effect=subprocess.TimeoutExpired(cmd=["gitleaks"], timeout=60),
    ):
        result = gitleaks_plugin.check([str(test_file)], {})

    assert_that(result.success).is_false()
    assert_that(result.output).is_not_none().contains("timed out")


def test_check_with_execution_failure(
    gitleaks_plugin: GitleaksPlugin,
    tmp_path: Path,
) -> None:
    """Check handles execution failure correctly.

    Args:
        gitleaks_plugin: The GitleaksPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    test_file = copy_sample(
        tmp_path,
        "tools",
        "security",
        "gitleaks",
        "gitleaks_test_module.py",
        dest_name="test_module.py",
    )

    with patch.object(
        gitleaks_plugin,
        "_run_subprocess_result",
        side_effect=OSError("Failed to execute gitleaks"),
    ):
        result = gitleaks_plugin.check([str(test_file)], {})

    assert_that(result.success).is_false()
    assert_that(result.output).is_not_none().contains("Gitleaks failed")


def test_fix_raises_not_implemented_error(
    gitleaks_plugin: GitleaksPlugin,
    tmp_path: Path,
) -> None:
    """Fix method raises NotImplementedError.

    Args:
        gitleaks_plugin: The GitleaksPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    test_file = copy_sample(
        tmp_path,
        "tools",
        "security",
        "gitleaks",
        "gitleaks_generic_secret.py",
        dest_name="test_module.py",
    )

    with pytest.raises(NotImplementedError, match="cannot automatically fix"):
        gitleaks_plugin.fix([str(test_file)], {})
