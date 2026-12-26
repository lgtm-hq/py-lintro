"""A scan Semgrep could not fully complete is not a clean pass (#3613).

The reports under ``fixtures/`` are real output of the Semgrep version lintro
pins (each report's ``version`` field records it), captured with
``uvx --from semgrep==<pin> semgrep scan --json --metrics off`` on crafted
inputs; the timing (``time``, ``profiling_results``) was dropped except where
it carries what the test reads:

- ``partial_parsing.json``: TypeScript Semgrep only partially parses, with a
  finding on a line it did parse (``["PartialParsing", [...]]`` type);
- ``syntax_error.json``: TypeScript Semgrep could not parse at all
  (``"Syntax error"`` type);
- ``rule_timeout.json``: one rule timing out on a file under ``--timeout 1``
  while another rule still reports a finding (``"Timeout"`` with a rule id);
- ``too_many_matches.json``: 12,000 ``eval(1)`` lines under a rule matching
  ``eval(...)``; Semgrep drops that rule's findings for the file and reports
  ``"Too many matches"``;
- ``fixpoint_timeout.json``: a taint rule over ``a = source(); sink(a)``,
  80,000 ``a = step(a)`` lines and a second ``sink(a)``, under ``--timeout 60
  --max-target-bytes 0``. Only the first sink is reported, ``errors`` is
  empty, and the timeout is only in ``time.fixpoint_timeouts``, which is
  kept, with ``profiling_results`` dropped;
- ``invalid_rule.json``: a rule whose pattern does not parse, an
  ``error``-level entry that names no file, from a run that exits 2;
- ``incompatible_rule.json`` and ``missing_plugin.json``: ``info``-level
  entries for a rule needing a newer Semgrep and an Apex rule needing a Pro
  extension. Their ``path`` (the rule file, a temporary file for the second)
  was shortened.

Types Semgrep does not emit on demand (``Out of memory``, ``Stack
overflow``, ``Lexical error``) reuse the timeout entry under their wire names
from ``error_type`` in ``semgrep_output_v1.atd`` at that release's tag.
Semgrep always sends ``level``; an entry without one is built by removing it.
"""

from __future__ import annotations

import copy
import json
import subprocess  # nosec B404 - TimeoutExpired only; no real subprocesses
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.enums.action import Action
from lintro.models.core.tool_result import ToolResult
from lintro.plugins.subprocess_executor import SubprocessResult
from lintro.tools.core.argv_batching import argv_cost
from lintro.tools.semgrep.batching import merge_reports
from lintro.tools.semgrep.coverage import (
    coverage_lines,
    coverage_reason,
    fixpoint_text,
    parse_semgrep_error,
    read_fixpoint_timeouts,
)
from lintro.tools.semgrep.definition import SemgrepPlugin
from lintro.utils.execution.exit_codes import determine_exit_code, has_no_verdict
from lintro.utils.fingerprint_baseline import baseline_incomplete_reason, snapshot
from lintro.utils.json_output import serialize_tool_result
from lintro.utils.output.file_writer import render_markdown_report
from lintro.utils.output.sarif import execution_notifications
from lintro.utils.result_reason import incomplete_note, incomplete_reason
from lintro.utils.summary_tables import print_summary_table
from lintro.utils.tool_metadata import (
    DIAGNOSTIC_LINE_LIMIT,
    tool_diagnostics,
    tool_notes,
)

_FIXTURES = Path(__file__).parent / "fixtures"

#: Each coverage fixture: findings it keeps, and its one diagnostic.
_COVERAGE = {
    "partial_parsing": (
        1,
        "1 partial parse",
        {
            "path": "partial.ts",
            "type": "PartialParsing",
            "message": "Syntax error at line partial.ts:4: `z` was unexpected",
        },
    ),
    "syntax_error": (
        0,
        "1 syntax error",
        {
            "path": "d.ts",
            "type": "Syntax error",
            "message": "Syntax error at line d.ts:1: `eval(`${ ` was unexpected",
        },
    ),
    "rule_timeout": (
        1,
        "1 timeout",
        {
            "path": "big.py",
            "rule_id": "slow-rule",
            "type": "Timeout",
            "message": "Timeout when running slow-rule on big.py",
        },
    ),
    "too_many_matches": (
        0,
        "1 too many matches",
        {
            "path": "eval.py",
            "rule_id": "eval-demo",
            "type": "Too many matches",
            "message": "Too many matches when running eval-demo on eval.py: An "
            "error occurred while invoking the Semgrep engine. Please help us "
            "fix this by creating an issue at https://github.com/semgrep/semgrep"
            " 1 rules res\u2026",
        },
    ),
}

