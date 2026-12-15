"""The verify fold against real clippy and dotenv-linter runs (#3366).

Each test drives the same sequence ``lintro fmt`` does: fingerprint the
candidates, run the tool's fix, narrow the verify scope to the files that
changed, run the tool's check over it and fold the result. Every module-level
gate skips when its tool is missing, outside the tools image.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.models.core.tool_result import ToolResult
from lintro.plugins.base import BaseToolPlugin
from lintro.tools.clippy.definition import ClippyPlugin
from lintro.tools.core.verify_pass import (
    capture_verify_baseline,
    fold_verify_results,
    resolve_verify_scope,
    run_verify_pass,
)
from lintro.tools.dotenv_linter.definition import DotenvLinterPlugin
from lintro.tools.ruff.definition import RuffPlugin
from tests.conftest import run_git
from tests.integration._tools import require_command, require_tool

_clippy = require_tool(
    "cargo",
    version_args=["clippy", "--version"],
    pin="clippy",
    label="cargo clippy",
)
_dotenv_linter = require_command(
    "dotenv-linter",
    DotenvLinterPlugin()._get_executable_command(tool_name="dotenv-linter"),
)


def _fmt(plugin: BaseToolPlugin, root: Path) -> ToolResult:
    """Run one tool's fix and the verify pass over ``root``, then fold.

    Args:
        plugin: The tool to run; a fresh copy of it verifies.
        root: Directory handed to the run.

    Returns:
        The folded result ``lintro fmt`` reports for the tool.
    """
    name = plugin.definition.name
    baseline = capture_verify_baseline(
        tools_to_run=[name],
        paths=[str(root)],
        exclude=None,
        include_venv=False,
    )
    results = [plugin.fix([str(root)], {})]
    scope = resolve_verify_scope(baseline)
    outcomes = run_verify_pass(
        tools_to_run=[name],
        scope=scope,
        configure=lambda tool_name: type(plugin)(),
    )
    fold_verify_results(mutation_results=results, verify_results=outcomes, scope=scope)
    return results[0]


def _counts(result: ToolResult) -> tuple[int | None, int | None, int | None]:
    """Read the initial, fixed and remaining counts of a folded result.

    Args:
        result: A folded result.

    Returns:
        ``(initial, fixed, remaining)``.
    """
    return (
        result.initial_issues_count,
        result.fixed_issues_count,
        result.remaining_issues_count,
    )


@_clippy
def test_clippy_finding_in_an_unchanged_member_is_not_reported_fixed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fixing member ``a`` does not make member ``b``'s finding go away.

    ``needless_return`` in ``a`` is fixed and rewrites ``a/src/main.rs``.
    ``eq_op`` in ``b`` has no fix, so ``b`` never changes and the verify check,
    handed only the changed file, lints package ``a`` alone.

    Args:
        tmp_path: Workspace directory.
        monkeypatch: Keeps Cargo offline.
    """
    monkeypatch.setenv("CARGO_NET_OFFLINE", "true")
    monkeypatch.setenv("CARGO_TERM_COLOR", "never")
    (tmp_path / "Cargo.toml").write_text(
        '[workspace]\nmembers = ["a", "b"]\nresolver = "2"\n',
    )
    sources = {
        "a": 'fn value() -> i32 { return 7; }\nfn main() { println!("{}", value()); }\n',
        "b": '#![warn(clippy::eq_op)]\nfn main() { println!("{}", 1 == 1); }\n',
    }
    for name, source in sources.items():
        (tmp_path / name / "src").mkdir(parents=True)
        (tmp_path / name / "Cargo.toml").write_text(
            f'[package]\nname = "{name}"\nversion = "0.1.0"\nedition = "2021"\n',
        )
        (tmp_path / name / "src" / "main.rs").write_text(source)
    run_git(["git", "init", "--quiet"], cwd=tmp_path)

    folded = _fmt(ClippyPlugin(), tmp_path)

    initial, fixed, remaining = _counts(folded)
    assert_that((tmp_path / "a" / "src" / "main.rs").read_text()).does_not_contain(
        "return 7",
    )
    assert_that(remaining).is_not_none().is_positive()
    assert_that(fixed).is_not_none().is_positive()
    assert_that(initial).is_equal_to((fixed or 0) + (remaining or 0))
    assert_that(folded.issues).extracting("code").contains_only("clippy::eq_op")
    assert_that(folded.issues).extracting("file").contains_only("b/src/main.rs")
    assert_that(folded.success).is_false()


@_dotenv_linter
def test_dotenv_finding_a_fix_left_is_not_auto_fixable(tmp_path: Path) -> None:
    """dotenv-linter cannot fix an empty key, so it is not offered as fixable.

    Args:
        tmp_path: Directory holding the ``.env`` file.
    """
    env_file = tmp_path / ".env"
    env_file.write_text("=1\nfoo=1\n")

    folded = _fmt(DotenvLinterPlugin(), tmp_path)

    assert_that(env_file.read_text()).contains("FOO=1")
    assert_that(_counts(folded)).is_equal_to((2, 1, 1))
    assert_that(folded.issues).extracting("code").is_equal_to(["LeadingCharacter"])
    assert_that(folded.issues).extracting("fixable").is_equal_to([False])


@require_tool("ruff")
def test_ruff_lint_finding_stays_fixable_when_lint_fix_was_off(tmp_path: Path) -> None:
    """A format-only Ruff run never tried the lint fix, so F401 stays fixable.

    Args:
        tmp_path: Directory holding the Python file.
    """
    target = tmp_path / "example.py"
    target.write_text("import os\n\nx=1\n")
    plugin = RuffPlugin()
    plugin.set_options(lint_fix=False)

    folded = _fmt(plugin, tmp_path)

    assert_that(target.read_text()).contains("x = 1")
    unused = [issue for issue in folded.issues if issue.get_code() == "F401"]
    assert_that(unused).extracting("fixable").is_equal_to([True])
