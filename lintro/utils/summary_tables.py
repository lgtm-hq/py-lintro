"""Summary table generation for Lintro tool output.

Handles formatting and display of execution summary tables with tabulate.
"""

import contextlib
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from lintro.enums.action import Action
from lintro.enums.tool_name import ToolName, normalize_tool_name
from lintro.models.core.tool_outcome import (
    FixUnmeasured,
    Skipped,
    Unavailable,
    matched_no_files,
)
from lintro.models.core.tool_result import ToolResult
from lintro.utils.console import (
    get_summary_value,
    get_tool_emoji,
)
from lintro.utils.result_reason import (
    NO_FILES_REASON,
    incomplete_note,
    incomplete_reason,
    is_partial,
    not_run_reason,
    partial_note,
    residual_unknown_detail,
)
from lintro.utils.tool_metadata import get_ai_count, tool_notes

# Constants
DEFAULT_REMAINING_COUNT: str = "?"

# Shown in the count columns when the run-level verify pass could not measure
# a tool's residual (#1743). The check crashed, timed out or was skipped, so
# there is no after-count: printing a number here — the pre-fix one, or a zero
# — would report a measurement the run never made.
UNKNOWN_RESIDUAL_DISPLAY: str = "unknown"

# Note shown beside an unknown residual, so the reason is not buried in the
# tool's own output block.
UNKNOWN_RESIDUAL_NOTE: str = "residual unknown"

# TOTALS row counting the tools the derived totals had to leave out.
UNKNOWN_RESIDUAL_ROW: str = "Residual Unknown (tools)"

# Note beside a NOT RUN row: the tool's file discovery matched nothing, so it
# inspected no file. Such a row used to read ``PASS 0`` with this note, which
# is how a fully excluded scan read as green (#1678, #3579).
NO_FILES_NOTE: str = NO_FILES_REASON

# TOTALS rows counting tools by status (#3579). A tool that checked no file
# (its discovery matched nothing, or it declined) is NOT RUN, so "Tools
# Passed" counts only tools that checked something and gave a full verdict.
TOOLS_PASSED_ROW: str = "Tools Passed"
TOOLS_NOT_RUN_ROW: str = "Tools Not Run"
#: Tools that passed, but said themselves that they left something out (#3989).
TOOLS_PARTIAL_ROW: str = "Tools Partly Checked"

#: Columns with test counts and where a result's test summary holds each.
_TEST_COUNTS: dict[str, str] = {
    "Passed": "passed",
    "Failed": "failed",
    "Error": "error",
    "Skipped": "skipped",
    "XFailed": "xfailed",
    "XPassed": "xpassed",
    "Total": "total",
}

# ANSI color codes — only emit when stdout is a terminal
_USE_COLOR = sys.stdout.isatty()
_GREEN = "\033[92m" if _USE_COLOR else ""
_RED = "\033[91m" if _USE_COLOR else ""
_YELLOW = "\033[93m" if _USE_COLOR else ""
_RESET = "\033[0m" if _USE_COLOR else ""

_PASS_LABEL: str = f"{_GREEN}✅ PASS{_RESET}"
_FAIL_LABEL: str = f"{_RED}❌ FAIL{_RESET}"
_PARTIAL_LABEL: str = f"{_YELLOW}⚠️  PARTIAL{_RESET}"
_NOT_RUN_LABEL: str = f"{_YELLOW}⏸️  NOT RUN{_RESET}"


def _safe_cast(
    summary: dict[str, Any],
    key: str,
    default: int | float,
    converter: Callable[[Any], int | float],
) -> int | float:
    """Safely extract and cast a value from a summary dictionary.

    Args:
        summary: Dictionary containing summary data.
        key: Key to extract from summary.
        default: Default value if extraction/conversion fails.
        converter: Function to convert the extracted value (e.g., int, float).

    Returns:
        Converted value or default if extraction/conversion fails.
    """
    try:
        return converter(get_summary_value(summary, key, default))
    except (ValueError, TypeError):
        return default


def _format_tool_display_name(tool_name: str) -> str:
    """Format tool name for display (convert underscores to hyphens).

    Args:
        tool_name: Raw tool name (may contain underscores).

    Returns:
        Display name with hyphens instead of underscores.
    """
    return tool_name.replace("_", "-")


def _get_ai_applied_count(result: ToolResult) -> int:
    """Get AI-applied fix count from tool result metadata."""
    return get_ai_count(result, "applied_count")