#: The one fixpoint timeout in ``fixpoint_timeout.json``, as a diagnostic.
_FIXPOINT = {
    "path": "big.py",
    "line": 1,
    "type": "Fixpoint timeout",
    "message": "Fixpoint timeout while performing taint analysis at "
    "big.py:1:4 [rules: 1, first: taint-demo]",
}

#: The Notes column text for that one timeout.
_FIXPOINT_SUMMARY = (
    "1 fixpoint timeout(s) in 1 file(s); taint analysis was cut short there "
    "(try semgrep:jobs=1)"
)


def _report(name: str) -> dict[str, Any]:
    """Load a captured Semgrep report.

    Args:
        name: Fixture name without extension.

    Returns:
        The decoded report.
    """
    data: dict[str, Any] = json.loads((_FIXTURES / f"{name}.json").read_text())
    return data


def _scan(
    plugin: SemgrepPlugin,
    tmp_path: Path,
    report: dict[str, Any],
    *,
    options: dict[str, object] | None = None,
    returncode: int = 0,
) -> ToolResult:
    """Run the real plugin over files named by a report, doubling Semgrep.

    Args:
        plugin: Plugin with the version check bypassed.
        tmp_path: Scan root; the report's scanned paths are created in it.
        report: What Semgrep prints.
        options: Runtime options, such as ``incomplete``.
        returncode: Semgrep's exit status.

    Returns:
        The plugin's result.
    """
    for name in report.get("paths", {}).get("scanned", []) or ["scan.py"]:
        (tmp_path / name).write_text("x = 1\n", encoding="utf-8")
    raw = json.dumps(report)
    with patch.object(
        plugin,
        "_run_subprocess_result",
        return_value=SubprocessResult(returncode, raw, "", raw),
    ):
        return plugin.check([str(tmp_path)], options or {})


def _notes(result: ToolResult) -> list[dict[str, str]]:
    """Return the notes other than the rule source every result names (#3614).

    Args:
        result: The plugin's result.

    Returns:
        The remaining notes, in order.
    """
    return [
        note
        for note in tool_notes(result.metadata)
        if not note["summary"].startswith("rules: ")
    ]


@pytest.mark.parametrize("name", sorted(_COVERAGE))
def test_coverage_loss_fails_the_scan_and_keeps_findings(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
    name: str,
) -> None:
    """By default a scan with coverage loss is an incomplete failure.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
        name: Captured report.
    """
    findings, kinds, diagnostic = _COVERAGE[name]

    result = _scan(semgrep_plugin, tmp_path, _report(name))

    reason = f"Semgrep could not fully analyse 1 file(s): {kinds}"
    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.inspected_files).is_none()
    assert_that(result.findings_complete).is_false()
    assert_that(result.issues_count).is_equal_to(findings)
    assert_that(result.issues).is_length(findings)
    assert_that(incomplete_note(result)).is_equal_to(f"incomplete: {reason}")
    assert_that(tool_diagnostics(result.metadata)).is_equal_to([diagnostic])
    rule = f" [rule {diagnostic['rule_id']}]" if "rule_id" in diagnostic else ""
    assert_that(result.output).is_equal_to(
        f"{reason}\n  {diagnostic['path']}: {diagnostic['type']}{rule}: "
        f"{diagnostic['message']}",
    )
    assert_that(baseline_incomplete_reason(result)).is_not_none()
    assert_that(has_no_verdict(result)).is_true()
    exit_codes = [
        determine_exit_code(Action.CHECK, [result], findings, findings, detail=d)
        for d in (False, True)
    ]
    assert_that(exit_codes).is_equal_to([1, 3])


@pytest.mark.parametrize("name", sorted(_COVERAGE))
def test_warn_leaves_the_verdict_to_findings(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
    name: str,
) -> None:
    """``incomplete=warn`` keeps pass or fail, notes the loss, and blocks baselining.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
        name: Captured report.
    """
    findings, kinds, diagnostic = _COVERAGE[name]

    result = _scan(
        semgrep_plugin,
        tmp_path,
        _report(name),
        options={"incomplete": "warn"},
    )

    assert_that(result.success).is_equal_to(findings == 0)
    assert_that(result.execution_failed).is_false()
    assert_that(result.inspected_files).is_none()
    assert_that(result.issues_count).is_equal_to(findings)
    assert_that(incomplete_reason(result)).is_none()
    assert_that(tool_diagnostics(result.metadata)).is_equal_to([diagnostic])
    [note] = _notes(result)
    assert_that(note["summary"]).is_equal_to(
        "coverage warning: 1 part(s) not fully analysed (semgrep:incomplete=warn)",
    )
    assert_that(note["message"]).starts_with(
        f"Semgrep could not fully analyse 1 file(s): {kinds}\n"
        f"  {diagnostic['path']}: {diagnostic['type']}",
    )
    assert_that(baseline_incomplete_reason(result)).is_equal_to(
        "file inspection was not confirmed",
    )
    assert_that(has_no_verdict(result)).is_false()
    exit_codes = [
        determine_exit_code(Action.CHECK, [result], findings, findings, detail=d)
        for d in (False, True)
    ]
    assert_that(exit_codes).is_equal_to([1, 1] if findings else [0, 0])


