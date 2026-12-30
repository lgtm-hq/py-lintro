"""Both forms of verification select by name and compare by destination."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from assertpy import assert_that

from lintro.ai.models import AIFixSuggestion
from lintro.ai.rerun import apply_rerun_results
from lintro.ai.validation import ValidationResult, validate_applied_fixes, verify_fixes
from lintro.enums.action import Action
from lintro.models.core.tool_result import ToolResult
from lintro.models.core.unit_coverage import unit_coverage
from lintro.parsers.base_issue import BaseIssue
from lintro.utils.fingerprint_baseline import relative_file
from lintro.utils.json_output import serialize_tool_result

from .conftest import MockIssue


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """Create root and nested namesakes, with file and directory aliases."""
    (tmp_path / "pkg/child").mkdir(parents=True)
    for name in ("a.py", "pkg/a.py", "pkg/b.py"):
        (tmp_path / name).write_text("x = 1\n")
    (tmp_path / "al").symlink_to("pkg", target_is_directory=True)
    (tmp_path / "link").symlink_to("pkg/child", target_is_directory=True)
    (tmp_path / "source.py").symlink_to("pkg/a.py")
    return tmp_path


@pytest.fixture(params=["combined", "standalone"])
def mode(request: pytest.FixtureRequest) -> str:
    """Exercise both public recheck paths."""
    return str(request.param)


def _report(cwd: Path | None, *names: str) -> ToolResult:
    """Build a report with one issue per name."""
    return ToolResult(
        name="typos",
        cwd=str(cwd) if cwd else None,
        success=not names,
        issues_count=len(names),
        issues=[MockIssue(file=name, code="B101", line=3) for name in names],
    )


def _run(
    mode: str,
    root: Path,
    fresh: ToolResult,
    *names: str,
    code: str = "B101",
    original_cwd: Path | None = None,
    check: Callable[..., ToolResult] | None = None,
) -> tuple[ValidationResult, list[str], ToolResult]:
    """Run a stubbed recheck and return its verdict, inputs and published row."""
    fixes = [
        AIFixSuggestion(
            file=str(original_cwd / name) if original_cwd else name,
            tool_name=fresh.name,
            code=code,
            line=3,
        )
        for name in names
    ]
    original = replace(_report(original_cwd, *names), name=fresh.name)
    grouped: dict[str, tuple[ToolResult, list[BaseIssue]]] = {
        fresh.name: (original, list(original.issues)),
    }
    tool = MagicMock()
    tool.copy_for_execution.return_value = tool
    tool.check.return_value = fresh
    tool.check.side_effect = check
    with patch("lintro.tools.tool_manager.get_tool", return_value=tool):
        if mode == "combined":
            result = verify_fixes(
                applied_suggestions=fixes,
                by_tool=grouped,
                workspace_root=root,
            )
        else:
            result = validate_applied_fixes(fixes, workspace_root=root)
    if result is None:
        pytest.fail("No measurement")
    return result, tool.check.call_args.args[0], grouped[fresh.name][0]


@pytest.mark.parametrize(
    ("selected", "directory", "reported", "expected"),
    [
        ("pkg/a.py", "pkg", "a.py", (0, 1, 0)),
        ("a.py", "pkg", "a.py", (1, 0, 1)),
        ("pkg/a.py", None, "pkg/a.py", (0, 1, 0)),
        ("link/../a.py", "pkg", "a.py", (0, 1, 0)),
        ("al/a.py", "al", "a.py", (0, 1, 0)),
        ("al/a.py", "al", "../pkg/a.py", (0, 1, 0)),
    ],
)
def test_nested_project(
    tree: Path,
    mode: str,
    selected: str,
    directory: str | None,
    reported: str,
    expected: tuple[int, int, int],
) -> None:
    """An issue relative to the nested check belongs to its physical file."""
    fresh = _report(tree / directory if directory else None, reported)
    result, paths, row = _run(mode, tree, fresh, selected)
    assert_that(paths).is_equal_to(
        [str(tree / ("pkg/a.py" if ".." in selected else selected))],
    )
    counts = result.verified, result.unverified, result.new_issues
    assert_that(counts).is_equal_to(expected)
    if mode == "combined":
        assert_that(row.cwd).is_equal_to(str(tree))
        name = str(tree / "pkg/a.py") if result.verified else selected
        assert_that(row.issues[0].file).is_equal_to(name)


@pytest.mark.parametrize("tool", ["black", "ruff"])
@pytest.mark.parametrize("selected", ["source.py", "al/a.py"])
@pytest.mark.parametrize("covered", [True, False])
def test_exact_inspection(
    tree: Path,
    mode: str,
    tool: str,
    selected: str,
    covered: bool,
) -> None:
    """Only positive inspection evidence for the destination confirms the fix."""
    fresh = replace(
        _report(tree),
        name=tool,
        inspected_paths=frozenset({str(tree / "pkg/a.py")}) if covered else None,
    )
    result, paths, _ = _run(mode, tree, fresh, selected)
    assert_that(paths).is_equal_to([str(tree / selected)])
    assert_that(result.verified).is_equal_to(int(covered))


@pytest.mark.parametrize("scope", ["file", "unit", "pair", "format", "supplement"])
def test_scope_limits(tree: Path, mode: str, scope: str) -> None:
    """An unmeasured file, project, pair or formatter cannot confirm a fix."""
    code = {"format": "FORMAT", "pair": "E501", "supplement": "E501"}.get(scope, "X")
    tool = {"FORMAT": "ruff", "E501": "black"}.get(code, "typos")
    fixed = str(tree / "pkg/a.py")
    fresh = replace(
        _report(tree),
        name=tool,
        checked_units=unit_coverage("Cargo.toml", []) if scope == "unit" else None,
        inspected_paths=frozenset() if scope == "file" else frozenset({fixed}),
        uninspected_codes=frozenset({code} if code != "X" else ()),
        unmeasured_findings=frozenset({(fixed, code)} if scope == "pair" else ()),
    )
    result, paths, _ = _run(mode, tree, fresh, "pkg/../source.py", code=code)
    assert_that(paths).is_equal_to([str(tree / "source.py")])
    assert_that(result.verified).is_equal_to(int(scope == "supplement"))


def test_one_finding_blocks_all_aliases(tree: Path, mode: str) -> None:
    """A single surviving issue cannot certify another name for the same file."""
    result, _, _ = _run(mode, tree, _report(tree, "pkg/a.py"), "source.py", "pkg/a.py")
    assert_that((result.verified, result.unverified)).is_equal_to((0, 2))


def test_another_finding_does_not_hold_back_a_good_fix(
    tree: Path,
    mode: str,
) -> None:
    """A different rule still open in a linked file says nothing of this fix."""
    names = ("source.py", "pkg/a.py")
    fresh = replace(
        _report(tree, *names),
        name="ruff",
        inspected_paths=frozenset({str(tree / "pkg/a.py")}),
    )
    result, _, _ = _run(mode, tree, fresh, *names, code="F401")
    assert_that((result.verified, result.unverified)).is_equal_to((2, 0))


@pytest.mark.parametrize("alias", ["source.py", "al/a.py"])
def test_distinct_inputs_survive_json(tree: Path, alias: str) -> None:
    """Retain both native diagnostics when both spellings were checked."""
    names = [alias, "pkg/a.py"]
    result, paths, row = _run("combined", tree, _report(tree, *names), *names)
    assert_that(paths).is_equal_to(sorted(str(tree / n) for n in names))
    assert_that(result.unverified).is_equal_to(2)
    assert_that([i.file for i in row.issues]).is_equal_to(names)
    report = serialize_tool_result(row, action=Action.CHECK)
    assert_that(report["issues_count"]).is_equal_to(2)
    assert_that([i["file"] for i in report["issues"]]).is_equal_to(names)


def test_published_paths(tree: Path) -> None:
    """Rebase new files, preserve known names and leave the fresh result intact."""
    original = _report(tree, "pkg/a.py")
    fresh = _report(tree / "pkg", "a.py", "b.py")
    grouped: dict[str, tuple[ToolResult, list[BaseIssue]]] = {
        original.name: (original, list(original.issues)),
    }
    apply_rerun_results(by_tool=grouped, rerun_results=[fresh])
    row = grouped[original.name][0]
    files = [issue.file for issue in row.issues]
    assert_that(files).is_equal_to(["pkg/a.py", str(tree / "pkg/b.py")])
    assert_that([i.file for i in fresh.issues]).is_equal_to(["a.py", "b.py"])
    assert_that(
        [relative_file(f, root=tree, cwd=row.cwd) for f in files],
    ).is_equal_to(["pkg/a.py", "pkg/b.py"])


def test_working_directory_alias(tree: Path) -> None:
    """Two names for the working directory still name one report."""
    result, paths, row = _run(
        "combined",
        tree,
        _report(tree / "pkg", "a.py", "b.py"),
        "a.py",
        original_cwd=tree / "al",
    )
    assert_that(result.details[0]).contains("issue still present")
    assert_that(Path(paths[0]).resolve()).is_equal_to(tree / "pkg/a.py")
    assert_that([i.file for i in row.issues]).is_equal_to(["a.py", "b.py"])


@pytest.mark.parametrize("failed", [True, False])
def test_black_verbose_report(tree: Path, failed: bool) -> None:
    """Private discovery output must never displace the actual Black verdict."""
    message = "error: cannot parse: a.py" if failed else "would reformat a.py"
    trace = "Traceback (most recent call last):\n" if failed else ""
    fresh = replace(
        _report(tree, *([] if failed else ["a.py"])),
        name="black",
        success=False,
        execution_failed=failed,
        output=f'Found input source: "a.py"\n{trace}{message}',
    )
    result, _, row = _run("combined", tree, fresh, "a.py")
    evidence = result.details[0] if failed else row.output
    assert_that(evidence).contains(message).does_not_contain("Found input source")


@pytest.mark.parametrize("tool", ["black", "ruff"])
@pytest.mark.parametrize("case", ["plain", "clean", "link", "real", "both", "missing"])
def test_alias_batches(tree: Path, mode: str, tool: str, case: str) -> None:
    """Only a duplicate destination needs another call or shares a verdict."""
    names = ["a.py", "pkg/b.py", "pkg/a.py"]
    if case != "plain":
        names.append("source.py")
    broken = {"pkg/b.py"}
    if case in {"link", "both"}:
        broken.add("source.py")
    if case in {"real", "both"}:
        broken.add("pkg/a.py")
    batches: list[list[str]] = []

    def check(files: list[str], options: dict[str, object]) -> ToolResult:
        """Model native rejection of duplicate inputs and a nested batch root."""
        batch = [str(Path(f).relative_to(tree)) for f in files]
        batches.append(batch)
        covered = frozenset(str(Path(f).resolve()) for f in files)
        inspected = len(covered) == len(files) and not (
            case == "missing" and "source.py" in batch
        )
        cwd = tree / "pkg" if len(batches) > 1 else tree
        issues = [
            str((tree / name).resolve().relative_to(cwd))
            for name in batch
            if name in broken
        ]
        return replace(
            _report(cwd, *issues),
            name=tool,
            inspected_paths=covered if inspected else None,
        )

    result, _, row = _run(
        mode,
        tree,
        replace(_report(tree), name=tool),
        *names,
        check=check,
    )
    verified = len(names) - 1 if case in {"clean", "plain"} else 1
    assert_that((result.verified, result.unverified, result.new_issues)).is_equal_to(
        (verified, len(names) - verified, 0),
    )
    assert_that(batches).is_length(1 if case == "plain" else 2)
    assert_that(sorted(n for batch in batches for n in batch)).is_equal_to(
        sorted(names),
    )
    if mode == "combined":
        report = serialize_tool_result(row, action=Action.CHECK)
        assert_that(sorted(i["file"] for i in report["issues"])).is_equal_to(
            sorted(broken),
        )


def test_repeated_findings_resolve_each_file_once_per_phase(
    tree: Path,
    mode: str,
) -> None:
    """Extra issues on one file do not add filesystem lookups."""
    counts = []
    for size in (1, 25):
        names = ("pkg/../source.py",) * size
        with patch("os.path.realpath", wraps=os.path.realpath) as realpath:
            result, _, _ = _run(mode, tree, _report(tree, *names), *names)
        assert_that(result.unverified).is_equal_to(size)
        counts.append(realpath.call_count)
    assert_that(counts[1]).is_equal_to(counts[0])


def test_selection_is_resolved_again_after_check(tree: Path) -> None:
    """Changing a link during the tool call invalidates the original selection."""
    alias = tree / "source.py"
    fix = AIFixSuggestion(
        file=str(tree / "pkg/a.py"),
        selected_file=str(alias),
        tool_name="typos",
        line=3,
    )

    def retarget(files: list[str], options: dict[str, object]) -> ToolResult:
        """Simulate a link that no longer names the file that was fixed."""
        alias.unlink()
        alias.symlink_to("a.py")
        return _report(tree)

    with patch("lintro.tools.tool_manager.get_tool") as get_tool:
        get_tool.return_value.copy_for_execution.return_value.check.side_effect = (
            retarget
        )
        result = validate_applied_fixes([fix], workspace_root=tree)
    if result is None:
        pytest.fail("No recheck")
    assert_that(alias.resolve()).is_equal_to(tree / "a.py")
    assert_that(result.verified).is_zero()


@pytest.mark.parametrize("both", [True, False])
def test_formatter_coverage_across_aliases(tree: Path, mode: str, both: bool) -> None:
    """Each alias needs its own format verdict, independent of lint coverage."""
    target = str(tree / "pkg/a.py")

    def check(files: list[str], options: dict[str, object]) -> ToolResult:
        """Only the formatter, not the linter, inspected the destination."""
        inspected = both or target in files
        return replace(
            _report(tree),
            name="ruff",
            inspected_paths=frozenset(),
            format_inspected_paths=frozenset({target}) if inspected else frozenset(),
        )

    result, _, _ = _run(
        mode,
        tree,
        replace(_report(tree), name="ruff"),
        "pkg/a.py",
        "source.py",
        code="FORMAT",
        check=check,
    )
    assert_that(result.verified).is_equal_to(2 if both else 0)
