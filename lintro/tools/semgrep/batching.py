"""Run Semgrep over ARG_MAX-safe batches of files and merge the reports.

Lintro hands Semgrep every discovered file on the command line. A large tree
(20,000 files is about 2.2 MB of argv) exceeds the OS ``ARG_MAX`` limit and the
launch fails with ``[Errno 7] Argument list too long`` (#3655). The file list is
therefore split with :func:`lintro.tools.core.argv_batching.chunk_paths`, the
helper typos and trufflehog already use, and Semgrep runs once per batch. A list
that fits runs as a single invocation, exactly as before.

Batching does not change findings. Semgrep's open-source engine analyses each
file on its own; lintro never passes ``--pro``, so no interfile rule mode can
see across a batch boundary. Every batch gets the same command prefix
(``--config``, ``--exclude``, ``--include``, severity, rule timeouts and the
other flags), the same working directory and therefore the same project root.

Batches are packed to the argv budget with no file cap, so a tree normally runs
in one or two invocations: with ``--config auto`` each invocation resolves the
registry configuration again, so fewer, larger batches are cheaper.

Semgrep reports in JSON, so a path containing a line separator is one JSON
string, never a header a text parser could split, and needs no batch of its
own.

The plugin ``timeout`` is one deadline for the whole scan, shared by every
batch, as it was for the single invocation: each batch gets only the time left,
and a batch that would start after the deadline is not started. The worst case
is therefore the configured ``timeout`` (plus process start-up), not
``timeout`` per batch.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404 - only TimeoutExpired; callers run the command
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

from lintro.tools.core.argv_batching import argv_cost, chunk_paths

__all__ = [
    "BatchRun",
    "BatchedScan",
    "merge_reports",
    "run_batches",
    "summarize_batches",
]


@dataclass(frozen=True)
class BatchRun:
    """What one Semgrep invocation over a batch of files produced.

    Attributes:
        files: Number of files handed to the invocation.
        output: Semgrep's combined output, stripped.
        returncode: Exit status, or None when the process did not finish.
        error: Why the process could not be launched or run, if it could not.
        timed_out: The invocation was stopped on the shared deadline.
        started: False when the deadline was spent before this batch began.
    """

    files: int
    output: str = ""
    returncode: int | None = None
    error: str | None = None
    timed_out: bool = False
    started: bool = True


def run_batches(
    files: Sequence[str],
    *,
    prefix: Sequence[str],
    timeout: float,
    run: Callable[[list[str], float], tuple[int, str]],
    budget: int | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> list[BatchRun]:
    """Run Semgrep once per ARG_MAX-safe batch under one shared deadline.

    Every batch runs once, in input order, even after another batch failed, so
    one failure never hides the findings of the others. No batch is retried.
    Only the deadline stops the loop: a batch that times out spends it, and
    later batches are recorded as not started.

    Args:
        files: Files to scan, in a stable order.
        prefix: Command line every batch starts with; files follow it.
        timeout: Seconds the whole scan may take.
        run: Runs one command with the seconds it may take and returns its
            exit status and output. It may raise ``subprocess.TimeoutExpired``,
            ``OSError``, ``ValueError`` or ``RuntimeError``.
        budget: Total argv-byte budget per command line. Defaults to the
            OS-derived budget.
        clock: Monotonic clock, injectable for tests.

    Returns:
        One entry per batch, in batch order. A file list that fits one command
        line yields exactly one entry.
    """
    fixed = list(prefix)
    # An empty list keeps the single invocation the plugin always made.
    batches = chunk_paths(
        list(files),
        fixed_arg_bytes=argv_cost(fixed),
        budget=budget,
    ) or [[]]
    if len(batches) > 1:
        logger.debug(
            f"[semgrep] {len(files)} file(s) exceed one command line; "
            f"scanning them in {len(batches)} batches",
        )
    deadline = clock() + timeout
    runs: list[BatchRun] = []
    expired = False
    for batch in batches:
        # The first batch gets the whole timeout, exactly as the single
        # invocation did; later ones get what is left of it.
        remaining = deadline - clock() if runs else timeout
        if expired or remaining <= 0:
            # A batch that timed out was given everything left, so the
            # deadline is spent even if the clock has not caught up.
            runs.append(BatchRun(files=len(batch), started=False))
            continue
        try:
            returncode, output = run([*fixed, *batch], remaining)
        except subprocess.TimeoutExpired:
            expired = True
            runs.append(BatchRun(files=len(batch), timed_out=True))
        except (OSError, ValueError, RuntimeError) as exc:
            logger.error(f"Failed to run Semgrep: {exc}")
            runs.append(BatchRun(files=len(batch), error=str(exc)))
        else:
            runs.append(
                BatchRun(files=len(batch), output=output, returncode=returncode),
            )
    return runs


def _dedupe(entries: list[Any]) -> list[Any]:
    """Drop entries identical to an earlier one, keeping the first.

    Args:
        entries: JSON values in report order.

    Returns:
        The entries without exact repeats.
    """
    seen: set[str] = set()
    unique: list[Any] = []
    for entry in entries:
        key = json.dumps(entry, sort_keys=True, default=str)
        if key not in seen:
            seen.add(key)
            unique.append(entry)
    return unique


def _merge_list_field(reports: Sequence[dict[str, Any]], key: str) -> object:
    """Concatenate one list field across reports.

    Args:
        reports: Parsed reports in batch order.
        key: Top-level field to merge.

    Returns:
        The concatenated list, or the first malformed value so the caller's
        validation still sees it. A field no report carries stays absent
        (an empty list).
    """
    merged: list[Any] = []
    for report in reports:
        value = report.get(key, [])
        if not isinstance(value, list):
            return value
        merged.extend(value)
    return merged


def _merge_paths(reports: Sequence[dict[str, Any]]) -> object:
    """Merge the ``paths`` coverage blocks of every report.

    Args:
        reports: Parsed reports in batch order.

    Returns:
        A ``paths`` block whose ``scanned`` (and ``skipped``) lists are the
        concatenation of every batch's. When any batch omitted or garbled its
        block, ``scanned`` is None: coverage is then unknown, never inferred
        from the batches that did report it.
    """
    blocks = [report.get("paths") for report in reports]
    merged: dict[str, Any] = {}
    for key in ("scanned", "skipped"):
        values = [
            block.get(key) if isinstance(block, dict) else None for block in blocks
        ]
        lists = [value for value in values if isinstance(value, list)]
        if len(lists) == len(values):
            merged[key] = [item for value in lists for item in value]
        elif key == "scanned":
            merged[key] = None
    return merged


def _merge_time(reports: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """Merge Semgrep's profiling block, keeping every fixpoint timeout.

    Args:
        reports: Parsed reports in batch order.

    Returns:
        None when no report carries ``time``; otherwise the first block with
        ``fixpoint_timeouts`` concatenated across batches. A malformed list
        in any batch is kept as-is so its reader can flag it.
    """
    blocks = [report.get("time") for report in reports if "time" in report]
    if not blocks:
        return None
    merged: dict[str, Any] = dict(blocks[0]) if isinstance(blocks[0], dict) else {}
    timeouts: list[Any] = []
    for block in blocks:
        raw = block.get("fixpoint_timeouts") if isinstance(block, dict) else None
        if raw is None:
            continue
        if not isinstance(raw, list):
            merged["fixpoint_timeouts"] = raw
            return merged
        timeouts.extend(raw)
    if timeouts or "fixpoint_timeouts" in merged:
        merged["fixpoint_timeouts"] = timeouts
    return merged


def merge_reports(reports: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Merge per-batch Semgrep JSON reports into one report.

    ``results`` are concatenated in batch order. Batches hold disjoint files
    and Semgrep analyses each file on its own, so no finding can appear in two
    batches; results are not deduplicated, which would only risk dropping a
    real finding. ``errors`` are deduplicated, because a configuration error
    (an invalid rule, an unreachable registry) is reported identically by
    every batch. The remaining fields come from the first report.

    Args:
        reports: Parsed reports in batch order; at least one.

    Returns:
        A report shaped like one Semgrep invocation's.
    """
    merged: dict[str, Any] = dict(reports[0])
    merged["results"] = _merge_list_field(reports, "results")
    errors = _merge_list_field(reports, "errors")
    merged["errors"] = _dedupe(errors) if isinstance(errors, list) else errors
    merged["paths"] = _merge_paths(reports)
    profile = _merge_time(reports)
    if profile is not None:
        merged["time"] = profile
    return merged


