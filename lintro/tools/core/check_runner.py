"""Shared per-file check scaffolding for tool definitions.

Tools that lint one file at a time all repeat the same body: build the command
for the file, run it, parse the output into issues, classify a non-zero exit,
translate a timeout or an OS error into a per-file failure, then aggregate the
per-file results into a single ``ToolResult``. This module holds that body once
so a definition only declares the command, the parser and the two or three
policy choices that actually differ between tools.

The single-file half is exposed as :func:`check_one_file` because the fix
runner needs exactly the same step to capture a file's pre-fix issue set.

Tools that accept many paths per invocation and name the file on every finding
can use :func:`run_batched_check` instead. It hands the files to the tool in
ARG_MAX-safe batches and re-runs any batch that crashes or times out one file
at a time, so a batch failure costs speed, never findings (#3689).

Example:
    >>> def parse(output):  # doctest: +SKIP
    ...     issues, failures = parse_shellcheck_output_with_stats(output)
    ...     if failures:
    ...         raise ValueError("Malformed ShellCheck report")
    ...     return issues
    >>> result = run_per_file_check(  # doctest: +SKIP
    ...     ctx,
    ...     plugin=self,
    ...     command=lambda f: [*self._build_command(), f],
    ...     parse=parse,
    ... )
"""

from __future__ import annotations

import subprocess  # nosec B404 - commands are built by callers, shell disabled
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import click
from loguru import logger

from lintro.models.core.tool_outcome import Checked, TimedOut, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.plugins.file_processor import AggregatedResult, FileProcessingResult
from lintro.tools.core.argv_batching import argv_cost, chunk_paths

if TYPE_CHECKING:
    from lintro.parsers.base_issue import BaseIssue
    from lintro.plugins.base import BaseToolPlugin, PreparedExecution

__all__ = [
    "DEFAULT_CHECK_POLICY",
    "DEFAULT_MAX_FILES_PER_BATCH",
    "PerFileCheckPolicy",
    "LINE_SEPARATORS",
    "check_one_file",
    "has_line_separator",
    "plan_batches",
    "run_batched_check",
    "run_per_file_check",
]

#: Upper bound on files per batched invocation. The argv limit alone would
#: allow thousands of files in one process, but the plugin's timeout applies
#: to each invocation, so a batch must stay small enough to finish inside the
#: deadline that used to cover a single file. pydoclint, the first adopter,
#: checks lintro's own 2,541 files in about 13 s in one sequential pass, so a
#: full batch takes about 1.3 s against its 30 s timeout. A batch that still
#: times out is re-run per file, each run with the full per-file deadline.
DEFAULT_MAX_FILES_PER_BATCH: int = 256

#: Every character ``str.splitlines()`` breaks a line on. A path holding one
#: would split its own file header in a text report, so a line-oriented parser
#: could attribute its findings to the file named above it. Such a path is
#: always given an invocation of its own.
LINE_SEPARATORS: frozenset[str] = frozenset(
    "\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029",
)


def has_line_separator(path: str) -> bool:
    """Tell whether a path holds a character ``str.splitlines()`` splits on.

    Args:
        path: Path to inspect.

    Returns:
        Whether the path contains any of :data:`LINE_SEPARATORS`.
    """
    return not LINE_SEPARATORS.isdisjoint(path)


@dataclass(frozen=True)
class PerFileCheckPolicy:
    """The per-tool choices the shared check loop cannot infer.

    Attributes:
        failure_message: Error recorded when the command exits non-zero
            without producing any parseable issue, which means the invocation
            itself failed rather than the file being dirty. ``None`` (the
            default) uses a standard execution error and preserves raw output.
        issues_imply_failure: Mark a file unsuccessful whenever the parser
            found issues, even if the command exited zero. Needed by tools
            that report findings on a clean exit status.
        label: Progress bar label for the check pass.
        findings_exit_codes: Native exit statuses that mean lint findings.
    """

    failure_message: str | None = None
    issues_imply_failure: bool = False
    label: str = "Processing files"
    findings_exit_codes: frozenset[int] = frozenset({1})


#: Policy for a tool whose exit status is the whole verdict.
DEFAULT_CHECK_POLICY: PerFileCheckPolicy = PerFileCheckPolicy()


