"""Semgrep runs a file list too long for one command line in batches (#3655)."""

from __future__ import annotations

import json
import subprocess  # nosec B404 - TimeoutExpired only; no real subprocesses
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.models.core.tool_result import ToolResult
from lintro.parsers.semgrep.semgrep_parser import parse_semgrep_output
from lintro.plugins.subprocess_executor import SubprocessResult
from lintro.tools.core.argv_batching import argv_cost
from lintro.tools.semgrep.batching import (
    BatchRun,
    merge_reports,
    run_batches,
    summarize_batches,
)
from lintro.tools.semgrep.definition import SemgrepPlugin, _extract_semgrep_json

FILES = [f"f{index}.py" for index in range(6)]
# A fixed argv budget the size of macOS's 1 MB ``ARG_MAX``. The oversized-argv
# test pins it so it behaves the same on a host with a larger limit.
FIXED_BUDGET = 1_000_000
Finding = tuple[str, int, str]
Responder = Callable[[int, list[str]], SubprocessResult]


def _report(files: list[str], **extra: Any) -> dict[str, Any]:
    """Build the report Semgrep gives for one finding per file.

    Args:
        files: Files the invocation scanned.
        **extra: Top-level fields that replace the defaults.

    Returns:
        A Semgrep JSON report.
    """
    report: dict[str, Any] = {
        "results": [
            {
                "check_id": "test.rule",
                "path": name,
                "start": {"line": 1, "col": 1},
                "end": {"line": 1, "col": 5},
                "extra": {"message": "finding", "severity": "WARNING"},
            }
            for name in files
        ],
        "errors": [],
        "paths": {"scanned": list(files)},
    }
    report.update(extra)
    return report


def _ok(_index: int, files: list[str]) -> SubprocessResult:
    """Answer an invocation as Semgrep does when it reports findings.

    Args:
        _index: Zero-based invocation number (unused).
        files: Files the invocation was handed.

    Returns:
        Exit 0 with one finding per file.
    """
    text = json.dumps(_report(files))
    return SubprocessResult(0, text, "", text)


def _findings(result: ToolResult) -> list[Finding]:
    """Reduce a result's issues to comparable tuples.

    Args:
        result: Result under inspection.

    Returns:
        ``(file, line, rule)`` per issue, sorted.
    """
    return sorted(
        (issue.file, issue.line, getattr(issue, "check_id", ""))
        for issue in result.issues or []
    )


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """Create six files Semgrep discovers.

    Args:
        tmp_path: Directory for the files.

    Returns:
        The directory.
    """
    for name in FILES:
        (tmp_path / name).write_text("value = 1\n")
    return tmp_path


@pytest.fixture
def count_dropped(semgrep_plugin: SemgrepPlugin) -> Callable[[dict[str, Any]], int]:
    """Give ``summarize_batches`` the plugin's own entry accounting.

    Args:
        semgrep_plugin: Plugin whose parser judges each entry.

    Returns:
        Counts the entries of a report the plugin's parser drops.
    """
    return lambda report: semgrep_plugin._parse_report(report)[1]


@pytest.fixture
def two_per_batch(semgrep_plugin: SemgrepPlugin, tree: Path) -> Iterator[None]:
    """Shrink the argv budget so a batch holds two of the six files.

    Args:
        semgrep_plugin: Plugin whose command prefix sizes the budget.
        tree: Fixture tree, used as the scan root.

    Yields:
        None: Control while the budget is patched.
    """

    def budget() -> int:
        """Size the budget from the plugin's options at scan time.

        Returns:
            Room for the command prefix and two files.
        """
        prefix = semgrep_plugin._build_check_command(files=[], cwd=str(tree))
        return argv_cost(prefix) + 2 * argv_cost(["./f0.py"])

    with patch(
        "lintro.tools.core.argv_batching.argv_byte_budget",
        side_effect=budget,
    ):
        yield


