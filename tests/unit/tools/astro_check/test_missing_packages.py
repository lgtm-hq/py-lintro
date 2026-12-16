"""astro-check never reports a pass for a check that did not run (#3630).

``astro check`` in a project without ``@astrojs/check`` and ``typescript``
offers to install them. With stdin closed and ``CI`` unset it prints that
prompt and exits 0; with ``CI`` set it refuses to install and exits 1. These
tests feed the plugin the output captured from both real runs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.models.core.tool_result import ToolResult
from lintro.tools.astro_check.definition import AstroCheckPlugin
from lintro.utils.result_reason import incomplete_note
from tests.unit.tools.astro_check.captured_output import (
    CLEAN_RUN,
    INSTALL_PROMPT_NO_CI,
    MISSING_PACKAGES_CI,
)


def _check_with_run(
    plugin: AstroCheckPlugin,
    project: Path,
    *,
    exit_ok: bool,
    output: str,
) -> ToolResult:
    """Run the plugin's check with astro replaced by a captured run.

    Args:
        plugin: The plugin under test.
        project: Astro project to check.
        exit_ok: Whether the captured run exited 0.
        output: The captured combined output.

    Returns:
        The plugin's result.
    """

    def run(**_kwargs: Any) -> tuple[bool, str]:
        return (exit_ok, output)

    with patch.object(plugin, "_run_subprocess", side_effect=run):
        return plugin.check([str(project)], {})


def test_missing_packages_is_an_execution_failure_with_install_hint(
    astro_check_plugin: AstroCheckPlugin,
    astro_project: Path,
) -> None:
    """Astro's CI refusal becomes an execution failure that says what to install.

    Args:
        astro_check_plugin: The plugin under test.
        astro_project: Minimal Astro project fixture.
    """
    result = _check_with_run(
        astro_check_plugin,
        astro_project,
        exit_ok=False,
        output=MISSING_PACKAGES_CI,
    )

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(incomplete_note(result)).is_equal_to(
        "incomplete: astro check did not run: the project does not have "
        "@astrojs/check and typescript installed",
    )
    assert_that(result.output).contains(
        "bun add -d @astrojs/check typescript",
        "npm install -D @astrojs/check typescript",
        "Please manually install them into your project",
    )
    assert_that(result.output).does_not_contain("\x1b[")


def test_install_prompt_with_exit_zero_is_not_a_pass(
    astro_check_plugin: AstroCheckPlugin,
    astro_project: Path,
) -> None:
    """A zero exit that printed no result summary checked nothing.

    Args:
        astro_check_plugin: The plugin under test.
        astro_project: Minimal Astro project fixture.
    """
    result = _check_with_run(
        astro_check_plugin,
        astro_project,
        exit_ok=True,
        output=INSTALL_PROMPT_NO_CI,
    )

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(incomplete_note(result)).is_equal_to(
        "incomplete: astro check exited 0 without reporting a result, "
        "so nothing was checked",
    )


def test_clean_run_with_result_summary_passes(
    astro_check_plugin: AstroCheckPlugin,
    astro_project: Path,
) -> None:
    """A zero exit with astro's result summary is a clean verdict.

    Args:
        astro_check_plugin: The plugin under test.
        astro_project: Minimal Astro project fixture.
    """
    result = _check_with_run(
        astro_check_plugin,
        astro_project,
        exit_ok=True,
        output=CLEAN_RUN,
    )

    assert_that(result.success).is_true()
    assert_that(result.execution_failed).is_false()
    assert_that(result.inspected_files).is_true()
    assert_that(incomplete_note(result)).is_none()


@pytest.mark.parametrize(
    ("output", "first_line"),
    [
        (
            "\x1b[31m[ERROR] [check]\x1b[39m astro check does not currently "
            "support TypeScript 7.0.\n",
            "[ERROR] [check] astro check does not currently support TypeScript 7.0.",
        ),
        ("", "astro check execution failed."),
    ],
    ids=["astro-error", "no-output"],
)
def test_other_failures_without_findings_lead_with_astro_output(
    astro_check_plugin: AstroCheckPlugin,
    astro_project: Path,
    output: str,
    first_line: str,
) -> None:
    """A non-zero exit without findings is an execution failure, quoted as is.

    Args:
        astro_check_plugin: The plugin under test.
        astro_project: Minimal Astro project fixture.
        output: Astro's captured output.
        first_line: The first line the result should lead with.
    """
    result = _check_with_run(
        astro_check_plugin,
        astro_project,
        exit_ok=False,
        output=output,
    )

    assert_that(result.execution_failed).is_true()
    assert_that((result.output or "").splitlines()[0]).is_equal_to(first_line)