def check_one_file(
    *,
    plugin: BaseToolPlugin,
    cmd: list[str],
    parse: Callable[[str], Sequence[BaseIssue]],
    timeout: float,
    failure_message: str | None = None,
    issues_imply_failure: bool = False,
    findings_exit_codes: frozenset[int] = frozenset({1}),
) -> FileProcessingResult:
    """Run one check-style invocation and classify its outcome.

    Args:
        plugin: Plugin whose subprocess helper runs the command.
        cmd: Fully built command line.
        parse: Parser turning the command's output into issues.
        timeout: Per-command timeout in seconds.
        failure_message: Error to record when the command exits non-zero
            without producing any parseable issue. ``None`` uses a standard error.
        issues_imply_failure: Mark the file unsuccessful whenever issues were
            parsed, even on a zero exit status.
        findings_exit_codes: Native statuses reserved for lint findings.

    Returns:
        FileProcessingResult describing the check outcome.
    """
    output = ""
    try:
        process = plugin._run_subprocess_result(cmd=cmd, timeout=timeout)
        success, output = process.success, process.output
        # Parsing stays inside the handler: a malformed report must fail this
        # one file, not abort the whole run. ``_process_files_with_progress``
        # does not catch anything its processor raises.
        issues = list(parse(output))
    except subprocess.TimeoutExpired:
        return FileProcessingResult(
            success=False,
            output=output,
            issues=[],
            skipped=True,
            timed_out=True,
            inspected_files=False,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        return FileProcessingResult(
            success=False,
            output=output,
            issues=[],
            error=str(exc),
            inspected_files=False if isinstance(exc, OSError) else None,
        )

    recognized_verdict = success or (
        process.returncode in findings_exit_codes and bool(issues)
    )
    if not recognized_verdict:
        return FileProcessingResult(
            success=False,
            output=output,
            issues=issues,
            error=failure_message or f"Check failed (exit code {process.returncode})",
        )
    return FileProcessingResult(
        success=success and not (issues_imply_failure and issues),
        output=output,
        issues=issues,
        # This is aggregate execution evidence, not exact file coverage:
        # native exclusions can skip even explicitly requested files.
        inspected_files=True,
        # Sequence-only parsers may silently discard malformed records. A native
        # verdict and surviving findings cannot certify a complete report.
        findings_complete=False,
    )


def _file_processor(
    ctx: PreparedExecution,
    *,
    plugin: BaseToolPlugin,
    command: Callable[[str], list[str]],
    parse: Callable[[str], Sequence[BaseIssue]],
    policy: PerFileCheckPolicy,
    crashed: Callable[[str], bool] | None = None,
    reject_split_headers: bool = False,
) -> Callable[[str], FileProcessingResult]:
    """Build the single-file check step shared by both runners.

    Args:
        ctx: Prepared execution context from ``BaseToolPlugin.prepare``.
        plugin: Plugin the command belongs to.
        command: Builds the check command for one file.
        parse: Parser turning command output into issues.
        policy: Per-tool classification and messaging choices.
        crashed: Recognises a crash in output whose exit status and findings
            look like a verdict. Such a run becomes an execution error that
            keeps the findings it printed and is not recorded as checked.
        reject_split_headers: Treat findings for a path holding a line
            separator as unattributable. The tool prints that path as a
            header, the parser splits it into fragments, and a fragment that
            looks like a path can name a different file. Such a run becomes
            an execution error with no findings and is not recorded as
            checked.

    Returns:
        A callable that checks one file and records it when inspected.
    """

    def process(file_path: str) -> FileProcessingResult:
        """Check one file.

        Args:
            file_path: Path of the file to check.

        Returns:
            FileProcessingResult for the aggregator.
        """
        outcome = check_one_file(
            plugin=plugin,
            cmd=command(file_path),
            parse=parse,
            timeout=ctx.timeout,
            failure_message=policy.failure_message,
            issues_imply_failure=policy.issues_imply_failure,
            findings_exit_codes=policy.findings_exit_codes,
        )
        if (
            crashed is not None
            and outcome.error is None
            and not outcome.timed_out
            and crashed(outcome.output)
        ):
            outcome = FileProcessingResult(
                success=False,
                output=outcome.output,
                issues=outcome.issues,
                error="Check crashed after reporting findings",
                inspected_files=None,
            )
        if reject_split_headers and outcome.issues and has_line_separator(file_path):
            # Any finding here was read from a fragment of the split header,
            # so its file is a guess that may name a real neighbour (#3689).
            outcome = FileProcessingResult(
                success=False,
                output=outcome.output,
                issues=[],
                error=(
                    "Findings cannot be attributed: the file name contains a "
                    "line separator"
                ),
                inspected_files=None,
            )
        # The invocation was handed exactly this discovered path (#3578).
        if outcome.inspected_files is True and outcome.error is None:
            plugin._record_checked([file_path])
        return outcome

    return process


def _aggregate_result(
    result: AggregatedResult,
    *,
    ctx: PreparedExecution,
    plugin: BaseToolPlugin,
) -> ToolResult:
    """Turn the aggregated file outcomes into the tool's ``ToolResult``.

    Args:
        result: Aggregated outcomes of every invocation.
        ctx: Prepared execution context from ``BaseToolPlugin.prepare``.
        plugin: Plugin the result is reported under.

    Returns:
        ToolResult carrying every issue found across the prepared files.
    """
    output = result.build_output(timeout=ctx.timeout)
    return ToolResult.from_outcome(
        ToolOutcome(
            execution=(
                TimedOut(output)
                if result.timed_out
                else Checked(
                    success=result.all_success and result.total_issues == 0,
                    inspected_files=result.inspected_files,
                )
            ),
            issues_count=result.total_issues,
        ),
        name=plugin.definition.name,
        # A clean per-file exit is not affirmative proof of inspection.
        # Producers need native per-file evidence before they can prune debt.
        inspected_paths=None,
        execution_failed=bool(result.execution_failures),
        findings_complete=result.findings_complete and not result.execution_failures,
        output=output,
        issues=result.all_issues,
    )


def run_per_file_check(
    ctx: PreparedExecution,
    *,
    plugin: BaseToolPlugin,
    command: Callable[[str], list[str]],
    parse: Callable[[str], Sequence[BaseIssue]],
    policy: PerFileCheckPolicy = DEFAULT_CHECK_POLICY,
) -> ToolResult:
    """Check every prepared file one at a time and aggregate the outcome.

    Args:
        ctx: Prepared execution context from ``BaseToolPlugin.prepare``.
        plugin: Plugin the command belongs to; supplies subprocess execution,
            progress reporting and the tool name.
        command: Builds the check command for one file.
        parse: Parser turning command output into issues.
        policy: Per-tool classification and messaging choices.

    Returns:
        ToolResult carrying every issue found across the prepared files.
    """
    result = plugin._process_files_with_progress(
        files=ctx.files,
        processor=_file_processor(
            ctx,
            plugin=plugin,
            command=command,
            parse=parse,
            policy=policy,
        ),
        timeout=ctx.timeout,
        label=policy.label,
    )
    return _aggregate_result(result, ctx=ctx, plugin=plugin)


def plan_batches(
    files: Sequence[str],
    *,
    command_prefix: Sequence[str],
    max_files: int = DEFAULT_MAX_FILES_PER_BATCH,
    budget: int | None = None,
) -> list[list[str]]:
    """Split files into batches that fit the argv limit and the file cap.

    A path containing a line separator (see :func:`has_line_separator`) always
    gets a batch of its own, so its findings can never be read under another
    file's header. Batches keep the input order across those splits.

    Args:
        files: Files to hand the tool, in a stable order.
        command_prefix: Command line every batch starts with.
        max_files: Most files one batch may hold.
        budget: Total argv-byte budget per command line. Defaults to
            :func:`lintro.tools.core.argv_batching.argv_byte_budget`.

    Returns:
        Batches in input order. Every batch of two or more files fits the
        budget together with ``command_prefix``.

    Raises:
        ValueError: ``max_files`` is smaller than one.
    """
    if max_files < 1:
        raise ValueError(f"max_files must be at least 1, got {max_files}")
    fixed_arg_bytes = argv_cost(command_prefix)
    batches: list[list[str]] = []

    def flush(run: list[str]) -> None:
        """Chunk one run of ordinary paths onto ``batches``.

        Args:
            run: Consecutive paths without a line separator.
        """
        for chunk in chunk_paths(run, fixed_arg_bytes=fixed_arg_bytes, budget=budget):
            batches.extend(
                chunk[start : start + max_files]
                for start in range(0, len(chunk), max_files)
            )

    run: list[str] = []
    for path in files:
        if has_line_separator(path):
            flush(run)
            run = []
            batches.append([path])
        else:
            run.append(path)
    flush(run)
    return batches


def run_batched_check(
    ctx: PreparedExecution,
    *,
    plugin: BaseToolPlugin,
    command_prefix: Sequence[str],
    parse: Callable[[str], Sequence[BaseIssue]],
    policy: PerFileCheckPolicy = DEFAULT_CHECK_POLICY,
    max_files: int = DEFAULT_MAX_FILES_PER_BATCH,
    budget: int | None = None,
    crashed: Callable[[str], bool] | None = None,
) -> ToolResult:
    """Check the prepared files in batches and aggregate the outcome.

    Only for tools whose output names the file on every finding and whose
    verdict for one file does not depend on which other files share its
    invocation. Each batch is classified exactly like one file in
    :func:`run_per_file_check`. A batch whose invocation did not produce a
    recognised verdict (a crash, an unexpected exit status, a malformed report,
    a launch error or a timeout) is re-run one file at a time, so the result is
    the one the per-file runner would have produced for those files. A batch of
    one file (a lone file, a one-file tail, a path isolated for a line
    separator or a path the argv budget forces alone) is already that per-file
    run, so it runs exactly once and its failure stands. A path with a line
    separator that reports findings is an execution error with no findings:
    its split header could hand them to another file.

    Worst case, a batch of ``N`` files that times out and whose files then each
    time out alone costs ``(N + 1) * timeout``: one deadline for the batch and
    one per file. That is a single deadline more than the per-file runner's
    ``N * timeout`` for the same files. With the default cap of 256 and
    pydoclint's 30 s timeout the bound is 257 x 30 s, about 128.5 minutes,
    reached only if every file hangs.

    The batch verdict comes from the exit status and the parsed findings, so a
    run that reported some findings and then died with a findings exit status
    would look complete. A tool may only adopt this runner if it cannot emit
    such a partial report, or if ``crashed`` recognises one from its output.

    Args:
        ctx: Prepared execution context from ``BaseToolPlugin.prepare``.
        plugin: Plugin the command belongs to; supplies subprocess execution
            and the tool name.
        command_prefix: Command line without file arguments. Files are
            appended after it.
        parse: Parser turning command output into issues.
        policy: Per-tool classification and messaging choices.
        max_files: Most files one invocation may hold.
        budget: Total argv-byte budget per command line. Defaults to the
            OS-derived budget.
        crashed: Recognises a run's output as a crash even when its exit
            status and findings look like a verdict. Such a batch is re-run
            one file at a time; such a one-file run is an execution error
            that keeps the findings it printed.

    Returns:
        ToolResult carrying every issue found across the prepared files.
    """
    prefix = list(command_prefix)
    process_file = _file_processor(
        ctx,
        plugin=plugin,
        command=lambda file_path: [*prefix, file_path],
        parse=parse,
        policy=policy,
        crashed=crashed,
        reject_split_headers=True,
    )
    batches = plan_batches(
        ctx.files,
        command_prefix=prefix,
        max_files=max_files,
        budget=budget,
    )
    aggregated = AggregatedResult()

    def run_batch(batch: list[str]) -> None:
        """Check one batch, falling back to per-file runs when it fails.

        Args:
            batch: Files handed to one invocation.
        """
        if len(batch) == 1:
            # A one-file batch is the per-file run. Retrying it would give a
            # timeout or a crash a second chance to read as clean.
            aggregated.add_file_result(batch[0], process_file(batch[0]))
            return
        outcome = check_one_file(
            plugin=plugin,
            cmd=[*prefix, *batch],
            parse=parse,
            timeout=ctx.timeout,
            failure_message=policy.failure_message,
            issues_imply_failure=policy.issues_imply_failure,
            findings_exit_codes=policy.findings_exit_codes,
        )
        crash_reported = crashed is not None and crashed(outcome.output)
        if outcome.error is None and not outcome.timed_out and not crash_reported:
            if outcome.inspected_files is True:
                plugin._record_checked(batch)
            # The path is only used to name skipped or failed entries, which
            # a recognised verdict never produces.
            aggregated.add_file_result(batch[0], outcome)
            return
        reason = (
            "timed out" if outcome.timed_out else outcome.error or "reported a crash"
        )
        logger.debug(
            f"[{plugin.definition.name}] Batch of {len(batch)} file(s) {reason}; "
            "re-running it one file at a time",
        )
        for file_path in batch:
            aggregated.add_file_result(file_path, process_file(file_path))

    if len(ctx.files) >= 2:
        with click.progressbar(
            length=len(ctx.files),
            label=policy.label,
            bar_template="%(label)s  %(info)s",
        ) as bar:
            for batch in batches:
                run_batch(batch)
                bar.update(len(batch))
    else:
        for batch in batches:
            run_batch(batch)

    return _aggregate_result(aggregated, ctx=ctx, plugin=plugin)