def _scan(
    plugin: SemgrepPlugin,
    tree: Path,
    respond: Responder = _ok,
) -> tuple[ToolResult, list[list[str]]]:
    """Run the plugin over the tree against a scripted Semgrep.

    Args:
        plugin: Plugin under test.
        tree: Directory to scan.
        respond: Answers invocation ``n`` given the files it was handed; it
            may raise to simulate a timeout or a launch failure.

    Returns:
        The result and every command line Semgrep was run with.
    """
    calls: list[list[str]] = []
    prefix = plugin._build_check_command(files=[], cwd=str(tree))

    def fake(cmd: list[str], **kwargs: object) -> SubprocessResult:
        """Record the command and answer it.

        Args:
            cmd: Command line lintro ran.
            **kwargs: Timeout and working directory, unused.

        Returns:
            The scripted answer.
        """
        calls.append(cmd)
        return respond(len(calls) - 1, cmd[len(prefix) :])

    with patch.object(plugin, "_run_subprocess_result", side_effect=fake):
        result = plugin.check([str(tree)], {})
    return result, calls


def test_unbatched_command_line_exceeds_the_os_limit(
    semgrep_plugin: SemgrepPlugin,
) -> None:
    """A large tree needs batches; each batch fits and every file runs once.

    The budget is pinned to ``FIXED_BUDGET`` so the result does not depend on
    the host's ``ARG_MAX``: about 1.36 MB of paths exceeds a 1 MB limit but
    fits a Linux host's 2 MB or larger one.

    Args:
        semgrep_plugin: Plugin whose real command prefix is measured.
    """
    files = [
        f"src/application/package_{index // 100}/module_with_a_long_name_{index}.py"
        for index in range(20_000)
    ]
    prefix = semgrep_plugin._build_check_command(files=[])
    seen: list[list[str]] = []

    def run(cmd: list[str], _timeout: float) -> tuple[int, str]:
        seen.append(cmd)
        return 0, json.dumps(_report(cmd[len(prefix) :]))

    with patch(
        "lintro.tools.core.argv_batching.argv_byte_budget",
        return_value=FIXED_BUDGET,
    ):
        runs = run_batches(files, prefix=prefix, timeout=300, run=run)

    budget = FIXED_BUDGET
    assert_that(argv_cost([*prefix, *files])).is_greater_than(budget)
    assert_that(seen).is_length(len(runs))
    assert_that(len(seen)).is_greater_than(1)
    assert_that([argv_cost(cmd) <= budget for cmd in seen]).does_not_contain(False)
    assert_that([cmd[: len(prefix)] for cmd in seen]).contains_only(prefix)
    assert_that([name for cmd in seen for name in cmd[len(prefix) :]]).is_equal_to(
        files,
    )


@pytest.mark.usefixtures("two_per_batch")
def test_batches_repeat_the_flags_and_merge_findings(
    semgrep_plugin: SemgrepPlugin,
    tree: Path,
) -> None:
    """Every batch carries the same config and exclude flags; findings merge.

    Args:
        semgrep_plugin: Plugin under test.
        tree: Six-file fixture tree.
    """
    semgrep_plugin.set_options(config="rules.yml", exclude=["vendor/*"])
    prefix = semgrep_plugin._build_check_command(files=[], cwd=str(tree))

    result, calls = _scan(semgrep_plugin, tree)

    assert_that(calls).is_length(3)
    assert_that([cmd[: len(prefix)] for cmd in calls]).contains_only(prefix)
    assert_that(prefix).contains("rules.yml", "--exclude", "vendor/*")
    assert_that([len(cmd) - len(prefix) for cmd in calls]).is_equal_to([2, 2, 2])
    handed = sorted(Path(name).name for cmd in calls for name in cmd[len(prefix) :])
    assert_that(handed).is_equal_to(FILES)
    assert_that(result.issues_count).is_equal_to(6)
    assert_that(result.execution_failed).is_false()
    assert_that(result.inspected_files).is_true()
    assert_that(result.output).is_none()


def test_one_batch_and_several_batches_report_identical_findings(
    semgrep_plugin: SemgrepPlugin,
    tree: Path,
) -> None:
    """Batching changes the number of invocations, never the verdict.

    Args:
        semgrep_plugin: Plugin under test.
        tree: Six-file fixture tree.
    """
    single, single_calls = _scan(semgrep_plugin, tree)
    prefix = semgrep_plugin._build_check_command(files=[], cwd=str(tree))
    budget = argv_cost(prefix) + 2 * argv_cost(["./f0.py"])
    with patch(
        "lintro.tools.core.argv_batching.argv_byte_budget",
        return_value=budget,
    ):
        batched, batched_calls = _scan(semgrep_plugin, tree)

    assert_that(single_calls).is_length(1)
    assert_that(batched_calls).is_length(3)
    assert_that(_findings(batched)).is_equal_to(_findings(single))
    assert_that(_findings(single)).is_length(6)
    assert_that(
        (batched.success, batched.execution_failed, batched.inspected_files),
    ).is_equal_to((single.success, single.execution_failed, single.inspected_files))