@pytest.mark.parametrize("mode", ["fail", "warn"])
def test_neither_mode_lets_findings_into_the_baseline(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
    mode: str,
) -> None:
    """A baseline snapshot acknowledges no finding of an incomplete scan.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
        mode: The ``incomplete`` option.
    """
    result = _scan(
        semgrep_plugin,
        tmp_path,
        _report("rule_timeout"),
        options={"incomplete": mode},
    )

    assert_that(result.issues).is_length(1)
    assert_that(snapshot([result], root=tmp_path).entries).is_empty()


@pytest.mark.parametrize("mode", ["fail", "warn"])
def test_invalid_rule_without_a_path_stays_a_failure(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
    mode: str,
) -> None:
    """An error-level entry naming no file fails the run in either mode.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
        mode: The ``incomplete`` option.
    """
    result = _scan(
        semgrep_plugin,
        tmp_path,
        _report("invalid_rule"),
        options={"incomplete": mode},
        returncode=2,
    )

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(_notes(result)).is_empty()
    assert_that(tool_diagnostics(result.metadata)).is_equal_to(
        [
            {
                "rule_id": "broken-pattern",
                "type": "Rule parse error",
                "message": "Rule parse error in rule broken-pattern: Invalid "
                "pattern for Python: Stdlib.Parsing.Parse_error ----- pattern "
                "----- os.system( ----- end pattern -----",
            },
        ],
    )


@pytest.mark.parametrize(
    ("returncode", "raw"),
    [(2, "semgrep: command crashed"), (0, "{not json")],
    ids=["launch-failure", "malformed-report"],
)
def test_warn_never_downgrades_a_hard_failure(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
    returncode: int,
    raw: str,
) -> None:
    """A crashed run or an unreadable report is still red under ``warn``.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
        returncode: Semgrep's exit status.
        raw: What Semgrep printed.
    """
    (tmp_path / "scan.py").write_text("x = 1\n", encoding="utf-8")
    with patch.object(
        semgrep_plugin,
        "_run_subprocess_result",
        return_value=SubprocessResult(returncode, raw, "", raw),
    ):
        result = semgrep_plugin.check([str(tmp_path)], {"incomplete": "warn"})

    assert_that(result.success).is_false()
    assert_that(incomplete_reason(result)).is_not_none()
    assert_that(has_no_verdict(result)).is_true()


def test_entry_without_a_level_fails_in_warn_mode(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
) -> None:
    """An entry without a level reads as an error, which ``warn`` keeps red.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
    """
    report = _report("syntax_error")
    del report["errors"][0]["level"]

    result = _scan(semgrep_plugin, tmp_path, report, options={"incomplete": "warn"})

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(_notes(result)).is_empty()
    assert_that(tool_diagnostics(result.metadata)).is_length(1)


@pytest.mark.parametrize(
    ("wire_type", "label"),
    [
        ("Out of memory", "out of memory"),
        ("Stack overflow", "stack overflow"),
        ("Lexical error", "lexical error"),
        ("A type Semgrep adds later", "a type semgrep adds later"),
        (None, "unknown"),
    ],
    ids=["oom", "stack", "lexical", "unknown-type", "missing"],
)
def test_every_warn_type_is_coverage_loss(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
    wire_type: object,
    label: str,
) -> None:
    """Rule-level limits and types lintro does not know all fail the scan.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
        wire_type: The entry's ``type`` as Semgrep would send it.
        label: How the summary line counts it.
    """
    report = _report("rule_timeout")
    report["errors"][0]["type"] = wire_type

    result = _scan(semgrep_plugin, tmp_path, report)

    assert_that(result.execution_failed).is_true()
    assert_that(result.issues).is_length(1)
    assert_that(incomplete_reason(result)).is_equal_to(
        f"Semgrep could not fully analyse 1 file(s): 1 {label}",
    )