def _get_ai_verified_count(result: ToolResult) -> int:
    """Get count of AI-applied fixes verified as resolved."""
    return get_ai_count(result, "verified_count")


def _get_ai_unverified_count(result: ToolResult) -> int:
    """Get count of AI-applied fixes that remain unresolved."""
    return get_ai_count(result, "unverified_count")


def _is_result_skipped(result: ToolResult) -> tuple[bool, str]:
    """Read structured skip tracking without interpreting output text.

    Args:
        result: Tool result object.

    Returns:
        Tuple of (is_skipped, skip_reason).
    """
    match result.outcome.execution:
        case Skipped(reason=reason) | Unavailable(reason=reason):
            return True, reason
        case _:
            return False, ""


def _non_run_status_label(result: ToolResult) -> str:
    """Render probe failures distinctly from deliberate skips.

    Args:
        result: Frozen non-run result.

    Returns:
        Human-readable summary status.
    """
    if isinstance(result.outcome.execution, Unavailable):
        return f"{_YELLOW}⚠️  UNAVAIL{_RESET}"
    return f"{_YELLOW}⏭️  SKIP{_RESET}"


def _is_pytest(tool_name: str) -> bool:
    """Whether *tool_name* names pytest.

    Args:
        tool_name: Raw tool name.

    Returns:
        True for pytest; False for any other or unknown name.
    """
    with contextlib.suppress(ValueError):
        return normalize_tool_name(tool_name) == ToolName.PYTEST
    return False


def _ran_status_label(result: ToolResult, action: Action) -> str:
    """Return the PASS, PARTIAL or FAIL label for a tool that ran.

    The one place the summary table decides PASS, so the TOTALS count of
    passed tools cannot disagree with the rows.

    Args:
        result: A result that was not skipped, unavailable or file-less.
        action: The action being performed.

    Returns:
        The coloured label.
    """
    outcome = result.outcome
    # A format run passes when it ran, whatever it fixed.
    clean = outcome.success and (action == Action.FIX or outcome.issues_count == 0)
    if not clean:
        return _FAIL_LABEL
    # What a format run left over is a finding, which PARTIAL never hides.
    is_gap = is_partial(result) and outcome.issues_count == 0
    return _PARTIAL_LABEL if is_gap else _PASS_LABEL


@dataclass(frozen=True)
class ToolStatusCounts:
    """How many tools the summary table shows with each of these labels.

    Attributes:
        passed: Tools shown as PASS that gave a complete verdict. A NOT RUN
            tool is never one of them, and neither is a PASS row whose
            Notes say the result is incomplete (#3579).
        not_run: Tools shown as NOT RUN: file discovery matched nothing, or
            the tool declined to check anything.
        partial: Tools shown as PARTIAL: no findings, but the tool said that it
            could not check everything.
    """

    passed: int
    not_run: int
    partial: int = 0


def count_tool_statuses(
    tool_results: Sequence[ToolResult],
    action: Action,
) -> ToolStatusCounts:
    """Count the tools the summary table shows as PASS, NOT RUN and PARTIAL.

    Args:
        tool_results: The run's tool results.
        action: The action being performed.

    Returns:
        The counts, decided by the same rules as the table's rows.
    """
    not_run = 0
    labels: list[str] = []
    for result in tool_results:
        if not_run_reason(result) is not None:
            not_run += 1
        elif not _is_result_skipped(result)[0] and incomplete_reason(result) is None:
            labels.append(_ran_status_label(result, action))
    return ToolStatusCounts(
        passed=labels.count(_PASS_LABEL),
        not_run=not_run,
        partial=labels.count(_PARTIAL_LABEL),
    )


def _not_run_row(
    tool_display: str,
    reason: str,
    result: ToolResult,
    action: Action,
) -> list[str]:
    """Build the summary row of a tool that checked no file.

    Args:
        tool_display: The tool's display cell.
        reason: Why it is NOT RUN (:func:`not_run_reason`).
        result: The NOT RUN result.
        action: The action being performed, which sets the column count.

    Returns:
        ``NOT RUN``, a dash in every count column and the notes.
    """
    test_columns = len(_TEST_COUNTS) + 1  # The last one is the duration.
    count_columns = {Action.TEST: test_columns, Action.FIX: 4}.get(action, 1)
    notes = _notes_cell([reason, *_annotation_notes(result)])
    return [tool_display, _NOT_RUN_LABEL, *(["-"] * count_columns), notes]


