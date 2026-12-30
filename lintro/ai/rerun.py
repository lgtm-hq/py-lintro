"""Tool re-execution service for post-fix verification.

Re-runs tools on files modified by AI fixes to get fresh remaining
issue counts. Files are passed as absolute paths so each tool resolves
its working directory from the target files. A narrower check can pick a
different project root even though the process directory has not changed.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from lintro.ai.paths import resolve_workspace_file
from lintro.models.core.tool_outcome import FixMeasured, FixPartial, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.black.black_parser import black_verdict_output
from lintro.utils.check_answered import check_answered
from lintro.utils.issue_paths import (
    file_identity,
    remembering_real_paths,
    respell_findings,
    selected_path,
    unmeasured_pairs,
)
from lintro.utils.refused_command import mark_refused_command

if TYPE_CHECKING:
    from lintro.parsers.base_issue import BaseIssue


# These checks request native per-file evidence and must separate aliases.
COVERAGE_TOOLS = frozenset({"ruff", "black"})


def absolute_paths_for_context(
    *,
    file_paths: list[str],
    cwd: str | None = None,
) -> list[str]:
    """Resolve file paths to absolute form for cwd-explicit rerun.

    Keep symlink names because tools apply exclusions to the selected path.
    Passing absolute paths lets each tool derive its subprocess working
    directory from the target files without relying on ``os.chdir``.

    Args:
        file_paths: File paths to resolve. May be absolute or relative.
        cwd: Directory the relative paths are relative to: the one their
            result ran in. The process directory when None.

    Returns:
        List of absolute selection names.
    """
    return [selected_path(file, cwd) for file in file_paths]


def run_tool_check(tool_name: str, file_paths: list[str]) -> ToolResult | None:
    """Keep each native coverage report unambiguous.

    Each destination's nth name goes into call n. This takes exactly as
    many calls as the most frequently selected destination has names.
    Other tools do not request these native coverage reports.
    """
    if tool_name not in COVERAGE_TOOLS:
        return _run_batch(tool_name, file_paths)

    counts: Counter[str] = Counter()
    batches: list[dict[str, str]] = []
    for path in file_paths:
        key = file_identity(path)
        index = counts[key]
        if index == len(batches):
            batches.append({})
        batches[index][key] = path
        counts[key] += 1
    if len(batches) <= 1:
        return _run_batch(tool_name, file_paths)

    answers = []
    for batch in batches:
        result = _run_batch(tool_name, list(batch.values()))
        if result is None or not check_answered(result):
            return result
        answers.append((batch, result))
    return _combine_checks(answers)


@remembering_real_paths()
def _combine_checks(answers: list[tuple[dict[str, str], ToolResult]]) -> ToolResult:
    """Restore invocation names and require inspection under every alias."""
    # The first batch contains every destination. A later omission revokes
    # only that destination, never an unrelated file.
    covered = set(answers[0][0])
    formatted = covered.copy()
    common = frozenset.intersection(*(r.uninspected_codes for _, r in answers))
    skipped: set[tuple[str, str]] = set()
    issues = []
    for batch, result in answers:
        measured = {file_identity(p, result.cwd) for p in result.inspected_paths or ()}
        covered.difference_update(batch.keys() - measured)
        formatted.difference_update(
            batch.keys() - (result.format_inspected_paths or ()),
        )
        skipped.update(unmeasured_pairs(result.unmeasured_findings, result.cwd))
        for code in result.uninspected_codes - common:
            skipped.update((path, code) for path in batch)
        for issue in result.issues:
            key = file_identity(issue.file, result.cwd)
            issues.append(replace(issue, file=batch.get(key, key)))

    return ToolResult(
        name=answers[0][1].name,
        success=all(r.success for _, r in answers),
        issues=issues,
        issues_count=len(issues),
        output="\n".join(r.output for _, r in answers if r.output),
        inspected_files=True if covered else None,
        findings_complete=all(r.findings_complete for _, r in answers),
        inspected_paths=frozenset(covered),
        format_inspected_paths=frozenset(formatted),
        uninspected_codes=common,
        unmeasured_findings=frozenset(skipped),
    )


def _run_batch(tool_name: str, file_paths: list[str]) -> ToolResult | None:
    """Run one isolated check for either form of AI validation.

    Args:
        tool_name: Registered tool.
        file_paths: Absolute selections to recheck.

    Returns:
        The complete response with its own cwd and coverage, or None on failure.
    """
    try:
        from lintro.tools import tool_manager

        tool = tool_manager.get_tool(tool_name).copy_for_execution()
        # Ruff's formatter can have different exclusions from its linter.
        options: dict[str, object] = {}
        if tool_name == "ruff":
            options["_baseline_coverage"] = True
            options["_ai_coverage"] = True
        if tool_name == "black":
            tool.set_options(_baseline_coverage=True, _ai_coverage=True)
        result = mark_refused_command(tool, tool.check(file_paths, options), fix=False)
        if tool_name == "black" and result.output:
            result = replace(result, output=black_verdict_output(result.output))
        return result
    except (KeyError, ImportError):
        logger.debug(f"AI post-fix rerun skipped for {tool_name}: tool not available")
    except Exception:
        logger.warning(f"AI post-fix rerun failed for {tool_name}", exc_info=True)
    return None


def recheck_paths(
    original: ToolResult,
    issues: list[BaseIssue],
    workspace_root: Path | None,
) -> set[str]:
    """Collect the distinct workspace inputs from an original report.

    Args:
        original: Original tool result.
        issues: Selected issues from this report.
        workspace_root: Workspace boundary and fallback directory.

    Returns:
        Absolute file names safe to check.
    """
    paths = absolute_paths_for_context(
        file_paths=list({issue.file for issue in issues if issue.file}),
        cwd=original.cwd or (str(workspace_root) if workspace_root else None),
    )
    return {
        path
        for path in set(paths)
        if workspace_root is None or resolve_workspace_file(path, workspace_root)
    }


def rerun_tools(
    by_tool: dict[str, tuple[ToolResult, list[BaseIssue]]],
    *,
    workspace_root: Path | None = None,
) -> list[ToolResult] | None:
    """Re-run tools on analyzed files to get fresh remaining issue counts.

    Resolve each relative input against the original tool directory. The
    recheck may pick a different project root for this subset of files.

    Each check runs on a per-run copy of the registry tool, so a refused
    command recorded during the re-run never sticks on the shared singleton
    (#3498), and a refusal the plugin swallowed is marked as an incomplete
    result that cannot confirm or reject a fix.

    Args:
        by_tool: Dict mapping tool name to (result, issues) pairs.
        workspace_root: Fallback for tools without a recorded directory.

    Returns:
        List of fresh tool results from re-running checks.
    """
    rerun_results: list[ToolResult] = []
    for tool_name, (original, issues) in by_tool.items():
        paths = recheck_paths(original, issues, workspace_root)
        if paths and (result := run_tool_check(tool_name, sorted(paths))) is not None:
            rerun_results.append(result)
    return rerun_results


@remembering_real_paths()
def apply_rerun_results(
    *,
    by_tool: dict[str, tuple[ToolResult, list[BaseIssue]]],
    rerun_results: list[ToolResult],
    workspace_root: Path | None = None,
) -> None:
    """Replace per-tool entries with validated measured rerun results.

    An unanswered check leaves the original counts and failure flags intact.
    Answered checks replace execution state (including a prior timeout) and the
    residual, preserving the native fixed count. AI fixes are reported separately
    through verification metadata. If the counters no longer balance, omit the
    initial count and retain the native/residual measurements as partial accounting.
    Incomplete reports cannot gain complete accounting.

    The refreshed findings keep naming the files the rerun meant. The entry
    keeps its own directory, and the rerun may have run in another one, so a
    file is spelled as the entry already spells it, or absolutely when it is
    new and would otherwise read as another file.

    Args:
        by_tool: Dict mapping tool name to (result, issues) pairs; entries are
            replaced while existing results and grouped issues are preserved.
        rerun_results: Fresh results from re-running tools.
        workspace_root: Fallback for tools without a recorded directory.
    """
    rerun_by_name = {result.name: result for result in rerun_results}

    for tool_name, (result, _issues) in by_tool.items():
        rerun = rerun_by_name.get(tool_name)
        if rerun is None or not check_answered(rerun) or result.parse_failures_count:
            continue

        try:
            previous = result.outcome.accounting
        except ValueError:
            # An untyped legacy plugin can supply invalid original state.
            # It supplies no trustworthy accounting to refresh.
            logger.warning(
                f"AI post-fix rerun skipped for {tool_name}: invalid original",
            )
            continue

        directory = result.cwd or (str(workspace_root) if workspace_root else None)
        refreshed_issues = respell_findings(
            rerun.issues,
            cwd=rerun.cwd,
            known=(*(result.issues or ()), *(result.initial_issues or ())),
            known_cwd=directory,
        )
        remaining = len(refreshed_issues)
        accounting: FixMeasured | FixPartial
        if (
            previous.initial is not None
            and previous.fixed is not None
            and previous.initial == previous.fixed + remaining
        ):
            accounting = FixMeasured(
                initial=previous.initial,
                fixed=previous.fixed,
                remaining=remaining,
            )
        else:
            # Native fixes and a post-AI residual span different phases. Keep
            # both measurements without claiming a complete before/after set
            # or counting AI fixes again as native. A missing native count
            # cannot be reconstructed from the post-AI residual either.
            accounting = FixPartial(
                initial=previous.initial if previous.fixed is None else None,
                fixed=previous.fixed,
                remaining=remaining,
            )
        outcome = ToolOutcome(
            execution=rerun.outcome.execution,
            accounting=accounting,
            issues_count=remaining,
        )
        by_tool[tool_name] = (
            replace(
                result,
                **outcome.to_legacy_fields(),
                issues=refreshed_issues,
                cwd=directory,
                output=rerun.output if rerun.output is not None else result.output,
            ),
            _issues,
        )