@pytest.mark.parametrize(
    ("name", "findings"),
    [("incompatible_rule", 1), ("missing_plugin", 0)],
)
def test_info_entries_are_neither_loss_nor_diagnostics(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
    name: str,
    findings: int,
) -> None:
    """An info-level notice leaves the scan complete and the verdict to findings.

    Semgrep reports a rule it will not run (it needs a newer Semgrep, or a Pro
    extension) at level ``info`` and exits 0. That is not coverage loss.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
        name: Captured report with one info-level entry.
        findings: Findings that report keeps.
    """
    report = _report(name)
    assert_that([entry["level"] for entry in report["errors"]]).is_equal_to(
        ["info"],
    )
    # lintro targets no ``.cls`` file, so give it one it does target.
    (tmp_path / "scan.py").write_text("x = 1\n", encoding="utf-8")

    result = _scan(semgrep_plugin, tmp_path, report)

    assert_that(result.success).is_equal_to(findings == 0)
    assert_that(result.execution_failed).is_false()
    assert_that(result.inspected_files).is_true()
    assert_that(result.findings_complete).is_true()
    assert_that(incomplete_reason(result)).is_none()
    assert_that(_notes(result)).is_empty()
    assert_that(tool_diagnostics(result.metadata)).is_empty()
    exit_codes = [
        determine_exit_code(Action.CHECK, [result], findings, findings, detail=d)
        for d in (False, True)
    ]
    assert_that(exit_codes).is_equal_to([1, 1] if findings else [0, 0])


def _without_findings(report: dict[str, Any]) -> dict[str, Any]:
    """Drop a report's findings.

    Args:
        report: The report.

    Returns:
        A copy with no ``results``.
    """
    return {**report, "results": []}


@pytest.mark.parametrize("mode", ["fail", "warn"])
@pytest.mark.parametrize("findings", [1, 0])
def test_fixpoint_timeouts_never_fail_the_run(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
    mode: str,
    findings: int,
) -> None:
    """A fixpoint timeout is shown and never written to the baseline or failed.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
        mode: The ``incomplete`` option.
        findings: Findings the report keeps.
    """
    report = _report("fixpoint_timeout")
    if not findings:
        report = _without_findings(report)

    result = _scan(semgrep_plugin, tmp_path, report, options={"incomplete": mode})

    assert_that(result.success).is_equal_to(findings == 0)
    assert_that(result.execution_failed).is_false()
    assert_that(result.issues_count).is_equal_to(findings)
    assert_that(incomplete_reason(result)).is_none()
    assert_that(tool_diagnostics(result.metadata)).is_equal_to([_FIXPOINT])
    [note] = _notes(result)
    assert_that(note["summary"]).is_equal_to(_FIXPOINT_SUMMARY)
    assert_that(note["message"].splitlines()).is_equal_to(
        [
            "Semgrep cut short the taint analysis of 1 function(s) in 1 file(s); "
            "other rules and functions still ran:",
            "  big.py:1: taint analysis of the function here was cut short "
            "(1 rule, first: taint-demo)",
            "These timeouts depend on machine load. Running Semgrep with fewer "
            "parallel jobs (semgrep:jobs 1 or 2) makes them rare. They do not "
            "fail the run, and acknowledged findings stay suppressed, but "
            "the baseline is not written or pruned from this scan.",
        ],
    )
    assert_that(baseline_incomplete_reason(result)).is_not_none()
    assert_that(has_no_verdict(result)).is_false()
    exit_codes = [
        determine_exit_code(Action.CHECK, [result], findings, findings, detail=d)
        for d in (False, True)
    ]
    assert_that(exit_codes).is_equal_to([1, 1] if findings else [0, 0])


def test_fixpoint_timeouts_are_listed_beside_a_failing_loss(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
) -> None:
    """Another coverage loss still fails; the fixpoint timeout is noted beside it.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
    """
    report = _report("fixpoint_timeout")
    report["errors"] = _report("rule_timeout")["errors"]

    result = _scan(semgrep_plugin, tmp_path, report)

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.issues).is_length(1)
    assert_that(incomplete_reason(result)).is_equal_to(
        "Semgrep could not fully analyse 1 file(s): 1 timeout",
    )
    assert_that(tool_diagnostics(result.metadata)).is_equal_to(
        [_COVERAGE["rule_timeout"][2], _FIXPOINT],
    )
    assert_that([note["summary"] for note in _notes(result)]).is_equal_to(
        [_FIXPOINT_SUMMARY],
    )
    assert_that(snapshot([result], root=tmp_path).entries).is_empty()
    assert_that(
        determine_exit_code(Action.CHECK, [result], 1, 1, detail=True),
    ).is_equal_to(3)
    assert_that(execution_notifications([result])[-1]["locations"]).is_equal_to(
        [
            {
                "physicalLocation": {
                    "artifactLocation": {"uri": "big.py"},
                    "region": {"startLine": 1},
                },
            },
        ],
    )