def _notes_cell(parts: Sequence[str]) -> str:
    """Join Notes column parts, each highlighted, in order.

    Args:
        parts: Plain-text notes; empty ones are left out.

    Returns:
        The parts joined by ``"; "``, or an empty string.
    """
    return "; ".join(f"{_YELLOW}{part}{_RESET}" for part in parts if part)


def _annotation_notes(result: ToolResult) -> list[str]:
    """List the notes a result carries beside its verdict.

    Args:
        result: One tool's result.

    Returns:
        What was not fully checked, the suppression count note and the tool's
        own notes, without repeats; empty entries are left for
        :func:`_notes_cell` to drop.
    """
    metadata = result.metadata
    return [
        partial_note(result) or "",
        _suppression_note(metadata),
        *dict.fromkeys(note["summary"] for note in tool_notes(metadata)),
    ]


def _suppression_note(metadata: dict[str, Any]) -> str:
    """Count a security tool's expired and stale suppressions.

    Args:
        metadata: The result's metadata.

    Returns:
        ``"<n> expired, <n> stale suppression(s)"`` naming the non-zero
        counts, or an empty string.
    """
    suppressions = metadata.get("suppressions", [])
    if not isinstance(suppressions, list):
        return ""
    statuses = [s.get("status") for s in suppressions if isinstance(s, dict)]
    parts: list[str] = []
    if expired := statuses.count("expired"):
        parts.append(f"{expired} expired")
    if stale := statuses.count("stale"):
        parts.append(f"{stale} stale")
    return f"{', '.join(parts)} suppression(s)" if parts else ""


def count_affected_files(tool_results: Sequence[ToolResult]) -> int:
    """Count unique file paths affected across all tool results.

    A file is "affected" when it had at least one issue that was either
    fixed or still remains. In fix mode this unions the pre-fix
    ``initial_issues`` with the post-fix ``issues`` so files that were fully
    reformatted (and therefore have no remaining issues) are still counted;
    previously only ``issues`` was consulted, so a file fixed clean reported
    ``Affected Files 0``. In check mode ``initial_issues`` is empty and the
    count falls back to ``issues``.

    Args:
        tool_results: Sequence of tool results to inspect.

    Returns:
        Number of unique files affected (fixed or remaining).
    """
    files: set[str] = set()
    for result in tool_results:
        for issues in (result.initial_issues, result.issues):
            for issue in issues:
                if issue.file:
                    files.add(str(issue.file))
    return len(files)


def count_fixable_issues(tool_results: Sequence[ToolResult]) -> int:
    """Count issues that the reporting tool marks as auto-fixable.

    Only issues whose ``fixable`` attribute is truthy are counted. Tools
    that do not report fixability leave the attribute falsy, so they never
    inflate the count (no fixability is fabricated).

    Args:
        tool_results: Sequence of tool results to inspect.

    Returns:
        Number of issues flagged as auto-fixable across all results.
    """
    return sum(issue.fixable for result in tool_results for issue in result.issues)


