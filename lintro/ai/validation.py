"""Fix validation via tool re-run.

After AI fixes are applied, re-runs the relevant linting tools on the
affected files to confirm that the issues were actually resolved.

The unified ``verify_fixes`` function shares the recheck results between
reporting and per-fix verification.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from lintro.ai.paths import resolve_workspace_file
from lintro.ai.rerun import COVERAGE_TOOLS, recheck_paths, run_tool_check
from lintro.models.core.result_completeness import is_incomplete_result
from lintro.utils.check_answered import check_answered
from lintro.utils.issue_paths import (
    file_identity,
    remembering_real_paths,
    selected_path,
    unmeasured_pairs,
)
from lintro.utils.quoting import quote_first_line

if TYPE_CHECKING:
    from lintro.ai.models import AIFixSuggestion
    from lintro.models.core.tool_result import ToolResult
    from lintro.parsers.base_issue import BaseIssue


IssueMatchKey = tuple[str, str, int | None]

#: Longest failure detail quoted beside an unmeasured fix.
_REASON_LIMIT = 160


@dataclass
class ValidationResult:
    """Result of validating applied fixes by re-running tools.

    Attributes:
        verified: Number of fixes whose issues no longer appear.
        unverified: Number of fixes whose issues remain or could not be measured.
        new_issues: Number of remaining issues not matched to any applied fix.
        details: Per-file validation details.
        verified_by_tool: Verified fix counts grouped by tool name.
        unverified_by_tool: Unverified fix counts grouped by tool name.
    """

    verified: int = 0
    unverified: int = 0
    new_issues: int = 0
    details: list[str] = field(default_factory=list)
    verified_by_tool: dict[str, int] = field(default_factory=dict)
    unverified_by_tool: dict[str, int] = field(default_factory=dict)


def verify_fixes(
    *,
    applied_suggestions: Sequence[AIFixSuggestion],
    by_tool: dict[str, tuple[ToolResult, list[BaseIssue]]],
    workspace_root: Path | None = None,
) -> ValidationResult | None:
    """Unified post-fix verification: re-run tools and validate fixes.

    Uses each recheck for two purposes:
    1. Replace entries in ``by_tool`` with fresh remaining-issue counts
       through ``rerun.apply_rerun_results``.
    2. Check each applied suggestion against the fresh results to determine
       whether the fix was verified (what ``validate_applied_fixes`` does).

    This replaces the previous pattern of calling ``rerun_tools`` +
    ``apply_rerun_results`` followed by ``validate_applied_fixes``, which
    caused each tool to be invoked twice.

    Args:
        applied_suggestions: Suggestions that were successfully applied.
        by_tool: Dict mapping tool name to (ToolResult, issues) pairs,
            used for cwd-aware tool re-execution and ToolResult updates.
        workspace_root: Root the fixes were applied under, which a relative
            suggestion file is relative to. The process directory when None.

    Returns:
        ValidationResult summarizing what was verified, or None if
        validation could not run.
    """
    if not applied_suggestions:
        return None

    from lintro.ai.rerun import apply_rerun_results, rerun_tools

    # Step 1: Re-run tools (cwd-aware) to get fresh ToolResults.
    fresh_results = rerun_tools(by_tool, workspace_root=workspace_root)
    if fresh_results is None:
        return None

    apply_rerun_results(
        by_tool=by_tool,
        rerun_results=fresh_results,
        workspace_root=workspace_root,
    )

    return _validate_suggestions(
        applied_suggestions,
        {result.name: result for result in fresh_results},
        workspace_root=workspace_root,
        originals=by_tool,
    )


def validate_applied_fixes(
    applied_suggestions: Sequence[AIFixSuggestion],
    *,
    workspace_root: Path | None = None,
) -> ValidationResult | None:
    """Re-run tools on files modified by AI fixes to verify correctness.

    Groups applied suggestions by tool, runs each tool's check on the
    affected files, and checks whether the originally reported issues
    are still present.

    This standalone version is used when ``by_tool`` context is not
    available (e.g. interactive per-group validation and post-refinement
    re-validation).

    Args:
        applied_suggestions: Suggestions that were successfully applied.
        workspace_root: Root the fixes were applied under, which a relative
            suggestion file is relative to. The process directory when None.

    Returns:
        ValidationResult summarizing what was verified, or None if
        no suggestions identify a tool to check.
    """
    if not applied_suggestions:
        return None

    # Group suggestions by tool_name -> set of files
    by_tool_suggestions: dict[str, list[AIFixSuggestion]] = defaultdict(list)
    for s in applied_suggestions:
        tool = s.tool_name or "unknown"
        by_tool_suggestions[tool].append(s)

    # Run each tool and collect fresh issues
    checks: dict[str, ToolResult | None] = {}
    for tool_name, suggestions in by_tool_suggestions.items():
        if tool_name != "unknown":
            paths = set(_recheck_inputs(suggestions, workspace_root)) - {""}
            checks[tool_name] = (
                run_tool_check(tool_name, sorted(paths)) if paths else None
            )

    if not checks:
        return None

    return _validate_suggestions(
        applied_suggestions,
        checks,
        workspace_root=workspace_root,
    )


def _coverage_gap(
    check: ToolResult,
    path: str,
    code: str,
    requested: Counter[str],
    inspected: set[str] | frozenset[str] | None,
    skipped: set[tuple[str, str]],
) -> str | None:
    """Withhold confirmation unless the answer covers this file and rule."""
    if check.name == "ruff" and code == "FORMAT":
        inspected = check.format_inspected_paths
    # Black records skipped E501 groups separately from formatter coverage.
    supplement = (
        check.name == "black" and code == "E501" and code in check.uninspected_codes
    )
    if (
        not path
        or not requested[path]
        or (requested[path] > 1 and check.name not in COVERAGE_TOOLS)
        or (path, code) in skipped
        or (check.checked_units is not None and not check.checked_units.covers(path))
        or (
            not supplement
            and (
                code in check.uninspected_codes
                or (inspected is None and check.name in COVERAGE_TOOLS)
                or (inspected is not None and path not in inspected)
            )
        )
    ):
        return "the check did not cover this file and rule"
    return None


def _incomplete_reason(result: ToolResult) -> str | None:
    """Name why an incomplete check result cannot measure a fix.

    Args:
        result: A fresh check result that did not answer.

    Returns:
        The first line of the check's own output (a refusal or failure
        names itself there), a timeout note, or None when the result is not
        incomplete but merely unanswered (a skip or an empty scope).
    """
    if not is_incomplete_result(result):
        return None
    if result.timed_out:
        return "the check timed out"
    return (
        quote_first_line(result.output, limit=_REASON_LIMIT)
        or "the check did not complete"
    )


@remembering_real_paths()
def _validate_suggestions(
    applied_suggestions: Sequence[AIFixSuggestion],
    checks: Mapping[str, ToolResult | None],
    *,
    workspace_root: Path | None = None,
    originals: Mapping[str, tuple[ToolResult, list[BaseIssue]]] | None = None,
) -> ValidationResult:
    """Match fixes to findings and coverage from the same check.

    Args:
        applied_suggestions: Suggestions that were applied.
        checks: Fresh result per tool, or None if unavailable.
        workspace_root: Root the fixes were applied under.
        originals: Reports and input issues for a combined rerun.

    Returns:
        ValidationResult with per-fix verification status.
    """
    # Group suggestions by tool
    by_tool_suggestions: dict[str, list[AIFixSuggestion]] = defaultdict(list)
    for s in applied_suggestions:
        tool = s.tool_name or "unknown"
        by_tool_suggestions[tool].append(s)

    result = ValidationResult()

    for tool_name, suggestions in by_tool_suggestions.items():
        if tool_name == "unknown":
            continue

        check = checks.get(tool_name)
        if check is None or not check_answered(check):
            reason = _incomplete_reason(check) if check is not None else None
            result.unverified += len(suggestions)
            result.unverified_by_tool[tool_name] = len(suggestions)
            status = (
                f"tool check unmeasured ({reason})"
                if reason
                else "tool check unmeasured"
            )
            result.details.extend(
                f"[{s.code}] {Path(s.input_file).name}:{s.line} — {status}"
                for s in suggestions
            )
            continue

        # Build a multiset for accurate one-to-one matching.
        remaining_counts: Counter[IssueMatchKey] = Counter()
        original = originals.get(tool_name) if originals else None
        cwd = check.cwd or (original[0].cwd if original else None) or workspace_root
        selections = _recheck_inputs(suggestions, workspace_root)
        inputs = (
            recheck_paths(*original, workspace_root) if original else set(selections)
        )
        requested = Counter(file_identity(name) for name in inputs)
        inspected = (
            {file_identity(name, cwd) for name in check.inspected_paths}
            if check.inspected_paths is not None
            else None
        )
        skipped = unmeasured_pairs(check.unmeasured_findings, cwd)
        for issue in check.issues:
            code = getattr(issue, "code", "") or ""
            remaining_path = file_identity(issue.file, cwd)
            # Consuming one survivor must not certify a second name for it.
            if requested[remaining_path] > 1:
                skipped.add((remaining_path, code))
            line = _normalize_line(getattr(issue, "line", None))
            remaining_counts[(remaining_path, code, line)] += 1

        # Check each applied suggestion against remaining issues
        for s, selection in zip(suggestions, selections, strict=True):
            selected = file_identity(selection)
            suggestion_line = _normalize_line(s.line)
            if selected and _consume_matching_remaining_issue(
                remaining_counts=remaining_counts,
                file_path=selected,
                code=s.code,
                line=suggestion_line,
            ):
                status = "issue still present"
            elif reason := _coverage_gap(
                check,
                selected,
                s.code,
                requested,
                inspected,
                skipped,
            ):
                status = f"tool check unmeasured ({reason})"
            else:
                result.verified += 1
                result.verified_by_tool[tool_name] = (
                    result.verified_by_tool.get(tool_name, 0) + 1
                )
                continue
            result.unverified += 1
            result.unverified_by_tool[tool_name] = (
                result.unverified_by_tool.get(tool_name, 0) + 1
            )
            name = Path(s.input_file).name
            result.details.append(f"[{s.code}] {name}:{s.line} — {status}")

        # Count new issues: remaining issues not consumed by any suggestion
        new_count = sum(v for v in remaining_counts.values() if v > 0)
        result.new_issues += new_count

    return result


def _normalize_line(line: object) -> int | None:
    """Normalize line values for reliable issue matching.

    ``BaseIssue.line`` is typed as ``int`` (default 0), so the ``str``
    branch is unnecessary.  The ``bool`` guard remains because ``bool``
    is a subclass of ``int`` in Python.
    """
    if isinstance(line, bool):
        return None
    if isinstance(line, int):
        return line if line > 0 else None
    return None


def _consume_matching_remaining_issue(
    *,
    remaining_counts: Counter[IssueMatchKey],
    file_path: str,
    code: str,
    line: int | None,
) -> bool:
    """Consume a matching remaining issue if present.

    Matching order:
    1. Exact file/code/line.
    2. File/code where the remaining issue has no line number.
    3. For line-less suggestions, file/code with any line.
    """
    if line is not None:
        exact_key = (file_path, code, line)
        if remaining_counts.get(exact_key, 0) > 0:
            remaining_counts[exact_key] -= 1
            return True

    unknown_line_key = (file_path, code, None)
    if remaining_counts.get(unknown_line_key, 0) > 0:
        remaining_counts[unknown_line_key] -= 1
        return True

    if line is None:
        match_key = next(
            (
                k
                for k, v in remaining_counts.items()
                if v > 0 and k[0] == file_path and k[1] == code
            ),
            None,
        )
        if match_key is not None:
            remaining_counts[match_key] -= 1
            return True

    return False


def _recheck_inputs(
    suggestions: Sequence[AIFixSuggestion],
    root: Path | None,
) -> list[str]:
    """Resolve each distinct input once, never reusing answers across a tool call."""
    resolve = cache(resolve_workspace_file)

    @cache
    def select(input_file: str, file: str) -> str:
        """Reject unsafe or stale links that no longer name the fixed file."""
        selected = selected_path(input_file, root)
        if root is not None:
            destination = resolve(file, root)
            if destination is None or resolve(selected, root) != destination:
                return ""
        return selected

    return [select(s.input_file, s.file) for s in suggestions]