@pytest.mark.parametrize("mode", ["fail", "warn"])
def test_fixpoint_timeouts_keep_findings_out_of_the_baseline(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
    mode: str,
) -> None:
    """A baseline snapshot acknowledges no finding of a scan with a timeout.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
        mode: The ``incomplete`` option.
    """
    result = _scan(
        semgrep_plugin,
        tmp_path,
        _report("fixpoint_timeout"),
        options={"incomplete": mode},
    )

    assert_that(result.issues).is_length(1)
    assert_that(result.findings_complete).is_false()
    assert_that(snapshot([result], root=tmp_path).entries).is_empty()


@pytest.mark.parametrize(
    "time",
    [[], {"fixpoint_timeouts": {}}, {"fixpoint_timeouts": ["not an entry"]}],
    ids=["time-not-object", "timeouts-not-list", "entry-not-object"],
)
def test_unreadable_fixpoint_timeouts_are_a_note_not_a_failure(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
    time: object,
) -> None:
    """Profiling data lintro cannot read is noted and never fails the run.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
        time: The ``time`` section, malformed.
    """
    report = _without_findings({**_report("fixpoint_timeout"), "time": time})

    result = _scan(semgrep_plugin, tmp_path, report)

    assert_that(result.success).is_true()
    assert_that(result.execution_failed).is_false()
    assert_that(result.parse_failures_count).is_none()
    assert_that(tool_diagnostics(result.metadata)).is_empty()
    assert_that(_notes(result)).is_equal_to(
        [
            {
                "summary": "fixpoint timeouts unreadable",
                "message": "Fixpoint timeouts could not be read from Semgrep's "
                "report (time.fixpoint_timeouts has an unexpected shape); the "
                "baseline is not written or pruned from this scan.",
            },
        ],
    )
    assert_that(baseline_incomplete_reason(result)).is_not_none()
    assert_that(
        determine_exit_code(Action.CHECK, [result], 0, 0, detail=True),
    ).is_equal_to(0)


def test_two_timeouts_in_one_file_read_apart(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
) -> None:
    """Each timeout's line names the function's line and Semgrep's rule count.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
    """
    report = _report("fixpoint_timeout")
    [entry] = report["time"]["fixpoint_timeouts"]
    second = copy.deepcopy(entry)
    second["location"]["start"]["line"] = 40
    second["message"] = (
        "Fixpoint timeout while performing taint analysis at big.py:40:4 "
        "[rules: 3, first: taint-demo]"
    )
    report["time"]["fixpoint_timeouts"] = [entry, second]

    result = _scan(semgrep_plugin, tmp_path, report)

    [note] = _notes(result)
    assert_that(note["summary"]).is_equal_to(
        "2 fixpoint timeout(s) in 1 file(s); taint analysis was cut short there "
        "(try semgrep:jobs=1)",
    )
    assert_that(note["message"].splitlines()[1:3]).is_equal_to(
        [
            "  big.py:1: taint analysis of the function here was cut short "
            "(1 rule, first: taint-demo)",
            "  big.py:40: taint analysis of the function here was cut short "
            "(3 rules, first: taint-demo)",
        ],
    )
    assert_that(
        [diagnostic["line"] for diagnostic in tool_diagnostics(result.metadata)],
    ).is_equal_to([1, 40])


def test_fixpoint_line_without_rule_information_repeats_the_message() -> None:
    """A message without ``[rules: …]`` is shown as Semgrep wrote it."""
    text = fixpoint_text({"path": "a.py", "type": "Fixpoint timeout", "message": "x"})

    assert_that(text).is_equal_to("a.py: x")


def test_summary_table_shows_fixpoint_timeouts(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
) -> None:
    """The Notes column counts the timeouts and says what to try.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
    """
    result = _scan(
        semgrep_plugin,
        tmp_path,
        _without_findings(_report("fixpoint_timeout")),
    )
    rows: list[str] = []

    print_summary_table(lambda text: rows.append(text), Action.CHECK, [result])

    table = " ".join(" ".join(rows).replace("|", " ").split())
    assert_that(table).contains("PASS")
    assert_that(table).contains("1 fixpoint timeout(s) in 1 file(s)")
    assert_that(table).contains("(try semgrep:jobs=1)")


def test_reason_counts_files_and_unplaced_parts_apart() -> None:
    """Entries naming no file are counted beside the files."""
    timeout = _report("rule_timeout")["errors"][0]
    partial = _report("partial_parsing")["errors"][0]
    unplaced = {key: value for key, value in timeout.items() if key != "path"}
    entries = [timeout, copy.deepcopy(timeout), partial, unplaced]

    reason = coverage_reason([parse_semgrep_error(entry) for entry in entries])

    assert_that(reason).is_equal_to(
        "Semgrep could not fully analyse 2 file(s) and 1 other part(s): "
        "3 timeout, 1 partial parse",
    )


