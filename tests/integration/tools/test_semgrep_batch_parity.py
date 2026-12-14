"""Batched Semgrep scans report what one invocation and native Semgrep do (#3655).

The real semgrep binary scans a fixture tree three ways: through lintro in one
invocation, through lintro forced into one file per batch, and natively with
``semgrep scan <dir>``. All three must report the same findings.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404 - runs the real semgrep binary, shell disabled
from collections.abc import Callable
from pathlib import Path
from typing import cast
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.models.core.tool_result import ToolResult
from lintro.tools.core.argv_batching import argv_cost
from lintro.tools.semgrep.definition import SemgrepPlugin
from tests.integration._tools import require_tool

pytestmark = require_tool("semgrep")

RULES = """rules:
  - id: no-eval
    pattern: eval(...)
    message: avoid eval
    languages: [python]
    severity: WARNING
  - id: no-os-system
    pattern: os.system(...)
    message: avoid os.system
    languages: [python]
    severity: ERROR
"""

SOURCES = {
    "a.py": "eval(x)\n",
    "b.py": "import os\nos.system(cmd)\n",
    "clean.py": "value = 1\n",
    "pkg/c.py": "import os\neval(y)\nos.system(z)\n",
    "pkg/d.py": "def f():\n    return 2\n",
    "pkg/deeper/e.py": "eval(z)\n",
}

Finding = tuple[str, int, str]


@pytest.fixture
def fixture_tree(tmp_path: Path) -> Path:
    """Write the sources and the rule file.

    Args:
        tmp_path: Directory for the tree.

    Returns:
        The source directory; the rules sit beside it.
    """
    root = tmp_path / "src"
    for name, text in SOURCES.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    (tmp_path / "rules.yml").write_text(RULES)
    return root


def _lintro_findings(
    get_plugin: Callable[[str], object],
    root: Path,
    *,
    one_per_batch: bool,
) -> tuple[ToolResult, list[Finding], int]:
    """Scan the tree through lintro.

    Args:
        get_plugin: Factory for a fresh plugin.
        root: Source directory.
        one_per_batch: Shrink the argv budget to one file per batch.

    Returns:
        The result, its findings and the number of Semgrep invocations.
    """
    plugin = cast(SemgrepPlugin, get_plugin("semgrep"))
    plugin.set_options(config=str(root.parent / "rules.yml"), metrics="off")
    prefix = plugin._build_check_command(files=[], cwd=str(root))
    # No room for any path: chunk_paths then emits every file alone.
    budget = argv_cost(prefix) + 1
    runner = plugin._run_subprocess_result
    calls: list[list[str]] = []

    def counting(cmd: list[str], **kwargs: object) -> object:
        """Record each invocation, then run it.

        Args:
            cmd: Command line.
            **kwargs: Timeout and working directory, passed through.

        Returns:
            The real subprocess result.
        """
        calls.append(cmd)
        return runner(cmd, **kwargs)  # type: ignore[arg-type]

    with (
        patch.object(plugin, "_run_subprocess_result", side_effect=counting),
        patch(
            "lintro.tools.core.argv_batching.argv_byte_budget",
            return_value=budget if one_per_batch else 1 << 20,
        ),
    ):
        result = plugin.check([str(root)], {})
    findings = sorted(
        (
            (
                os.path.relpath(os.path.join(root, issue.file), root)
                if not os.path.isabs(issue.file)
                else os.path.relpath(issue.file, root)
            ),
            issue.line,
            str(getattr(issue, "check_id", "")).rsplit(".", 1)[-1],
        )
        for issue in result.issues or []
    )
    return result, findings, len(calls)


def _native_findings(root: Path) -> list[Finding]:
    """Scan the tree with native Semgrep in directory mode.

    Args:
        root: Source directory.

    Returns:
        The findings native Semgrep reports.
    """
    semgrep = shutil.which("semgrep")
    assert_that(semgrep).is_not_none()
    proc = subprocess.run(  # nosec B603 - fixed argv, shell disabled
        [
            cast(str, semgrep),
            "scan",
            "--json",
            "--metrics",
            "off",
            "--config",
            str(root.parent / "rules.yml"),
            ".",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    report = json.loads(proc.stdout)
    return sorted(
        (
            os.path.normpath(result["path"]),
            result["start"]["line"],
            result["check_id"].rsplit(".", 1)[-1],
        )
        for result in report["results"]
    )


def test_batched_scan_matches_single_invocation_and_native_semgrep(
    get_plugin: Callable[[str], object],
    fixture_tree: Path,
) -> None:
    """One file per batch gives the same findings as one invocation and native.

    Args:
        get_plugin: Factory for a fresh plugin.
        fixture_tree: Source directory with known findings.
    """
    single, single_findings, single_calls = _lintro_findings(
        get_plugin,
        fixture_tree,
        one_per_batch=False,
    )
    batched, batched_findings, batched_calls = _lintro_findings(
        get_plugin,
        fixture_tree,
        one_per_batch=True,
    )

    assert_that(single_calls).is_equal_to(1)
    assert_that(batched_calls).is_equal_to(len(SOURCES))
    assert_that(single_findings).is_length(5)
    assert_that(batched_findings).is_equal_to(single_findings)
    assert_that(batched_findings).is_equal_to(_native_findings(fixture_tree))
    assert_that(batched.execution_failed).is_false()
    assert_that(batched.inspected_files).is_true()
    assert_that((batched.success, batched.issues_count)).is_equal_to(
        (single.success, single.issues_count),
    )
