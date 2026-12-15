"""The verify fold drops only findings its check re-examined (#3366).

Two false reports ``lintro fmt`` made after folding the verify pass:

* A project-scoped check that ran over part of its project (clippy's ``-p``
  packages, golangci-lint's Go modules) superseded every pre-fix finding, so
  an unfixable finding in an unchanged package was reported as fixed.
* A finding that survived the fix pass kept its parser's ``fixable=True``
  default (dotenv-linter), so it was offered as auto-fixable.

The checks run through the real plugins with the subprocess stubbed, so these
tests exercise what the plugins report, not a hand-built coverage record.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from pathlib import Path
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.enums.capability import Cap
from lintro.formatters.formatter import format_issues_with_sections
from lintro.models.core.tool_outcome import Checked, FixMeasured, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.base_issue import BaseIssue
from lintro.parsers.clippy.clippy_issue import ClippyIssue
from lintro.parsers.dotenv_linter.dotenv_linter_parser import (
    parse_dotenv_linter_output,
)
from lintro.parsers.golangci_lint.golangci_lint_issue import GolangciLintIssue
from lintro.tools.clippy.definition import ClippyPlugin
from lintro.tools.core.verify_pass import (
    VerifyOutcome,
    VerifyScope,
    VerifyStatus,
    fold_verify_results,
)
from lintro.tools.golangci_lint.definition import GolangciLintPlugin

# Real ``dotenv-linter check --plain`` output for ``=1\nfoo=1\n``, before and
# after ``dotenv-linter fix``: the empty key cannot be fixed (#3366).
_DOTENV_BEFORE = (
    "Checking .env\n"
    ".env:1 LeadingCharacter: Invalid leading character detected\n"
    ".env:2 LowercaseKey: The foo key should be in uppercase\n"
)
_DOTENV_AFTER = (
    "Checking .env\n.env:1 LeadingCharacter: Invalid leading character detected\n"
)
_GOLANGCI_CLEAN = '{"Issues":[],"Report":{"Linters":[]}}'


@pytest.fixture
def unversioned() -> Iterator[object]:
    """Bypass tool version probes so plugins run against a stubbed subprocess.

    Yields:
        object: The active patcher.
    """
    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ) as patched:
        yield patched


def _cargo_workspace(root: Path) -> dict[str, Path]:
    """Create a two-member Cargo workspace.

    Args:
        root: Directory to populate.

    Returns:
        Source files keyed ``a/main``, ``a/lib`` and ``b/main``.
    """
    (root / "Cargo.toml").write_text('[workspace]\nmembers = ["a", "b"]\n')
    sources: dict[str, Path] = {}
    for name in ("a", "b"):
        (root / name / "src").mkdir(parents=True)
        (root / name / "Cargo.toml").write_text(f'[package]\nname = "{name}"\n')
        for stem in ("main", "lib"):
            source = root / name / "src" / f"{stem}.rs"
            source.write_text("fn main() {}\n")
            sources[f"{name}/{stem}"] = source
    return sources


def _clippy_issue(file: str) -> ClippyIssue:
    """Build a workspace-relative Clippy finding.

    Args:
        file: Path relative to the workspace root, as Cargo reports it.

    Returns:
        The finding.
    """
    return ClippyIssue(
        file=file,
        line=1,
        column=1,
        message="equal expressions as operands to `==`",
        code="clippy::eq_op",
    )


def _mutation(
    name: str,
    *,
    detected: Sequence[BaseIssue],
    remaining: Sequence[BaseIssue],
    cwd: str | None = None,
) -> ToolResult:
    """Build a measured fix result the way a fix-capable plugin returns it.

    Args:
        name: Tool name.
        detected: Findings of the check before the fix.
        remaining: Findings the fix's own re-check still saw.
        cwd: Directory the tool ran from.

    Returns:
        The fix result.
    """
    return ToolResult.from_outcome(
        ToolOutcome(
            execution=Checked(success=not remaining, inspected_files=True),
            accounting=FixMeasured(
                initial=len(detected),
                fixed=len(detected) - len(remaining),
                remaining=len(remaining),
            ),
            issues_count=len(remaining),
        ),
        name=name,
        issues=remaining,
        initial_issues=detected,
        cwd=cwd,
        capability=Cap.FIX,
    )


def _fold(mutation: ToolResult, verify: ToolResult, *changed: Path) -> ToolResult:
    """Fold one answered verify check into a fix result.

    Args:
        mutation: The fix result.
        verify: The verify pass's check result.
        *changed: Files the fix rewrote, which the verify pass re-checked.

    Returns:
        The folded result.
    """
    results = [mutation]
    fold_verify_results(
        mutation_results=results,
        verify_results=[VerifyOutcome(tool=mutation.name, result=verify)],
        scope=VerifyScope(files=tuple(str(path) for path in changed), narrowed=True),
    )
    return results[0]


def _accounting(result: ToolResult) -> tuple[int | None, int | None, int | None]:
    """Read the initial, fixed and remaining counts of a result.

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