@dataclass
class BatchedScan:
    """The merged verdict of a scan that ran in several batches.

    Attributes:
        report: Merged JSON report of every batch that produced one.
        failures: One line per batch that did not produce a clean verdict.
        failure_output: ``failures`` followed by those batches' own output.
        parse_failures: Batches whose report could not be read.
        unscanned_files: Files in batches that timed out or never started.
        other_failures: Failed batches that did not time out.
    """

    report: dict[str, Any]
    failures: list[str] = field(default_factory=list)
    failure_output: str = ""
    parse_failures: int = 0
    unscanned_files: int = 0
    other_failures: int = 0

    @property
    def timed_out(self) -> bool:
        """Whether the shared deadline left any file unscanned.

        Returns:
            True when a batch timed out or was never started.
        """
        return self.unscanned_files > 0


def _batch_failure(
    run: BatchRun,
    report: dict[str, Any] | None,
) -> str | None:
    """Say why a finished batch has no clean verdict, if it has none.

    Args:
        run: The finished invocation.
        report: Its parsed report, or None when it could not be read.

    Returns:
        The reason, or None for a clean verdict (exit 0, or exit 1 with
        findings, as for a single invocation).
    """
    if run.error is not None:
        return f"could not run: {run.error}"
    if run.returncode not in (0, 1):
        return f"exit status {run.returncode}"
    if report is None:
        return "its report could not be read"
    if run.returncode == 1 and not report.get("results"):
        return "exit status 1 without findings"
    return None