def test_per_file_lines_are_capped() -> None:
    """A long list of losses is cut, pointing at the JSON for the rest."""
    entry = _report("rule_timeout")["errors"][0]
    losses = [
        parse_semgrep_error({**entry, "path": f"f{index}.py"}) for index in range(25)
    ]

    lines = coverage_lines(losses)

    assert_that(lines).is_length(21)
    assert_that(lines[0]).starts_with("  f0.py: Timeout [rule slow-rule]")
    assert_that(lines[-1]).is_equal_to(
        "  ... and 5 more; the JSON output lists every one",
    )


def test_summary_table_and_json_carry_the_reason(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
) -> None:
    """The Notes column and the JSON fields say why the scan is incomplete.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
    """
    result = _scan(semgrep_plugin, tmp_path, _report("partial_parsing"))
    rows: list[str] = []

    print_summary_table(lambda text: rows.append(text), Action.CHECK, [result])
    data = serialize_tool_result(result, action=Action.CHECK)

    table = "\n".join(rows)
    assert_that(table).contains("FAIL")
    assert_that(table).contains(
        "incomplete: Semgrep could not fully analyse 1 file(s): 1 partial parse",
    )
    assert_that(data).contains_entry(
        {"incomplete": True},
        {
            "incomplete_reason": "Semgrep could not fully analyse 1 file(s): "
            "1 partial parse",
        },
    )
    assert_that(data["diagnostics"]).is_equal_to(
        [_COVERAGE["partial_parsing"][2]],
    )
    assert_that(data["issues"]).is_length(1)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("warn", "warn"), ("FAIL", "fail"), (" Warn ", "warn")],
)
def test_incomplete_option_is_normalized(
    semgrep_plugin: SemgrepPlugin,
    value: str,
    expected: str,
) -> None:
    """The option accepts fail or warn in any case.

    Args:
        semgrep_plugin: Plugin under test.
        value: What the user set.
        expected: The stored value.
    """
    semgrep_plugin.set_options(incomplete=value)

    assert_that(semgrep_plugin.options["incomplete"]).is_equal_to(expected)


@pytest.mark.parametrize("value", ["ignore", "", 1, True])
def test_incomplete_option_rejects_other_values(
    semgrep_plugin: SemgrepPlugin,
    value: object,
) -> None:
    """Only fail and warn are accepted.

    Args:
        semgrep_plugin: Plugin under test.
        value: An invalid setting.
    """
    assert_that(semgrep_plugin.set_options).raises(ValueError).when_called_with(
        incomplete=value,
    ).is_equal_to("semgrep option incomplete must be one of: fail, warn")


def test_markdown_lists_each_diagnostic_under_the_reason(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
) -> None:
    """The Markdown report names each part Semgrep could not analyse.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
    """
    result = _scan(semgrep_plugin, tmp_path, _report("rule_timeout"))

    report = render_markdown_report([result], Action.CHECK)

    assert_that(report).contains(
        "**semgrep could not complete its check; findings are incomplete.** "
        "Reason: Semgrep could not fully analyse 1 file(s): 1 timeout\n\n"
        "- big.py: Timeout [rule slow-rule]: Timeout when running slow-rule on "
        "big.py\n",
    )


def test_markdown_caps_the_diagnostics_like_the_console(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
) -> None:
    """Markdown lists as many diagnostics as the console; JSON keeps all.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
    """
    report = _report("rule_timeout")
    entry = report["errors"][0]
    report["errors"] = [{**entry, "path": f"f{index}.py"} for index in range(301)]

    result = _scan(semgrep_plugin, tmp_path, report)

    bullets = [
        line
        for line in render_markdown_report([result], Action.CHECK).splitlines()
        if line.startswith("- ")
    ]
    assert_that(bullets).is_length(DIAGNOSTIC_LINE_LIMIT + 1)
    assert_that(bullets[-1]).is_equal_to(
        f"- ... and {301 - DIAGNOSTIC_LINE_LIMIT} more; the JSON output lists "
        "every one",
    )
    assert_that((result.output or "").splitlines()[1:]).is_equal_to(
        [f"  {line[2:]}" for line in bullets],
    )
    assert_that(tool_diagnostics(result.metadata)).is_length(301)