def _fail_second(answer: SubprocessResult) -> Responder:
    """Answer the second invocation with ``answer`` and the rest normally.

    Args:
        answer: What the second invocation returns.

    Returns:
        A responder.
    """

    def respond(index: int, files: list[str]) -> SubprocessResult:
        return answer if index == 1 else _ok(index, files)

    return respond


@pytest.mark.usefixtures("two_per_batch")
@pytest.mark.parametrize(
    ("answer", "parse_failures"),
    [
        (SubprocessResult(2, "fatal: boom", "", "fatal: boom"), None),
        (SubprocessResult(0, "{not json}", "", "{not json}"), 1),
        (
            SubprocessResult(
                1,
                json.dumps({"results": [], "errors": []}),
                "",
                json.dumps({"results": [], "errors": []}),
            ),
            None,
        ),
    ],
    ids=["crash", "unreadable-report", "exit-1-without-findings"],
)
def test_failed_batch_fails_the_scan_and_keeps_other_findings(
    semgrep_plugin: SemgrepPlugin,
    tree: Path,
    answer: SubprocessResult,
    parse_failures: int | None,
) -> None:
    """A failed batch is an execution failure; the others' findings stay.

    Args:
        semgrep_plugin: Plugin under test.
        tree: Six-file fixture tree.
        answer: The second batch's failing answer.
        parse_failures: Expected unreadable-report count.
    """
    result, calls = _scan(semgrep_plugin, tree, _fail_second(answer))

    assert_that(calls).is_length(3)
    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.findings_complete).is_false()
    assert_that(result.issues_count).is_equal_to(4)
    assert_that(result.parse_failures_count).is_equal_to(parse_failures)
    assert_that(result.output).is_not_none().contains("Semgrep batch 2 of 3")


@pytest.mark.usefixtures("two_per_batch")
def test_launch_failure_in_a_batch_fails_the_scan(
    semgrep_plugin: SemgrepPlugin,
    tree: Path,
) -> None:
    """A batch that cannot be launched is named, and no batch is retried.

    Args:
        semgrep_plugin: Plugin under test.
        tree: Six-file fixture tree.
    """

    def respond(index: int, files: list[str]) -> SubprocessResult:
        if index == 1:
            raise OSError("exec failed")
        return _ok(index, files)

    result, calls = _scan(semgrep_plugin, tree, respond)

    assert_that(calls).is_length(3)
    assert_that(result.execution_failed).is_true()
    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(4)
    assert_that(result.output).is_not_none().contains("could not run: exec failed")


@pytest.mark.usefixtures("two_per_batch")
def test_fatal_semgrep_error_in_a_batch_marks_the_scan_incomplete(
    semgrep_plugin: SemgrepPlugin,
    tree: Path,
) -> None:
    """An error-level entry in one batch's report fails the merged scan.

    Args:
        semgrep_plugin: Plugin under test.
        tree: Six-file fixture tree.
    """

    def respond(index: int, files: list[str]) -> SubprocessResult:
        errors = [{"level": "error", "type": "SemgrepError", "message": "bad rule"}]
        report = _report(files, errors=errors if index == 2 else [])
        text = json.dumps(report)
        return SubprocessResult(0, text, "", text)

    result, calls = _scan(semgrep_plugin, tree, respond)

    assert_that(calls).is_length(3)
    assert_that(result.execution_failed).is_true()
    assert_that(result.findings_complete).is_false()
    assert_that(result.issues_count).is_equal_to(6)
    assert_that(result.output).is_not_none().contains("bad rule")