def test_clippy_finding_in_an_unchecked_package_stays_remaining(
    tmp_path: Path,
    unversioned: object,
) -> None:
    """A clean verify of package ``a`` says nothing about package ``b``.

    The fix ran over both members and left ``b``'s ``eq_op`` alone, so only
    ``a/src/main.rs`` changed. The verify check is handed that file and runs
    from package ``a`` alone. Its clean answer supersedes ``a``'s findings,
    including one in ``a/src/lib.rs`` it was not handed, but ``b``'s finding
    stays remaining instead of being counted as fixed.

    Args:
        tmp_path: Workspace directory.
        unversioned: Version-probe bypass.
    """
    del unversioned
    sources = _cargo_workspace(tmp_path)
    survivor = _clippy_issue("b/src/main.rs")
    mutation = _mutation(
        "clippy",
        detected=[
            _clippy_issue("a/src/main.rs"),
            _clippy_issue("a/src/lib.rs"),
            survivor,
        ],
        remaining=[survivor],
        cwd=str(tmp_path),
    )
    plugin = ClippyPlugin()
    with patch.object(plugin, "_run_subprocess", return_value=(True, "")):
        verify = plugin.check([str(sources["a/main"])], {})

    folded = _fold(mutation, verify, sources["a/main"])

    assert_that(_accounting(folded)).is_equal_to((3, 2, 1))
    assert_that(folded.issues).extracting("file").is_equal_to(["b/src/main.rs"])
    assert_that(folded.success).is_false()


def test_clippy_workspace_wide_check_supersedes_every_member(
    tmp_path: Path,
    unversioned: object,
) -> None:
    """A ``--workspace`` check re-examined every member, so nothing is carried.

    Handing clippy the virtual workspace manifest selects ``--workspace``;
    its clean answer covers ``b`` too.

    Args:
        tmp_path: Workspace directory.
        unversioned: Version-probe bypass.
    """
    del unversioned
    sources = _cargo_workspace(tmp_path)
    detected = [_clippy_issue("a/src/main.rs"), _clippy_issue("b/src/main.rs")]
    mutation = _mutation("clippy", detected=detected, remaining=[], cwd=str(tmp_path))
    plugin = ClippyPlugin()
    with patch.object(plugin, "_run_subprocess", return_value=(True, "")):
        verify = plugin.check(
            [str(sources["a/main"]), str(tmp_path / "Cargo.toml")],
            {},
        )

    folded = _fold(mutation, verify, sources["a/main"])

    assert_that(verify.checked_units).is_none()
    assert_that(_accounting(folded)).is_equal_to((2, 2, 0))
    assert_that(folded.success).is_true()