def print_summary_table(
    console_output_func: Callable[..., None],
    action: Action,
    tool_results: Sequence[ToolResult],
) -> None:
    """Print the summary table for the run.

    Args:
        console_output_func: Function to output text to console
        action: The action being performed.
        tool_results: Sequence of tool results.
    """
    try:
        from tabulate import tabulate

        # Sort results alphabetically by tool name for consistent output
        sorted_results = sorted(
            tool_results,
            key=lambda r: r.name.lower(),
        )

        summary_data: list[list[str]] = []
        for result in sorted_results:
            outcome = result.outcome
            tool_name: str = result.name
            issues_count: int = outcome.issues_count
            success: bool = outcome.success

            emoji: str = get_tool_emoji(tool_name)
            display_name: str = _format_tool_display_name(tool_name)
            tool_display: str = f"{emoji} {display_name}"

            # Read the producer's structured skip status
            is_skipped, skip_reason = _is_result_skipped(result)

            # A tool that checked no file (empty discovery, or a decline) is
            # NOT RUN in every mode, never PASS (#3579). Incomplete evidence
            # wins: such a result is not NOT RUN and keeps its own row.
            why_not_run = not_run_reason(result)
            if why_not_run is not None:
                summary_data.append(
                    _not_run_row(tool_display, why_not_run, result, action),
                )
                continue

            # Special handling for pytest/test action
            is_pytest = _is_pytest(tool_name)

            if action == Action.TEST and is_pytest:
                if is_skipped:
                    summary_data.append(
                        [
                            tool_display,
                            _non_run_status_label(result),
                            *["-"] * (len(_TEST_COUNTS) + 1),
                            f"{_YELLOW}{skip_reason}{_RESET}" if skip_reason else "",
                        ],
                    )
                    continue

                pytest_summary = result.pytest_summary
                if pytest_summary:
                    # Use pytest summary data for more detailed display
                    counts = [
                        str(_safe_cast(pytest_summary, key, 0, int))
                        for key in _TEST_COUNTS.values()
                    ]
                    duration = _safe_cast(pytest_summary, "duration", 0.0, float)

                    status_display = _ran_status_label(result, action)

                    # Format duration with proper units
                    duration_str = f"{duration:.2f}s"

                    # Create row with separate columns for each metric
                    summary_data.append(
                        [
                            tool_display,
                            status_display,
                            *counts,
                            duration_str,
                            _notes_cell(_annotation_notes(result)),
                        ],
                    )
                    continue

            # Handle TEST action for non-pytest tools
            if action == Action.TEST:
                if is_skipped:
                    summary_data.append(
                        [
                            tool_display,
                            _non_run_status_label(result),
                            *["-"] * (len(_TEST_COUNTS) + 1),
                            f"{_YELLOW}{skip_reason}{_RESET}" if skip_reason else "",
                        ],
                    )
                    continue

                # No test counts to show - basic pass/fail, and why it is
                # incomplete (a pytest run that timed out, for example)
                status_display = _ran_status_label(result, action)
                summary_data.append(
                    [
                        tool_display,
                        status_display,
                        *["-"] * (len(_TEST_COUNTS) + 1),
                        _notes_cell([incomplete_note(result) or ""]),
                    ],
                )
                continue

            # For format operations, success means tool ran
            # (regardless of fixes made)
            # For check operations, success means no issues found
            if action == Action.FIX:
                if is_skipped:
                    summary_data.append(
                        [
                            tool_display,
                            _non_run_status_label(result),
                            "-",  # Fixed
                            "-",  # AI-Applied
                            "-",  # AI-Resolved
                            "-",  # Remaining
                            f"{_YELLOW}{skip_reason}{_RESET}" if skip_reason else "",
                        ],
                    )
                    continue

                # Format operations: show fixed count and remaining status
                status_display = _ran_status_label(result, action)

                # Get result output for parsing
                result_output = result.output

                # Prefer standardized counts from ToolResult
                accounting = outcome.accounting
                remaining_std = accounting.remaining
                fixed_std = accounting.fixed
                residual_unknown = isinstance(accounting, FixUnmeasured)

                if residual_unknown:
                    # No after-count was taken. Say so rather than falling
                    # through to the output parser, which would read the
                    # pre-fix number off the tool's own text.
                    remaining_count: int | str = UNKNOWN_RESIDUAL_DISPLAY
                elif remaining_std is not None:
                    try:
                        remaining_count = int(remaining_std)
                    except (ValueError, TypeError):
                        remaining_count = DEFAULT_REMAINING_COUNT
                else:
                    # No structured residual. The prose fallback that used to
                    # read a number off the tool's own text is retired: every
                    # mutator declares CHECK, so the verify pass is the only
                    # source of residuals (#2607). A legacy result shape with
                    # no count shows "?" rather than a guess.
                    remaining_count = 0 if success else DEFAULT_REMAINING_COUNT

                fixed_display_value: int | str
                if residual_unknown:
                    # The before-minus-after figure needs an after.
                    fixed_display_value = UNKNOWN_RESIDUAL_DISPLAY
                elif fixed_std is not None:
                    try:
                        fixed_display_value = int(fixed_std)
                    except (ValueError, TypeError):
                        fixed_display_value = 0
                else:
                    try:
                        fixed_display_value = int(issues_count)
                    except (ValueError, TypeError):
                        fixed_display_value = 0

                # Net resolved display
                fixed_display: str = (
                    f"{_YELLOW}{fixed_display_value}{_RESET}"
                    if isinstance(fixed_display_value, str)
                    else f"{_GREEN}{fixed_display_value}{_RESET}"
                )
                ai_applied_value = _get_ai_applied_count(result)
                ai_applied_display: str = f"{_GREEN}{ai_applied_value}{_RESET}"
                ai_verified_value = _get_ai_verified_count(result)
                ai_verified_display: str = f"{_GREEN}{ai_verified_value}{_RESET}"
                ai_unverified_value = _get_ai_unverified_count(result)
                # Every note shows together (#3612): unresolved AI fixes, why
                # the result is incomplete, suppression counts and the tool's
                # own notes. An unmeasured residual keeps its own note and
                # carries the reason, so the reason is not stated twice.
                if residual_unknown:
                    residual_detail = residual_unknown_detail(result)
                    residual_note = (
                        f"{UNKNOWN_RESIDUAL_NOTE} ({residual_detail})"
                        if residual_detail
                        else UNKNOWN_RESIDUAL_NOTE
                    )
                else:
                    residual_note = incomplete_note(result) or ""
                notes_display = _notes_cell(
                    [
                        (
                            f"{ai_unverified_value} unresolved"
                            if ai_unverified_value > 0
                            else ""
                        ),
                        NO_FILES_NOTE if matched_no_files(result) else "",
                        *_annotation_notes(result),
                        residual_note,
                    ],
                )

                # Remaining issues display
                if isinstance(remaining_count, str):
                    remaining_display: str = f"{_YELLOW}{remaining_count}{_RESET}"
                else:
                    remaining_display = (
                        f"{_RED}{remaining_count}{_RESET}"
                        if remaining_count > 0
                        else f"{_GREEN}{remaining_count}{_RESET}"
                    )

                summary_data.append(
                    [
                        tool_display,
                        status_display,
                        fixed_display,
                        ai_applied_display,
                        ai_verified_display,
                        remaining_display,
                        notes_display,
                    ],
                )
            else:  # check
                if is_skipped:
                    summary_data.append(
                        [
                            tool_display,
                            _non_run_status_label(result),
                            "-",  # Issues
                            f"{_YELLOW}{skip_reason}{_RESET}" if skip_reason else "",
                        ],
                    )
                    continue

                result_output = result.output or ""

                # Read the failure from the producer's structured fields. The
                # words in its output are not evidence: a clean run may print
                # "timeout" (#3612).
                has_execution_failure = result.execution_failed or result.timed_out

                # Only an incomplete file-less result reaches here; keep the
                # fact beside the reason it is incomplete.
                base_note = NO_FILES_NOTE if matched_no_files(result) else ""

                # Check for framework deferral pattern in output
                if (
                    result_output
                    and result_output.startswith("SKIPPED:")
                    and "detected" in result_output
                ):
                    base_note = "deferred to framework checker"

                # Suppression counts, the tool's own notes (#3352) and the
                # reason an incomplete result is incomplete all show together.
                notes_display = _notes_cell(
                    [
                        base_note,
                        *_annotation_notes(result),
                        incomplete_note(result) or "",
                    ],
                )

                status_display = _ran_status_label(result, action)
                if (has_execution_failure and issues_count == 0) or (
                    not success and issues_count == 0
                ):
                    issues_display = f"{_RED}ERROR{_RESET}"
                else:
                    issues_display = (
                        f"{_GREEN}{issues_count}{_RESET}"
                        if issues_count == 0
                        else f"{_RED}{issues_count}{_RESET}"
                    )

                summary_data.append(
                    [
                        tool_display,
                        status_display,
                        issues_display,
                        notes_display,
                    ],
                )

        # Set headers based on action
        # Use plain headers to avoid ANSI/emojis width misalignment
        headers: list[str]
        if action == Action.TEST:
            headers = [
                "Tool",
                "Status",
                *_TEST_COUNTS,
                "Duration",
                "Notes",
            ]
        elif action == Action.FIX:
            headers = [
                "Tool",
                "Status",
                "Net Resolved",
                "AI-Applied",
                "AI-Resolved",
                "Remaining",
                "Notes",
            ]
        else:
            headers = ["Tool", "Status", "Issues", "Notes"]

        # Render with plain values to ensure proper alignment across terminals
        table: str = tabulate(
            tabular_data=summary_data,
            headers=headers,
            tablefmt="grid",
            stralign="left",
            disable_numparse=True,
        )
        console_output_func(text=table)
        console_output_func(text="")

    except ImportError:
        # Fallback if tabulate not available
        console_output_func(text="Summary table requires tabulate package")