@pytest.mark.usefixtures("two_per_batch")
def test_timed_out_batch_stops_the_scan_and_keeps_earlier_findings(
    semgrep_plugin: SemgrepPlugin,
    tree: Path,
) -> None:
    """A timeout spends the shared deadline; later batches never start.

    Args:
        semgrep_plugin: Plugin under test.
        tree: Six-file fixture tree.
    """

    def respond(index: int, files: list[str]) -> SubprocessResult:
        if index == 1:
            raise subprocess.TimeoutExpired(cmd=["semgrep"], timeout=1)
        return _ok(index, files)

    result, calls = _scan(semgrep_plugin, tree, respond)

    assert_that(calls).is_length(2)
    assert_that(result.timed_out).is_true()
    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_false()
    assert_that(result.issues_count).is_equal_to(2)
    assert_that(result.output).is_not_none().contains(
        "4 of 6 file(s) were not scanned",
        "Semgrep batch 2 of 3 (2 file(s)) timed out",
        "Semgrep batch 3 of 3 (2 file(s)) not started",
    )


@pytest.mark.usefixtures("two_per_batch")
def test_timeout_after_another_batch_failed_names_both(
    semgrep_plugin: SemgrepPlugin,
    tree: Path,
) -> None:
    """A crash before the timeout stays visible next to it.

    Args:
        semgrep_plugin: Plugin under test.
        tree: Six-file fixture tree.
    """

    def respond(index: int, files: list[str]) -> SubprocessResult:
        if index == 0:
            return SubprocessResult(2, "fatal", "", "fatal")
        if index == 1:
            raise subprocess.TimeoutExpired(cmd=["semgrep"], timeout=1)
        return _ok(index, files)

    result, calls = _scan(semgrep_plugin, tree, respond)

    assert_that(calls).is_length(2)
    assert_that(result.timed_out).is_true()
    assert_that(result.execution_failed).is_true()
    assert_that(result.failure_besides_timeout).is_not_none().contains("1 Semgrep")
    assert_that(result.issues_count).is_zero()


def test_spent_deadline_skips_remaining_batches() -> None:
    """Batches share one deadline; one past it is recorded, not launched."""
    ticks = iter([0.0, 11.0, 11.0])
    seen: list[float] = []

    def run(cmd: list[str], timeout: float) -> tuple[int, str]:
        seen.append(timeout)
        return 0, json.dumps(_report(cmd[1:]))

    runs = run_batches(
        ["a.py", "b.py", "c.py"],
        prefix=["semgrep"],
        timeout=10,
        run=run,
        budget=argv_cost(["semgrep", "a.py"]),
        clock=lambda: next(ticks),
    )

    assert_that(seen).is_equal_to([10])
    assert_that([(run.started, run.files) for run in runs]).is_equal_to(
        [(True, 1), (False, 1), (False, 1)],
    )


def test_later_batches_get_only_the_time_left() -> None:
    """The second batch is given what remains of the shared deadline."""
    ticks = iter([100.0, 104.0])
    seen: list[float] = []

    def run(cmd: list[str], timeout: float) -> tuple[int, str]:
        seen.append(timeout)
        return 0, json.dumps(_report(cmd[1:]))

    run_batches(
        ["a.py", "b.py"],
        prefix=["semgrep"],
        timeout=10,
        run=run,
        budget=argv_cost(["semgrep", "a.py"]),
        clock=lambda: next(ticks),
    )

    assert_that(seen).is_equal_to([10, 6.0])


def test_merge_deduplicates_errors_but_not_results() -> None:
    """A config error every batch repeats is reported once."""
    error = {"level": "error", "type": "InvalidRuleSchemaError", "message": "x"}
    first = _report(["a.py"], errors=[error])
    second = _report(["b.py"], errors=[error])

    merged = merge_reports([first, second])

    assert_that(merged["errors"]).is_equal_to([error])
    assert_that([result["path"] for result in merged["results"]]).is_equal_to(
        ["a.py", "b.py"],
    )
    assert_that(merged["paths"]).is_equal_to({"scanned": ["a.py", "b.py"]})