def test_golangci_finding_in_an_unchecked_module_stays_remaining(
    tmp_path: Path,
    unversioned: object,
) -> None:
    """golangci-lint verifies the modules of the files it is handed, not all.

    Args:
        tmp_path: Directory holding two sibling Go modules.
        unversioned: Version-probe bypass.
    """
    del unversioned
    sources: dict[str, Path] = {}
    for name in ("one", "two"):
        module = tmp_path / name
        module.mkdir()
        (module / "go.mod").write_text(f"module example.com/{name}\n\ngo 1.21\n")
        sources[name] = module / "main.go"
        sources[name].write_text("package main\n\nfunc main() {}\n")
    survivor = GolangciLintIssue(
        file=str(sources["two"]),
        line=3,
        column=1,
        message="Error return value of `os.Open` is not checked",
        code="errcheck",
    )
    fixed = GolangciLintIssue(
        file=str(sources["one"]),
        line=3,
        column=1,
        message="ineffectual assignment to x",
        code="ineffassign",
    )
    mutation = _mutation(
        "golangci_lint",
        detected=[fixed, survivor],
        remaining=[survivor],
    )
    plugin = GolangciLintPlugin()
    with patch.object(
        plugin,
        "_run_subprocess",
        return_value=(True, _GOLANGCI_CLEAN),
    ):
        verify = plugin.check([str(sources["one"])], {})

    folded = _fold(mutation, verify, sources["one"])

    assert_that(_accounting(folded)).is_equal_to((2, 1, 1))
    assert_that(folded.issues).extracting("file").is_equal_to([str(sources["two"])])


def test_dotenv_survivor_of_a_fix_is_not_rendered_as_auto_fixable(
    tmp_path: Path,
) -> None:
    """A finding dotenv-linter could not fix is not offered as auto-fixable.

    The verify check re-parses the survivor, and the parser marks every
    dotenv-linter finding fixable. The fold clears that on the survivor and
    leaves the detected list, which the fix pass did resolve, as it was.

    Args:
        tmp_path: Directory holding the ``.env`` file.
    """
    env_file = tmp_path / ".env"
    env_file.write_text("=1\nFOO=1\n")
    detected = parse_dotenv_linter_output(_DOTENV_BEFORE)
    mutation = _mutation(
        "dotenv_linter",
        detected=list(detected),
        remaining=[],
        cwd=str(tmp_path),
    )
    survivors = parse_dotenv_linter_output(_DOTENV_AFTER)
    verify = ToolResult.from_outcome(
        ToolOutcome(execution=Checked(success=False), issues_count=1),
        name="dotenv_linter",
        issues=survivors,
        cwd=str(tmp_path),
    )

    folded = _fold(mutation, verify, env_file)
    rendered = format_issues_with_sections(folded.issues, group_by_fixable=True)

    assert_that(_accounting(folded)).is_equal_to((2, 1, 1))
    assert_that(folded.issues).extracting("fixable").is_equal_to([False])
    assert_that(rendered).contains(
        "Not auto-fixable issues",
        "Invalid leading character detected",
    )
    assert_that(rendered).does_not_contain("Auto-fixable issues")
    assert_that(folded.initial_issues).extracting("fixable").is_equal_to(
        [True, True],
    )
    assert_that(survivors).extracting("fixable").is_equal_to([True])


def test_carried_survivor_of_an_unchanged_file_is_not_auto_fixable(
    tmp_path: Path,
) -> None:
    """A finding the fix left in place outlived the fix just the same.

    Args:
        tmp_path: Directory holding the ``.env`` file.
    """
    detected = parse_dotenv_linter_output(_DOTENV_AFTER)
    mutation = _mutation(
        "dotenv_linter",
        detected=list(detected),
        remaining=list(detected),
        cwd=str(tmp_path),
    )
    results = [mutation]

    fold_verify_results(
        mutation_results=results,
        verify_results=[
            VerifyOutcome(
                tool="dotenv_linter",
                result=None,
                status=VerifyStatus.UNCHANGED,
            ),
        ],
        scope=VerifyScope(files=(), narrowed=True),
    )

    assert_that(_accounting(results[0])).is_equal_to((1, 0, 1))
    assert_that(results[0].issues).extracting("fixable").is_equal_to([False])


