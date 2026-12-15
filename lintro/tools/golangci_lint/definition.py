"""golangci-lint tool definition.

golangci-lint is the de-facto Go meta-linter, running 100+ sub-linters
(errcheck, staticcheck, ineffassign, govet, ...) in parallel with caching.
It runs via ``golangci-lint run`` and requires a Go module context (a
``go.mod`` file). This plugin targets golangci-lint v2, whose CLI replaced the
v1 ``--out-format`` flag with ``--output.<format>.path`` options.
"""

# mypy: ignore-errors
# Note: mypy errors are suppressed because lintro runs mypy from the file's
# directory, breaking package resolution. When run properly (mypy lintro/...),
# this file passes.

from __future__ import annotations

import os
import subprocess  # nosec B404 - used safely with shell disabled
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lintro._tool_versions import get_min_version
from lintro.enums.capability import Cap
from lintro.enums.doc_url_template import DocUrlTemplate
from lintro.enums.tool_name import ToolName
from lintro.enums.tool_type import ToolType
from lintro.models.core.claim import Claim
from lintro.models.core.tool_outcome import (
    Checked,
    FixAccounting,
    FixMeasured,
    FixPartial,
    FixUnmeasured,
    NoFiles,
    TimedOut,
    ToolOutcome,
)
from lintro.models.core.tool_result import ToolResult
from lintro.models.core.unit_coverage import unit_coverage
from lintro.parsers.base_issue import BaseIssue
from lintro.parsers.golangci_lint.golangci_lint_issue import GolangciLintIssue
from lintro.parsers.golangci_lint.golangci_lint_parser import (
    parse_golangci_lint_output_with_stats,
)
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.protocol import RUN, ToolDefinition
from lintro.plugins.registry import register_tool
from lintro.tools.core.batch_runner import batch_fix_timeout_result
from lintro.tools.core.option_validators import (
    filter_none_options,
    validate_positive_int,
)
from lintro.tools.core.timeout_utils import (
    create_timeout_result,
    run_subprocess_with_timeout,
)
from lintro.tools.golangci_lint.report_gap import (
    fix_diagnostic_gap,
    module_reason,
    report_gap,
)

# Constants for golangci-lint configuration
GOLANGCI_LINT_DEFAULT_TIMEOUT: int = 120
GOLANGCI_LINT_FILE_PATTERNS: list[str] = ["*.go", "go.mod"]


def _module_has_go_sources(module_root: Path) -> bool:
    """Check whether a module owns source selected by Go's ``./...`` pattern.

    Dependency-only build locks are not lintable packages. Nested modules,
    vendor, testdata, and hidden directories do not belong to this module's
    recursive package selection.

    Args:
        module_root: Directory containing the module's go.mod.

    Returns:
        Whether this module contains at least one eligible Go source file.
    """

    def fail_discovery(error: OSError) -> None:
        """Propagate unreadable directories instead of reporting no source.

        Args:
            error: Filesystem error raised while discovering packages.

        Raises:
            error: The original filesystem discovery error.
        """
        raise error

    for directory, children, files in os.walk(module_root, onerror=fail_discovery):
        children[:] = [
            name
            for name in children
            if not name.startswith((".", "_"))
            and name not in {"vendor", "testdata"}
            and not (Path(directory) / name / "go.mod").is_file()
        ]
        if any(
            name.endswith(".go") and not name.startswith((".", "_")) for name in files
        ):
            return True
    return False


def _find_go_module_roots(paths: list[str]) -> list[Path]:
    """Return the distinct ``go.mod`` module roots covering the given paths.

    Each path walks up to its nearest enclosing ``go.mod``. A nested module is
    a distinct root and is returned alongside its parent module, so every
    selected module is linted independently.

    Args:
        paths: List of file paths to search from.

    Returns:
        Sorted list of module roots containing Go source (empty when none found).
    """
    roots: list[Path] = []
    for raw_path in paths:
        current = Path(raw_path).resolve()
        if current.is_file():
            current = current.parent
        for candidate in [current] + list(current.parents):
            if (candidate / "go.mod").exists():
                roots.append(candidate)
                break

    if not roots:
        return []

    # Even when a parent module exists, nested modules are distinct
    # go.mod roots and must each be linted independently.
    return sorted(root for root in set(roots) if _module_has_go_sources(root))