@pytest.mark.parametrize(
    ("second_paths", "expected"),
    [
        ({"scanned": ["b.py"], "skipped": []}, {"scanned": ["a.py", "b.py"]}),
        (None, {"scanned": None}),
        ({"scanned": "b.py"}, {"scanned": None}),
    ],
    ids=["both-reported", "missing", "malformed"],
)
def test_merge_never_infers_coverage_a_batch_did_not_report(
    second_paths: object,
    expected: dict[str, object],
) -> None:
    """Scanned paths merge only when every batch reported them.

    Args:
        second_paths: The second batch's ``paths`` block.
        expected: Merged ``scanned`` entry.
    """
    first = _report(["a.py"])
    second = _report(["b.py"], paths=second_paths)

    merged = merge_reports([first, second])

    assert_that(merged["paths"]["scanned"]).is_equal_to(expected["scanned"])


def test_merge_keeps_every_fixpoint_timeout() -> None:
    """Profiling entries from each batch survive the merge."""
    first = _report(["a.py"], time={"fixpoint_timeouts": [{"rule_id": "r1"}]})
    second = _report(["b.py"], time={"fixpoint_timeouts": [{"rule_id": "r2"}]})

    merged = merge_reports([first, second])

    assert_that(merged["time"]["fixpoint_timeouts"]).is_equal_to(
        [{"rule_id": "r1"}, {"rule_id": "r2"}],
    )


def test_failed_batch_earns_no_scanned_credit(
    count_dropped: Callable[[dict[str, Any]], int],
) -> None:
    """Coverage from a batch without a clean verdict is not merged.

    Args:
        count_dropped: The plugin's entry accounting.
    """
    clean = BatchRun(files=1, output=json.dumps(_report(["a.py"])), returncode=0)
    failed = BatchRun(files=1, output=json.dumps(_report(["b.py"])), returncode=2)

    scan = summarize_batches(
        [clean, failed],
        parse=_extract_semgrep_json,
        count_dropped=count_dropped,
    )

    assert_that(scan.report["paths"]).is_equal_to({"scanned": ["a.py"]})
    assert_that([result["path"] for result in scan.report["results"]]).is_equal_to(
        ["a.py", "b.py"],
    )
    assert_that(scan.failures).is_equal_to(
        ["Semgrep batch 2 of 2 (1 file(s)) failed: exit status 2"],
    )


def test_path_with_a_line_separator_stays_one_argument(
    count_dropped: Callable[[dict[str, Any]], int],
) -> None:
    """A newline in a path is one argv entry and one JSON path, never split.

    Args:
        count_dropped: The plugin's entry accounting.
    """
    odd = "odd\nname.py"
    seen: list[list[str]] = []

    def run(cmd: list[str], _timeout: float) -> tuple[int, str]:
        seen.append(cmd)
        return 0, json.dumps(_report(cmd[1:]))

    runs = run_batches(["a.py", odd], prefix=["semgrep"], timeout=10, run=run)
    scan = summarize_batches(
        runs,
        parse=_extract_semgrep_json,
        count_dropped=count_dropped,
    )
    issues = parse_semgrep_output(output=json.dumps(scan.report))

    assert_that(seen).is_equal_to([["semgrep", "a.py", odd]])
    assert_that([issue.file for issue in issues]).is_equal_to(["a.py", odd])


def _answer(report: object, returncode: int = 0) -> SubprocessResult:
    """Answer an invocation with a JSON document.

    Args:
        report: The JSON value Semgrep prints.
        returncode: Its exit status.

    Returns:
        The scripted answer.
    """
    text = json.dumps(report)
    return SubprocessResult(returncode, text, "", text)


@pytest.mark.usefixtures("two_per_batch")
def test_batch_without_a_results_list_is_not_a_clean_empty_scan(
    semgrep_plugin: SemgrepPlugin,
    tree: Path,
) -> None:
    """``{}`` next to empty reports fails the scan instead of passing it.

    Args:
        semgrep_plugin: Plugin under test.
        tree: Six-file fixture tree.
    """

    def respond(index: int, _files: list[str]) -> SubprocessResult:
        return _answer({} if index == 0 else {"results": [], "errors": []})

    result, calls = _scan(semgrep_plugin, tree, respond)

    assert_that(calls).is_length(3)
    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.findings_complete).is_false()
    assert_that(result.inspected_files).is_not_equal_to(True)
    assert_that(result.output).is_not_none().contains(
        "Semgrep batch 1 of 3 (2 file(s)) failed: its report has no results list",
    )