def test_an_unmeasured_residual_keeps_the_parser_fixable_flag(
    tmp_path: Path,
) -> None:
    """Without a measured residual the fold reports findings as detected.

    Nothing says a finding outlived a completed fix, so its flag is left as
    the parser set it.

    Args:
        tmp_path: Directory holding the ``.env`` file.
    """
    detected = parse_dotenv_linter_output(_DOTENV_BEFORE)
    mutation = _mutation(
        "dotenv_linter",
        detected=list(detected),
        remaining=[],
        cwd=str(tmp_path),
    )
    results = [mutation]

    fold_verify_results(
        mutation_results=results,
        verify_results=[
            VerifyOutcome(
                tool="dotenv_linter",
                result=None,
                status=VerifyStatus.UNKNOWN,
                unknown_reason="the verify check timed out",
            ),
        ],
        scope=VerifyScope(files=(str(tmp_path / ".env"),), narrowed=True),
    )

    assert_that(results[0].residual_unknown).is_true()
    assert_that(results[0].issues).extracting("fixable").is_equal_to([True, True])


def _fix_tools() -> list[str]:
    """List every registered tool the verify pass folds a fix result for.

    Returns:
        Names of tools declaring both a mutating capability and ``CHECK``.
    """
    from lintro.tools import tool_manager

    names: list[str] = []
    for name in tool_manager.get_fix_tools():
        claims = getattr(tool_manager.get_tool(name).definition, "claims", None)
        capabilities = {cap for claim in claims or () for cap in claim.capabilities}
        if Cap.CHECK in capabilities and any(c.is_mutating for c in claims or ()):
            names.append(name)
    return sorted(names)


@pytest.mark.parametrize("name", _fix_tools())
def test_a_check_naming_no_units_folds_as_before(name: str, tmp_path: Path) -> None:
    """Without ``checked_units`` the fold keeps its rule for every fix tool.

    A clean answered check supersedes an out-of-scope pre-fix finding only
    for a project-scoped tool, and the counts still add up either way.

    Args:
        name: Registered fix-capable tool.
        tmp_path: Directory holding the scope and the untouched file.
    """
    from lintro.tools import tool_manager

    project = tool_manager.get_tool(name).definition.partitionable is False
    outside = BaseIssue(file=str(tmp_path / "untouched"), line=1, message="left")
    inside = BaseIssue(file=str(tmp_path / "changed"), line=1, message="fixed")
    mutation = _mutation(name, detected=[inside, outside], remaining=[])
    verify = ToolResult.from_outcome(
        ToolOutcome(execution=Checked(success=True, inspected_files=True)),
        name=name,
    )

    folded = _fold(mutation, verify, tmp_path / "changed")

    assert_that(_accounting(folded)).is_equal_to(
        (2, 2, 0) if project else (2, 1, 1),
    )
    assert_that(folded.success).is_equal_to(project)


_GOLANGCI_FIXABLE = (
    '{"Issues":[{"FromLinter":"errcheck","Text":"Error return value of '
    '`os.Open` is not checked","Pos":{"Filename":"main.go","Line":3,"Column":1}}],'
    '"Report":{"Linters":[]}}'
)


def _module_diagnostic(text: str) -> str:
    """Build a golangci-lint report holding one position-less finding.

    Args:
        text: The finding's message.

    Returns:
        JSON in golangci-lint's report shape, with an empty ``Pos``.
    """
    return (
        '{"Issues":[{"FromLinter":"typecheck","Text":"'
        + text
        + '","Pos":{}}],"Report":{"Linters":[]}}'
    )


def _nested_go_modules(root: Path) -> tuple[Path, Path]:
    """Create a root Go module with a nested module inside it.

    Args:
        root: Directory of the root module.

    Returns:
        The root module's ``main.go`` and the nested module's directory.
    """
    nested = root / "nested"
    nested.mkdir()
    for module, name in ((root, "root"), (nested, "nested")):
        (module / "go.mod").write_text(f"module example.com/{name}\n\ngo 1.21\n")
        (module / "main.go").write_text("package main\n\nfunc main() {}\n")
    return root / "main.go", nested