def _rebase_issue_paths(
    *,
    issues: list[GolangciLintIssue],
    module_root: Path,
) -> None:
    """Anchor each issue's relative file path to its module root, in place.

    golangci-lint reports ``Pos.Filename`` relative to the module root it ran
    in. When findings from several module roots are merged, identical relative
    names (e.g. ``main.go`` in two sibling modules) become ambiguous, so each
    path is rewritten to an absolute path under its module root. The synthetic
    ``(module)`` placeholder for position-less findings is anchored the same
    way, so it keeps the module it came from: the verify fold matches it and
    checks its coverage by that module, not by the process directory (#3366).
    Paths that are already absolute are left untouched.

    Args:
        issues: Parsed issues to rewrite in place.
        module_root: Directory golangci-lint ran in for these issues.
    """
    for issue in issues:
        file_path = issue.file
        if file_path and not Path(file_path).is_absolute():
            issue.file = str(module_root / file_path)


def _sum_measured_counts(counts: Iterable[int | None]) -> int | None:
    """Sum measured counts, preserving an unknown measurement.

    Args:
        counts: Per-module counts, with None denoting an unmeasured count.

    Returns:
        Total when every module was measured, otherwise None.
    """
    total = 0
    for count in counts:
        if count is None:
            return None
        total += count
    return total


def _merged_accounting(results: list[ToolResult]) -> FixAccounting:
    """Combine per-module fix accounting without losing an unknown residual.

    A module whose residual was never measured keeps the aggregate
    unmeasured, with every module's reason, instead of relying on a later
    caller to rebuild that state from summed parse failures (#3352).

    Args:
        results: One fix ToolResult per Go module root.

    Returns:
        The aggregate fix accounting.
    """
    initial = _sum_measured_counts(r.initial_issues_count for r in results)
    reasons = [r.residual_unknown_reason for r in results if r.residual_unknown]
    if reasons:
        return FixUnmeasured("; ".join(dict.fromkeys(reasons)), initial)
    fixed = _sum_measured_counts(r.fixed_issues_count for r in results)
    remaining = _sum_measured_counts(r.remaining_issues_count for r in results)
    if initial is not None and fixed is not None and remaining is not None:
        return FixMeasured(initial, fixed, remaining)
    return FixPartial(initial, fixed, remaining)


def _merge_fix_results(*, name: str, results: list[ToolResult]) -> ToolResult:
    """Merge per-module fix results into a single aggregate result.

    A module whose check, fix, or re-check invocation exceeded its deadline
    contributes a timed-out stage result. The timeout is an execution failure
    rather than a lint finding, so it is carried onto the aggregate: the merged
    result reports ``timed_out=True`` and can never be a success, even when
    every other module root came back clean (#2386). An unmeasured residual
    and an incomplete module run are carried the same way, from each module's
    own flags, so a direct caller sees them without a verify pass (#3352).

    Args:
        name: Tool name for the aggregate result.
        results: One fix ToolResult per Go module root.

    Returns:
        Aggregate ToolResult (success only when every module succeeded and no
        module timed out).
    """
    issues: list[BaseIssue] = []
    initial_issues: list[BaseIssue] = []
    outputs: list[str] = []
    for result in results:
        issues.extend(result.issues)
        initial_issues.extend(result.initial_issues)
        if result.output:
            outputs.append(result.output)
    any_timed_out = any(r.timed_out for r in results)
    execution_failed = any(r.execution_failed for r in results)
    coverage = [r.inspected_files for r in results]
    output = "\n".join(outputs) if outputs else None
    # One module's affirmative evidence survives an unknown peer, but an
    # incomplete module run leaves the aggregate's coverage unknown.
    inspected: bool | None
    if execution_failed:
        inspected = None
    else:
        inspected = True if True in coverage else None if None in coverage else False
    return ToolResult.from_outcome(
        ToolOutcome(
            execution=(
                TimedOut(output)
                if any_timed_out
                else Checked(
                    success=all(r.success for r in results),
                    inspected_files=inspected,
                )
            ),
            accounting=_merged_accounting(results),
            issues_count=sum(r.issues_count for r in results),
        ),
        name=name,
        output=output,
        issues=issues,
        initial_issues=initial_issues,
        execution_failed=execution_failed,
        parse_failures_count=sum(r.parse_failures_count or 0 for r in results),
    )