@pytest.mark.usefixtures("two_per_batch")
@pytest.mark.parametrize(
    ("malformed", "reason"),
    [
        ({"results": None}, "its report has no results list"),
        ({"results": [], "errors": "boom"}, "its report's errors field is not a list"),
    ],
    ids=["results-null", "errors-not-a-list"],
)
def test_malformed_batch_report_fails_the_scan_and_keeps_sibling_findings(
    semgrep_plugin: SemgrepPlugin,
    tree: Path,
    malformed: dict[str, object],
    reason: str,
) -> None:
    """A malformed report never discards the findings of the valid batches.

    Args:
        semgrep_plugin: Plugin under test.
        tree: Six-file fixture tree.
        malformed: The second batch's report.
        reason: The diagnostic lintro gives for it.
    """
    result, calls = _scan(semgrep_plugin, tree, _fail_second(_answer(malformed)))

    assert_that(calls).is_length(3)
    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.findings_complete).is_false()
    assert_that(_findings(result)).is_equal_to(
        [(f"f{index}.py", 1, "test.rule") for index in (0, 1, 4, 5)],
    )
    assert_that(result.parse_failures_count).is_equal_to(1)
    assert_that(result.output).is_not_none().contains(
        f"Semgrep batch 2 of 3 (2 file(s)) failed: {reason}",
    )


def test_malformed_batch_earns_no_scanned_credit(
    count_dropped: Callable[[dict[str, Any]], int],
) -> None:
    """A batch without a results list adds neither coverage nor findings.

    Args:
        count_dropped: The plugin's entry accounting.
    """
    clean = BatchRun(files=1, output=json.dumps(_report(["a.py"])), returncode=0)
    malformed = BatchRun(
        files=1,
        output=json.dumps({"results": None, "paths": {"scanned": ["b.py"]}}),
        returncode=0,
    )

    scan = summarize_batches(
        [clean, malformed],
        parse=_extract_semgrep_json,
        count_dropped=count_dropped,
    )

    assert_that(scan.report["paths"]).is_equal_to({"scanned": ["a.py"]})
    assert_that(scan.report["results"]).is_length(1)
    assert_that(scan.unscanned_files).is_equal_to(1)
    assert_that(scan.timed_out).is_false()


@pytest.mark.usefixtures("two_per_batch")
def test_fatal_error_before_a_timeout_keeps_both_failures(
    semgrep_plugin: SemgrepPlugin,
    tree: Path,
) -> None:
    """An error-level entry stays an execution failure next to the timeout.

    Args:
        semgrep_plugin: Plugin under test.
        tree: Six-file fixture tree.
    """

    def respond(index: int, _files: list[str]) -> SubprocessResult:
        if index == 1:
            raise subprocess.TimeoutExpired(cmd=["semgrep"], timeout=1)
        errors = [{"level": "error", "message": "fatal"}]
        return _answer({"results": [], "errors": errors})

    result, calls = _scan(semgrep_plugin, tree, respond)

    assert_that(calls).is_length(2)
    assert_that(result.timed_out).is_true()
    assert_that(result.execution_failed).is_true()
    assert_that(result.failure_besides_timeout).is_not_none().contains(
        "1 Semgrep batch(es) failed besides the timeout",
    )
    assert_that(result.output).is_not_none().contains(
        "Semgrep batch 1 of 3 (2 file(s)) failed: "
        "Semgrep reported 1 error-level error(s)",
        "6 of 6 file(s) were not scanned",
    )


@pytest.mark.usefixtures("two_per_batch")
def test_launch_failure_before_a_timeout_counts_as_unscanned(
    semgrep_plugin: SemgrepPlugin,
    tree: Path,
) -> None:
    """Files of a batch that never launched are unscanned, like timed-out ones.

    Args:
        semgrep_plugin: Plugin under test.
        tree: Six-file fixture tree.
    """

    def respond(index: int, _files: list[str]) -> SubprocessResult:
        if index == 0:
            raise OSError("exec failed")
        raise subprocess.TimeoutExpired(cmd=["semgrep"], timeout=1)

    result, calls = _scan(semgrep_plugin, tree, respond)

    assert_that(calls).is_length(2)
    assert_that(result.timed_out).is_true()
    assert_that(result.execution_failed).is_true()
    assert_that(result.failure_besides_timeout).is_not_none()
    assert_that(result.output).is_not_none().contains(
        "6 of 6 file(s) were not scanned",
        "Semgrep batch 1 of 3 (2 file(s)) failed: could not run: exec failed",
        "Semgrep batch 2 of 3 (2 file(s)) timed out",
    )