def summarize_batches(
    runs: Sequence[BatchRun],
    *,
    parse: Callable[[str], dict[str, Any]],
) -> BatchedScan:
    """Fold several batch runs into one merged report and failure account.

    A batch that failed (launch error, unexpected exit status, unreadable
    report) is named in ``failures`` and its own output is kept for
    diagnosis; any report it did produce still contributes findings, so a
    failure never hides them. Only a batch with a clean verdict contributes
    its ``paths`` coverage: a failed batch earns no checked credit.

    Args:
        runs: Every batch, in order.
        parse: Extracts the JSON report from one batch's output; raises
            ``ValueError`` (including ``json.JSONDecodeError``) when it cannot.

    Returns:
        The merged scan.
    """
    total = len(runs)
    reports: list[dict[str, Any]] = []
    clean: list[dict[str, Any]] = []
    scan = BatchedScan(report={})
    details: list[str] = []
    for index, run in enumerate(runs, start=1):
        label = f"Semgrep batch {index} of {total} ({run.files} file(s))"
        if not run.started or run.timed_out:
            scan.unscanned_files += run.files
            stop = "timed out" if run.timed_out else "not started: deadline spent"
            scan.failures.append(f"{label} {stop}")
            continue
        report: dict[str, Any] | None = None
        # A failed exit with no JSON object is a crash, not a bad report, as
        # for a single invocation.
        crashed = run.returncode not in (0, 1) and (
            "{" not in run.output or "}" not in run.output
        )
        if run.error is None and not crashed:
            try:
                report = parse(run.output)
            except ValueError:
                scan.parse_failures += 1
        if report is not None:
            reports.append(report)
        reason = _batch_failure(run, report)
        if reason is None and report is not None:
            clean.append(report)
            continue
        scan.other_failures += 1
        scan.failures.append(f"{label} failed: {reason}")
        details.append(run.output)
    scan.report = merge_reports(reports) if reports else {"results": [], "errors": []}
    if len(clean) < len(reports):
        # Findings from a failed batch are kept, its coverage is not.
        scan.report["paths"] = _merge_paths(clean) if clean else {"scanned": None}
    scan.failure_output = "\n".join(
        [*scan.failures, *(detail for detail in details if detail)],
    )
    return scan