def _build_golangci_lint_command(fix: bool = False) -> list[str]:
    """Build the ``golangci-lint run`` command.

    ``--allow-parallel-runners`` is always passed. Without it golangci-lint
    takes an exclusive ``golangci-lint.lock`` file lock in the system temp
    directory on start, and any second instance running at the same time exits
    3 with ``parallel golangci-lint is running`` and an empty ``Issues`` array
    — no findings, no timeout, no diagnostic in the JSON. lintro is routinely
    run concurrently (a parallel test suite, an editor integration, two repos
    at once), and its own per-module loop is sequential, so the lock buys
    nothing and only turns concurrency into silently missing findings (#2391).

    Args:
        fix: Whether to include the ``--fix`` flag.

    Returns:
        List of command arguments.
    """
    cmd = [
        "golangci-lint",
        "run",
        "--output.json.path",
        "stdout",
        "--show-stats=false",
        "--allow-parallel-runners",
    ]
    if fix:
        cmd.append("--fix")
    cmd.append("./...")
    return cmd


@register_tool
@dataclass
class GolangciLintPlugin(BaseToolPlugin):
    """golangci-lint Go meta-linter plugin.

    Integrates golangci-lint with lintro for checking Go code across dozens of
    sub-linters. Requires a Go module (``go.mod``); non-Go projects are skipped
    cleanly.
    """

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition.

        Returns:
            ToolDefinition containing tool metadata.
        """
        return ToolDefinition(
            name="golangci_lint",
            description=(
                "Go meta-linter running 100+ linters (errcheck, staticcheck, "
                "ineffassign, govet, ...) in parallel"
            ),
            can_fix=True,
            tool_type=ToolType.LINTER,
            file_patterns=GOLANGCI_LINT_FILE_PATTERNS,
            claims=[
                Claim(
                    patterns=GOLANGCI_LINT_FILE_PATTERNS,
                    capabilities={Cap.FIX, Cap.CHECK},
                ),
            ],
            reads_tree=True,
            partitionable=False,
            native_configs=[
                ".golangci.yml",
                ".golangci.yaml",
                ".golangci.toml",
                ".golangci.json",
            ],
            version_command=["golangci-lint", "version"],
            min_version=get_min_version(ToolName.GOLANGCI_LINT),
            default_options={
                "timeout": GOLANGCI_LINT_DEFAULT_TIMEOUT,
            },
            default_timeout=GOLANGCI_LINT_DEFAULT_TIMEOUT,
            option_kinds={
                "timeout": RUN,
            },
        )

    def set_options(
        self,
        timeout: int | None = None,
        **kwargs: Any,
    ) -> None:
        """Set golangci-lint-specific options.

        Args:
            timeout: Timeout in seconds (default: 120).
            **kwargs: Additional options.
        """
        validate_positive_int(timeout, "timeout")

        options = filter_none_options(timeout=timeout)
        super().set_options(**options, **kwargs)

    def doc_url(self, code: str) -> str | None:
        """Return the golangci-lint documentation URL for a sub-linter.

        Args:
            code: Sub-linter name (e.g., "errcheck").

        Returns:
            URL to the golangci-lint linter documentation, or None when no
            code is available.
        """
        if code:
            return DocUrlTemplate.GOLANGCI_LINT.format(code=code)
        return None

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Run ``golangci-lint run`` and parse linting issues.

        Args:
            paths: List of file or directory paths to check.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with check results.
        """
        ctx = self.prepare(
            paths,
            options,
            no_files_message="No Go files found to check.",
        )
        if isinstance(ctx, ToolResult):
            return ctx

        module_roots = _find_go_module_roots(ctx.files)
        if not module_roots:
            return ToolResult.from_outcome(
                ToolOutcome(execution=NoFiles()),
                name=self.definition.name,
                output="No go.mod with Go source found; skipping golangci-lint.",
            )

        cmd = _build_golangci_lint_command(fix=False)

        all_issues: list[GolangciLintIssue] = []
        failure_outputs: list[str] = []
        any_timed_out = False
        any_inspected = False
        overall_success = True
        incomplete = False
        printed_report = False
        parse_failures = 0
        for module_root in module_roots:
            try:
                success_cmd, output = run_subprocess_with_timeout(
                    tool=self,
                    cmd=cmd,
                    timeout=ctx.timeout,
                    cwd=str(module_root),
                    tool_name="golangci_lint",
                )
            except subprocess.TimeoutExpired:
                # A single module timing out must not discard findings already
                # collected from earlier roots or skip the remaining roots.
                # Aggregate the timeout as a failure and continue.
                timeout_result = create_timeout_result(
                    tool=self,
                    timeout=ctx.timeout,
                    cmd=cmd,
                    tool_name="golangci_lint",
                )
                overall_success = False
                # A timeout is an execution failure, not a lint finding: it
                # never inflates issues_count. The tool-level ``timed_out``
                # flag (plus success=False) is what surfaces it instead.
                any_timed_out = True
                all_issues.extend(timeout_result.issues)
                if timeout_result.output:
                    failure_outputs.append(timeout_result.output)
                continue

            issues, failures = parse_golangci_lint_output_with_stats(output=output)
            gap = report_gap(
                run_success=bool(success_cmd),
                output=output,
                found_issues=bool(issues),
                parse_failures=failures,
            )
            # No report at all is golangci-lint failing to run, not a parse
            # failure; only a printed report's invalid records count.
            parse_failures += (gap[1] or 0) if gap else failures
            printed_report = printed_report or not gap or gap[1] is not None
            any_inspected = (
                any_inspected
                or success_cmd
                or any(i.file != "(module)" for i in issues)
            )
            _rebase_issue_paths(issues=issues, module_root=module_root)
            all_issues.extend(issues)
            overall_success = overall_success and bool(success_cmd) and failures == 0

            # A module without a complete report names its reason rather than
            # echoing golangci-lint's raw output (#3352).
            if gap:
                incomplete = True
                failure_outputs.append(
                    module_reason(
                        gap[0],
                        module_root=module_root,
                        labelled=len(module_roots) > 1,
                    ),
                )

        output_text = "\n".join(failure_outputs) if failure_outputs else None
        return ToolResult.from_outcome(
            ToolOutcome(
                execution=(
                    TimedOut(output_text)
                    if any_timed_out
                    else Checked(
                        success=overall_success,
                        # An exit code or a malformed report is no proof of
                        # inspection; only a complete report is.
                        inspected_files=(
                            True if any_inspected and not incomplete else None
                        ),
                    )
                ),
                issues_count=len(all_issues),
            ),
            name=self.definition.name,
            output=output_text,
            issues=all_issues,
            execution_failed=incomplete,
            # Only the handed files' modules ran, not every module (#3366).
            checked_units=unit_coverage("go.mod", module_roots),
            # None when no module printed a report: nothing could be parsed.
            parse_failures_count=(
                parse_failures if printed_report or not incomplete else None
            ),
        )

    def fix(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Run ``golangci-lint run --fix`` then re-check for remaining issues.

        Args:
            paths: List of file or directory paths to fix.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with fix results.
        """
        ctx = self.prepare(
            paths,
            options,
            no_files_message="No Go files found to fix.",
        )
        if isinstance(ctx, ToolResult):
            return ctx

        module_roots = _find_go_module_roots(ctx.files)
        if not module_roots:
            return ToolResult.from_outcome(
                ToolOutcome(
                    execution=NoFiles(),
                    accounting=FixMeasured(initial=0, fixed=0, remaining=0),
                ),
                name=self.definition.name,
                output="No go.mod with Go source found; skipping golangci-lint.",
            )

        results = [
            self._fix_module_root(
                module_root=root,
                timeout=ctx.timeout,
                labelled=len(module_roots) > 1,
            )
            for root in module_roots
        ]
        if len(results) == 1:
            return results[0]
        return _merge_fix_results(name=self.definition.name, results=results)

    def _fix_module_root(
        self,
        *,
        module_root: Path,
        timeout: int,
        labelled: bool = False,
    ) -> ToolResult:
        """Run the check/fix/re-check cycle for a single Go module root.

        Args:
            module_root: Directory containing the module's ``go.mod``.
            timeout: Timeout in seconds for each golangci-lint invocation.
            labelled: Whether reasons name the module, because several ran.

        Returns:
            ToolResult for this module root.
        """
        check_cmd = _build_golangci_lint_command(fix=False)

        # Count issues before fixing.
        try:
            success_check, output_check = run_subprocess_with_timeout(
                tool=self,
                cmd=check_cmd,
                timeout=timeout,
                cwd=str(module_root),
                tool_name="golangci_lint",
            )
        except subprocess.TimeoutExpired:
            # The initial check never completed, so no issues were parsed.
            # Report zero remaining issues rather than inventing a phantom
            # finding that would corrupt multi-module fix totals.
            return batch_fix_timeout_result(
                plugin=self,
                timeout=timeout,
                initial_issues=[],
                cmd=check_cmd,
                tool_name="golangci_lint",
            )

        initial_issues, parse_failures = parse_golangci_lint_output_with_stats(
            output=output_check,
        )
        _rebase_issue_paths(issues=initial_issues, module_root=module_root)
        # An initial check without a complete report (golangci-lint could not
        # run, or printed a malformed report) proves no baseline. Abort before
        # the mutating --fix phase and name the reason.
        gap = report_gap(
            run_success=success_check,
            output=output_check,
            found_issues=bool(initial_issues),
            parse_failures=parse_failures,
        )
        if gap:
            return self._incomplete_fix_result(
                reason=module_reason(
                    gap[0],
                    module_root=module_root,
                    labelled=labelled,
                ),
                parse_failures=gap[1],
                issues=initial_issues,
                initial_issues=initial_issues,
                initial_count=None,
            )
        initial_count = len(initial_issues)

        # Run fix.
        fix_cmd = _build_golangci_lint_command(fix=True)
        try:
            success_fix, output_fix = run_subprocess_with_timeout(
                tool=self,
                cmd=fix_cmd,
                timeout=timeout,
                cwd=str(module_root),
                tool_name="golangci_lint",
            )
        except subprocess.TimeoutExpired:
            return batch_fix_timeout_result(
                plugin=self,
                timeout=timeout,
                initial_issues=initial_issues,
                cmd=fix_cmd,
                tool_name="golangci_lint",
            )

        # Re-check after fix to count remaining issues.
        try:
            success_after, output_after = run_subprocess_with_timeout(
                tool=self,
                cmd=check_cmd,
                timeout=timeout,
                cwd=str(module_root),
                tool_name="golangci_lint",
            )
        except subprocess.TimeoutExpired:
            return batch_fix_timeout_result(
                plugin=self,
                timeout=timeout,
                initial_issues=initial_issues,
                cmd=check_cmd,
                tool_name="golangci_lint",
            )

        fix_issues, fix_failures = parse_golangci_lint_output_with_stats(output_fix)
        remaining_issues, final_failures = parse_golangci_lint_output_with_stats(
            output_after,
        )
        _rebase_issue_paths(issues=remaining_issues, module_root=module_root)
        if fix_failures:
            _rebase_issue_paths(issues=fix_issues, module_root=module_root)
            remaining_issues.extend(i for i in fix_issues if i not in remaining_issues)
        remaining_count = len(remaining_issues)
        fixed_count = max(0, initial_count - remaining_count)
        # A module re-check can reveal additional findings after rewrites.
        initial_count = max(initial_count, fixed_count + remaining_count)

        # The --fix run or the re-check could not run, or printed a malformed
        # report, or the fixer logged an error beside a valid report: the
        # residual is unknown and the run is incomplete (#3352).
        fix_gap = report_gap(
            run_success=success_fix,
            output=output_fix,
            found_issues=bool(fix_issues),
            parse_failures=fix_failures,
        )
        gaps = [
            gap
            for gap in (
                fix_gap or fix_diagnostic_gap(output_fix, module_root=module_root),
                report_gap(
                    run_success=success_after,
                    output=output_after,
                    found_issues=bool(remaining_issues),
                    parse_failures=final_failures,
                ),
            )
            if gap
        ]
        if gaps:
            # The initial check was complete, so only these stages count.
            counts = [count for _, count in gaps if count is not None]
            return self._incomplete_fix_result(
                reason="\n".join(
                    module_reason(reason, module_root=module_root, labelled=labelled)
                    for reason, _ in gaps
                ),
                parse_failures=sum(counts) if counts else None,
                issues=remaining_issues,
                initial_issues=initial_issues,
                initial_count=initial_count,
            )

        # golangci-lint exits non-zero both when lint issues remain and when the
        # run itself errors (config/build/fixer failure). Every stage error was
        # turned into an incomplete result above, keeping its diagnostic; here
        # both stages printed complete reports with nothing else to report, so
        # a failed exit only means findings remain, which the re-check lists.
        # Success still requires the fix command itself to succeed.
        success = remaining_count == 0 and success_after and success_fix

        return ToolResult.from_outcome(
            ToolOutcome(
                execution=Checked(
                    success=success,
                    inspected_files=(
                        True
                        if success_check
                        or success_after
                        or any(
                            Path(i.file).name != "(module)"
                            for i in [*initial_issues, *remaining_issues]
                        )
                        else None
                    ),
                ),
                accounting=FixMeasured(
                    initial=initial_count,
                    fixed=fixed_count,
                    remaining=remaining_count,
                ),
                issues_count=remaining_count,
            ),
            name=self.definition.name,
            output=None,
            issues=remaining_issues,
            initial_issues=initial_issues,
            parse_failures_count=0,
        )

    def _incomplete_fix_result(
        self,
        *,
        reason: str,
        parse_failures: int | None,
        issues: list[GolangciLintIssue],
        initial_issues: list[GolangciLintIssue],
        initial_count: int | None,
    ) -> ToolResult:
        """Build the result for a module fix cycle without a complete report.

        Args:
            reason: Why a stage produced no complete report.
            parse_failures: Malformed report containers or records, or None
                when no stage printed a report at all.
            issues: Findings golangci-lint really reported, kept as they are.
            initial_issues: Findings of the initial check.
            initial_count: Measured pre-fix count, or None when the initial
                check itself was incomplete.

        Returns:
            A failed fix result with unknown inspection and an unmeasured
            residual, flagged as an execution failure.
        """
        return ToolResult.from_outcome(
            ToolOutcome(
                execution=Checked(success=False, inspected_files=None),
                accounting=FixUnmeasured(reason, initial_count),
                issues_count=len(issues),
            ),
            name=self.definition.name,
            output=reason,
            issues=issues,
            initial_issues=initial_issues,
            execution_failed=True,
            parse_failures_count=parse_failures,
        )