def test_batch_with_an_unparsable_result_earns_no_scanned_credit(
    count_dropped: Callable[[dict[str, Any]], int],
) -> None:
    """``results: [{}]`` fails its batch before any coverage is credited.

    Args:
        count_dropped: The plugin's entry accounting.
    """
    clean = BatchRun(files=1, output=json.dumps(_report(["a.py"])), returncode=0)
    bad = BatchRun(
        files=1,
        output=json.dumps(
            {"results": [{}], "errors": [], "paths": {"scanned": ["b.py"]}},
        ),
        returncode=0,
    )

    scan = summarize_batches(
        [clean, bad],
        parse=_extract_semgrep_json,
        count_dropped=count_dropped,
    )

    assert_that(scan.report["paths"]).is_equal_to({"scanned": ["a.py"]})
    assert_that(scan.report["results"]).is_length(2)
    assert_that(scan.unscanned_files).is_equal_to(1)
    assert_that(scan.other_failures).is_equal_to(1)
    assert_that(scan.parse_failures).is_equal_to(0)
    assert_that(scan.failures).is_equal_to(
        [
            "Semgrep batch 2 of 2 (1 file(s)) failed: "
            "lintro could not parse 1 entry(ies) of its report",
        ],
    )


@pytest.mark.usefixtures("two_per_batch")
def test_unparsable_result_before_a_timeout_keeps_both_failures(
    semgrep_plugin: SemgrepPlugin,
    tree: Path,
) -> None:
    """A dropped result entry stays an execution failure next to the timeout.

    Args:
        semgrep_plugin: Plugin under test.
        tree: Six-file fixture tree.
    """

    def respond(index: int, files: list[str]) -> SubprocessResult:
        if index == 1:
            raise subprocess.TimeoutExpired(cmd=["semgrep"], timeout=1)
        report = _report(files)
        report["results"].append({})
        return _answer(report)

    result, calls = _scan(semgrep_plugin, tree, respond)

    assert_that(calls).is_length(2)
    assert_that(result.timed_out).is_true()
    assert_that(result.execution_failed).is_true()
    assert_that(result.findings_complete).is_false()
    assert_that(result.failure_besides_timeout).is_not_none().contains(
        "1 Semgrep batch(es) failed besides the timeout",
    )
    assert_that(_findings(result)).is_equal_to(
        [("f0.py", 1, "test.rule"), ("f1.py", 1, "test.rule")],
    )
    assert_that(result.parse_failures_count).is_equal_to(1)
    assert_that(result.output).is_not_none().contains(
        "6 of 6 file(s) were not scanned",
        "Semgrep batch 1 of 3 (2 file(s)) failed: "
        "lintro could not parse 1 entry(ies) of its report",
        "Semgrep batch 2 of 3 (2 file(s)) timed out",
    )


@pytest.mark.usefixtures("two_per_batch")
def test_unparsable_result_without_a_timeout_fails_the_scan(
    semgrep_plugin: SemgrepPlugin,
    tree: Path,
) -> None:
    """A batch whose result is dropped fails the scan and keeps its findings.

    Args:
        semgrep_plugin: Plugin under test.
        tree: Six-file fixture tree.
    """

    def respond(index: int, files: list[str]) -> SubprocessResult:
        report = _report(files)
        if index == 1:
            report["results"].append({})
        return _answer(report)

    result, calls = _scan(semgrep_plugin, tree, respond)

    assert_that(calls).is_length(3)
    assert_that(result.timed_out).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.findings_complete).is_false()
    assert_that(result.issues_count).is_equal_to(6)
    assert_that(result.parse_failures_count).is_equal_to(1)
    assert_that(result.output).is_not_none().contains(
        "Semgrep batch 2 of 3 (2 file(s)) failed: "
        "lintro could not parse 1 entry(ies) of its report",
    )