def print_totals_table(
    console_output_func: Callable[..., None],
    action: Action,
    total_issues: int = 0,
    total_fixed: int = 0,
    total_remaining: int = 0,
    affected_files: int = 0,
    severity_errors: int = 0,
    severity_warnings: int = 0,
    severity_info: int = 0,
    total_ai_applied: int = 0,
    total_ai_verified: int = 0,
    total_fixable: int = 0,
    residual_unknown_tools: Sequence[str] = (),
    tool_counts: ToolStatusCounts | None = None,
) -> None:
    """Print a totals summary table for the run.

    Args:
        console_output_func: Function to output text to console.
        action: The action being performed.
        total_issues: Total number of issues found (CHECK/TEST mode).
        total_fixed: Net resolved by the native tools (FIX mode): issues
            detected before the mutation phase minus the residual measured
            after it, which is not any one tool's reported fix count (#1743).
        total_remaining: Total number of remaining issues (FIX mode).
        affected_files: Number of unique files with issues.
        severity_errors: Number of issues at ERROR severity.
        severity_warnings: Number of issues at WARNING severity.
        severity_info: Number of issues at INFO severity.
        total_ai_applied: Total number of AI-applied fixes (FIX mode).
        total_ai_verified: Total number of AI-verified fixes (FIX mode).
        total_fixable: Number of issues the tools flagged as auto-fixable
            (CHECK/TEST mode). When greater than zero, an "Auto-fixable" row is
            shown. The hint to run ``lintro fmt`` is emitted only in CHECK
            mode; TEST mode is read-only and never advertises ``fmt``.
        residual_unknown_tools: Tools whose residual the verify pass could not
            measure (#1743). They are excluded from ``total_fixed`` and
            ``total_remaining``, so the table has to say so: without it a run
            whose only mutator ended in the third state would print a measured
            "0 remaining" under a tool row that reads "unknown".
        tool_counts: Tools shown as PASS and as NOT RUN (#3579). When given,
            the table ends with a "Tools Passed" row, and a "Tools Not Run"
            row when any tool checked no file.
    """
    try:
        import click
        from tabulate import tabulate

        header: str = click.style("\U0001f4ca TOTALS", fg="cyan", bold=True)
        console_output_func(text=header)

        if action == Action.FIX:
            total_resolved = total_fixed + total_ai_verified
            rows: list[list[str | int]] = [
                ["Net Resolved (Native)", total_fixed],
                ["AI Applied Fixes", total_ai_applied],
                ["AI Resolved Fixes", total_ai_verified],
                ["Total Resolved", total_resolved],
                ["Remaining Issues", total_remaining],
                ["Affected Files", affected_files],
            ]
            if residual_unknown_tools:
                # The counts above cover the measured tools only. Naming the
                # rest here is what keeps them from reading as zeroes.
                rows.append(
                    [UNKNOWN_RESIDUAL_ROW, len(residual_unknown_tools)],
                )
        else:
            rows = [
                ["Total Issues", total_issues],
            ]
            if total_issues > 0:
                rows.append(["  Errors", severity_errors])
                rows.append(["  Warnings", severity_warnings])
                rows.append(["  Info", severity_info])
                rows.append(["  Auto-fixable", total_fixable])
            rows.append(["Affected Files", affected_files])
        if tool_counts is not None:
            rows.append([TOOLS_PASSED_ROW, tool_counts.passed])
            if tool_counts.partial:
                rows.append([TOOLS_PARTIAL_ROW, tool_counts.partial])
            if tool_counts.not_run:
                rows.append([TOOLS_NOT_RUN_ROW, tool_counts.not_run])

        headers: list[str] = ["Metric", "Count"]
        table: str = tabulate(
            tabular_data=rows,
            headers=headers,
            tablefmt="grid",
            stralign="left",
            disable_numparse=True,
        )
        console_output_func(text=table)
        console_output_func(text="")

        if residual_unknown_tools:
            named = ", ".join(residual_unknown_tools)
            noun = "tool" if len(residual_unknown_tools) == 1 else "tools"
            console_output_func(
                text=(
                    f"{_YELLOW}Residual unknown for {len(residual_unknown_tools)} "
                    f"{noun} ({named}){_RESET} — the counts above cover only the "
                    "tools the verify pass could measure"
                ),
            )
            console_output_func(text="")

        # In check mode, nudge the user toward auto-fixing when the tools
        # report fixable issues. Only shown when at least one issue is
        # actually flagged fixable, so tools that do not report fixability
        # stay silent. Test mode is read-only and must not advertise `fmt`.
        if action == Action.CHECK and total_fixable > 0:
            noun = "issue" if total_fixable == 1 else "issues"
            console_output_func(
                text=(
                    f"{_GREEN}{total_fixable} auto-fixable {noun}{_RESET} — "
                    f"run `lintro fmt` to fix automatically"
                ),
            )
            console_output_func(text="")

    except ImportError:
        # Fallback if tabulate not available
        console_output_func(text="Totals table requires tabulate package")