@pytest.mark.parametrize(
    ("mode", "level"),
    [("fail", "error"), ("warn", "warning")],
)
def test_sarif_locates_each_diagnostic(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
    mode: str,
    level: str,
) -> None:
    """SARIF records each diagnostic on the invocation, at its file.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
        mode: The ``incomplete`` option.
        level: The notification level that mode gives.
    """
    result = _scan(
        semgrep_plugin,
        tmp_path,
        _report("rule_timeout"),
        options={"incomplete": mode},
    )

    notifications = execution_notifications([result])

    assert_that(notifications[-1]).is_equal_to(
        {
            "level": level,
            "message": {
                "text": "Timeout: Timeout when running slow-rule on big.py",
            },
            "properties": {"tool": "semgrep", "rule_id": "slow-rule"},
            "locations": [
                {"physicalLocation": {"artifactLocation": {"uri": "big.py"}}},
            ],
        },
    )
    assert_that(notifications).is_length(2 if mode == "fail" else 1)


def _batched_scan(
    plugin: SemgrepPlugin,
    tmp_path: Path,
    answers: list[dict[str, Any] | None],
    *,
    options: dict[str, object] | None = None,
) -> ToolResult:
    """Run the real plugin over one file per batch, doubling Semgrep.

    Args:
        plugin: Plugin with the version check bypassed.
        tmp_path: Scan root.
        answers: One report per batch, in order; None times that batch out.
        options: Runtime options, such as ``incomplete``.

    Returns:
        The plugin's result.
    """
    for index in range(len(answers)):
        (tmp_path / f"f{index}.py").write_text("x = 1\n", encoding="utf-8")
    replies = iter(answers)

    def reply(**_kwargs: object) -> SubprocessResult:
        answer = next(replies)
        if answer is None:
            raise subprocess.TimeoutExpired(cmd="semgrep", timeout=1)
        raw = json.dumps(answer)
        return SubprocessResult(0, raw, "", raw)

    prefix = plugin._build_check_command(files=[], cwd=str(tmp_path))
    budget = argv_cost(prefix) + argv_cost(["./f0.py"])
    with (
        patch(
            "lintro.tools.core.argv_batching.argv_byte_budget",
            return_value=budget,
        ),
        patch.object(plugin, "_run_subprocess_result", side_effect=reply),
    ):
        return plugin.check([str(tmp_path)], options or {})


def _clean_report(**extra: object) -> dict[str, Any]:
    """Build a report with nothing to tell.

    Args:
        **extra: Top-level fields that replace the defaults.

    Returns:
        A Semgrep JSON report.
    """
    return {"results": [], "errors": [], "paths": {"scanned": []}, **extra}


def test_loss_in_a_later_batch_fails_the_merged_scan(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
) -> None:
    """A batched scan reports the coverage loss of any of its batches.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
    """
    result = _batched_scan(
        semgrep_plugin,
        tmp_path,
        [_report("partial_parsing"), _report("rule_timeout")],
    )

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.issues_count).is_equal_to(2)
    assert_that(result.output).starts_with(
        "Semgrep could not fully analyse 2 file(s): 1 partial parse, 1 timeout",
    )


@pytest.mark.parametrize("mode", ["fail", "warn"])
def test_batch_timeout_still_names_the_loss_of_finished_batches(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
    mode: str,
) -> None:
    """A scan stopped on its deadline keeps what finished batches reported.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
        mode: The ``incomplete`` option.
    """
    result = _batched_scan(
        semgrep_plugin,
        tmp_path,
        [_report("partial_parsing"), None],
        options={"incomplete": mode},
    )

    reason = "Semgrep could not fully analyse 1 file(s): 1 partial parse"
    assert_that(result.timed_out).is_true()
    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.findings_complete).is_false()
    assert_that(tool_diagnostics(result.metadata)).is_length(1)
    if mode == "fail":
        assert_that(result.failure_besides_timeout).is_equal_to(reason)
        assert_that(incomplete_note(result)).contains(reason)
    else:
        assert_that(result.failure_besides_timeout).is_none()
        assert_that([note["message"] for note in _notes(result)][0]).starts_with(
            reason,
        )


def test_malformed_profiling_block_in_one_batch_stays_visible(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
) -> None:
    """Merging batches does not hide a profiling block lintro cannot read.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
    """
    result = _batched_scan(
        semgrep_plugin,
        tmp_path,
        [_clean_report(time={}), _clean_report(time="not-a-block")],
    )

    assert_that(result.success).is_true()
    assert_that(result.findings_complete).is_false()
    assert_that([note["summary"] for note in _notes(result)]).is_equal_to(
        ["fixpoint timeouts unreadable"],
    )