@pytest.mark.parametrize(
    ("verify_report", "expected"),
    [
        (_GOLANGCI_CLEAN, (2, 1, 1)),
        (_module_diagnostic("root module cannot be loaded"), (2, 0, 2)),
    ],
    ids=["clean-root", "root-reports-another-module-finding"],
)
def test_golangci_module_finding_keeps_the_module_it_came_from(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    unversioned: object,
    verify_report: str,
    expected: tuple[int, int, int],
) -> None:
    """A position-less finding of an unchecked nested module is not fixed.

    The fix runs over the root module (one fixable finding) and a nested
    module whose ``(module)`` finding persists. Only the root's file changes,
    so the verify check runs in the root module alone, from the process
    directory the run started in. Neither a clean root nor a different
    position-less finding from the root may stand in for the nested one.

    Args:
        tmp_path: Directory of the root Go module.
        monkeypatch: Runs the fold from the root module's directory.
        unversioned: Version-probe bypass.
        verify_report: What the root module's verify check reports.
        expected: Folded ``(initial, fixed, remaining)``.
    """
    del unversioned
    monkeypatch.chdir(tmp_path)
    root_main, nested = _nested_go_modules(tmp_path)
    persistent = _module_diagnostic("nested module cannot be loaded")
    plugin = GolangciLintPlugin()
    with patch.object(
        plugin,
        "_run_subprocess",
        side_effect=[
            (False, _GOLANGCI_FIXABLE),
            (True, _GOLANGCI_CLEAN),
            (True, _GOLANGCI_CLEAN),
            (False, persistent),
            (False, persistent),
            (False, persistent),
        ],
    ):
        mutation = plugin.fix([str(tmp_path)], {})
    with patch.object(
        plugin,
        "_run_subprocess",
        return_value=(verify_report == _GOLANGCI_CLEAN, verify_report),
    ):
        verify = plugin.check([str(root_main)], {})

    folded = _fold(mutation, verify, root_main)

    assert_that(_accounting(mutation)).is_equal_to((2, 1, 1))
    assert_that(_accounting(folded)).is_equal_to(expected)
    assert_that(folded.issues).extracting("file").contains(str(nested / "(module)"))


@pytest.mark.parametrize(
    ("options", "lint_fixable"),
    [({"lint_fix": False}, True), ({}, False)],
    ids=["format-only", "lint-fix-ran"],
)
def test_ruff_lint_finding_keeps_fixable_when_its_fix_stage_was_off(
    tmp_path: Path,
    options: dict[str, object],
    lint_fixable: bool,
) -> None:
    """Only a finding whose fix stage ran is marked not auto-fixable.

    ``lintro fmt --tool-options ruff:lint_fix=False`` formats without running
    Ruff's lint fixes, so an F401 the verify check reports was never
    attempted: a normal ``lintro fmt`` removes it at once. A format finding
    that outlived the format stage is still not auto-fixable.

    Args:
        tmp_path: Directory holding the Python file.
        options: Ruff options for the fix run.
        lint_fixable: Whether the F401 survivor stays marked fixable.
    """
    from lintro.parsers.ruff.ruff_format_issue import RuffFormatIssue
    from lintro.parsers.ruff.ruff_issue import RuffIssue
    from lintro.tools.ruff.definition import RuffPlugin

    target = tmp_path / "example.py"
    target.write_text("import os\n\nx = 1\n")
    unused = RuffIssue(
        file=str(target),
        line=1,
        column=8,
        code="F401",
        message="`os` imported but unused",
        fixable=True,
    )
    unformatted = RuffFormatIssue(file=str(target))
    plugin = RuffPlugin()
    with patch(
        "lintro.tools.ruff.fix.execute_ruff_fix",
        return_value=_mutation(
            "ruff",
            detected=[unused, unformatted],
            remaining=[],
            cwd=str(tmp_path),
        ),
    ):
        mutation = plugin.fix([str(target)], options)
    verify = ToolResult.from_outcome(
        ToolOutcome(execution=Checked(success=False), issues_count=2),
        name="ruff",
        issues=[unused, unformatted],
        cwd=str(tmp_path),
    )

    folded = _fold(mutation, verify, target)

    assert_that(_accounting(folded)).is_equal_to((2, 0, 2))
    assert_that(folded.issues).extracting("fixable").is_equal_to(
        [lint_fixable, False],
    )