@pytest.mark.parametrize("mode", ["fail", "warn"])
def test_rule_url_secrets_stay_out_of_coverage_reports(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
    mode: str,
) -> None:
    """A private rule URL Semgrep echoes in an entry is never written out.

    The URL sits where the message is cut, so scrubbing after truncation
    would miss it.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
        mode: The ``incomplete`` option.
    """
    user = "dummy" + "user"
    password = "-".join(["not", "a", "real", "pass"])
    signature = "sig" + "=" + "abc" + "123"
    url = f"https://{user}:{password}@rules.example.test/private/r.yml?{signature}"
    report = _clean_report(
        errors=[
            {
                "type": "Syntax error",
                "level": "warn",
                "message": f"{'x' * 165} {url}",
                "path": url,
                "rule_id": url,
            },
        ],
    )

    result = _scan(
        semgrep_plugin,
        tmp_path,
        report,
        options={"config": url, "incomplete": mode},
    )

    serialized = serialize_tool_result(result, action=Action.CHECK)
    written = json.dumps(serialized) + (result.output or "")
    assert_that(written).contains("rules.example.test")
    for secret in (user, password, signature, "/private/"):
        assert_that(written).does_not_contain(secret)


@pytest.mark.parametrize(
    "malformed",
    ["not-a-block", [], {"fixpoint_timeouts": {}}],
    ids=["time-not-object", "time-empty-list", "timeouts-not-list"],
)
@pytest.mark.parametrize("position", [0, 1], ids=["malformed-first", "malformed-last"])
def test_merging_keeps_readable_timeouts_beside_an_unreadable_block(
    malformed: object,
    position: int,
) -> None:
    """One batch's bad profiling block loses no other batch's timeouts.

    Args:
        malformed: The bad batch's ``time``.
        position: Where the bad batch sits.
    """
    reports = [_report("fixpoint_timeout")]
    reports.insert(position, _clean_report(time=malformed))

    fixpoints = read_fixpoint_timeouts(merge_reports(reports))

    assert_that([entry.path for entry in fixpoints.entries]).is_equal_to(["big.py"])
    assert_that(fixpoints.unreadable).is_true()


@pytest.mark.parametrize(
    ("level", "fatal"),
    [
        (None, True),
        ("", True),
        ("  ", True),
        ("fatal", True),
        ("error", True),
        ("warn", False),
        ("info", False),
    ],
)
def test_batches_and_results_agree_on_which_levels_are_fatal(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
    level: str | None,
    fatal: bool,
) -> None:
    """A batch fails for exactly the entries the result reads as errors.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
        level: The entry's ``level``.
        fatal: Whether it fails the batch.
    """
    entry = {"type": "Syntax error", "level": level, "message": "m", "path": "a.py"}

    result = _batched_scan(
        semgrep_plugin,
        tmp_path,
        [_clean_report(errors=[entry]), _clean_report()],
        options={"incomplete": "warn"},
    )

    assert_that("error-level error(s)" in (result.output or "")).is_equal_to(fatal)
    assert_that(result.execution_failed).is_equal_to(fatal)


def test_shown_fields_are_one_printable_line_without_rule_urls() -> None:
    """Type, path, rule id and message carry no control text or secrets."""
    secret = "sig" + "=" + "abc" + "123"
    url = f"https://rules.example.test/private/r.yml?{secret}"
    # An escape sequence inside the URL must not defeat the scrubber.
    split = url.replace("private", "pri\x1b[31mvate")

    entry = parse_semgrep_error(
        {
            "type": [f"Odd\ntype {split}"],
            "level": "warn",
            "message": f"first\nsecond\x07 {split}",
            "path": f"a\nb\x1b[2J.py {split}",
            "rule_id": f"rule\r\x00id {split}",
        },
        remote_urls=(url,),
    )

    shown = [entry.type, entry.path, entry.rule_id, entry.message]
    assert_that([text.split(" https://")[0] for text in shown if text]).is_equal_to(
        ["Odd type", "a b.py", "rule id", "first second"],
    )
    for text in shown:
        assert_that(str(text).isprintable()).is_true()
        assert_that(str(text)).does_not_contain(secret)


def test_sarif_encodes_diagnostic_paths_as_uri_references(
    semgrep_plugin: SemgrepPlugin,
    tmp_path: Path,
) -> None:
    """A ``#``, ``%`` or space in a file name stays part of the path.

    Args:
        semgrep_plugin: Plugin under test.
        tmp_path: Scan root.
    """
    report = _clean_report(
        errors=[
            {
                "type": "Syntax error",
                "level": "warn",
                "message": "bad",
                "path": "src dir/a#b 100%.py",
            },
        ],
    )

    notifications = execution_notifications(
        [_scan(semgrep_plugin, tmp_path, report)],
    )

    uris = [
        location["physicalLocation"]["artifactLocation"]["uri"]
        for notification in notifications
        for location in notification.get("locations", [])
    ]
    assert_that(uris).is_equal_to(["src%20dir/a%23b%20100%25.py"])
