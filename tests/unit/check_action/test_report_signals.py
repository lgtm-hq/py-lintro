"""Report signals beside findings that the check action must surface (#3898)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

from actions.check import check
from lintro.models.core.tool_result import ToolResult
from lintro.utils.result_reason import incomplete_reason
from tests.unit.review_action.harness import (
    REPO_ROOT,
    ActionRun,
    Sandbox,
    run_action,
)

_FIXPOINT_REPORT = REPO_ROOT / "tests/unit/tools/semgrep/fixtures/fixpoint_timeout.json"


def _tool(name: str = "semgrep", **fields: Any) -> dict[str, Any]:
    return {"tool": name, "status": "ok", "issues_count": 0, **fields}


def _render(*results: dict[str, Any], **report: Any) -> str:
    outcome = check.Outcome(code=0, report={"results": list(results), **report})
    return check.render(outcome, "check", "image", "a" * 40)


def _section(body: str, title: str) -> list[str]:
    """Return the list lines of one section of a body.

    Args:
        body: Rendered Markdown.
        title: Section title.

    Returns:
        Its lines, or none when the section is absent.
    """
    text = body.partition(f"**{title}**\n\n")[2].partition("\n\n")[0]
    return text.splitlines()


def _stopped(log: str) -> str:
    """Return what a step printed while workflow commands were stopped.

    Args:
        log: Step output.

    Returns:
        The text between the stop and resume lines.
    """
    token = re.findall(r"^::stop-commands::([0-9a-f]{64})", log, re.M)[0]
    return log.split(f"::stop-commands::{token}")[1].split(f"::{token}::")[0]


@pytest.mark.parametrize(
    ("findings", "verdict", "code"),
    [(True, "findings", 1), (False, "pass", 0)],
)
def test_semgrep_fixpoint_timeout_reaches_the_result(
    box: Sandbox,
    findings: bool,
    verdict: str,
    code: int,
) -> None:
    """Real lintro reports a taint timeout; it shows and the verdict is unchanged."""
    report = json.loads(_FIXPOINT_REPORT.read_text(encoding="utf-8"))
    if not findings:
        report["results"] = []
    (box.root / "semgrep.json").write_text(json.dumps(report), encoding="utf-8")
    semgrep = box.root / "bin" / "semgrep"
    semgrep.write_text(
        "#!/bin/sh\n"
        'case "$*" in *--version*) echo 1.999.0 ;; '
        f'*) cat "{box.root / "semgrep.json"}" ;; esac\n',
        encoding="utf-8",
    )
    semgrep.chmod(0o755)
    (box.workspace / "big.py").write_text("x = 1\n", encoding="utf-8")

    run = run_action(
        box,
        {"runtime": "bare", "tools": "semgrep", "paths": "big.py"},
        action=box.action_repo / "actions" / "check",
    )

    assert_that(run.outputs["verdict"]).is_equal_to(verdict)
    assert_that(run.outputs["exit-code"]).is_equal_to(str(code))
    assert_that(run.returncodes).is_equal_to({"comment": 0, "run": code})
    body = Path(run.outputs["comment-body-path"]).read_text(encoding="utf-8")
    for text in (run.summary, body):
        assert_that(text).contains(
            "**Notes**",
            "- `semgrep`: `1 fixpoint timeout(s) in 1 file(s); taint analysis",
            "- `semgrep`: `big.py:1` `Fixpoint timeout` `Fixpoint timeout while",
        )
        assert_that(text).does_not_contain("Skipped or incomplete")
    assert_that(_stopped(run.log)).contains(
        "semgrep: note: Semgrep cut short the taint analysis of 1 function(s)",
        "These timeouts depend on machine load.",
        "semgrep: big.py:1: Fixpoint timeout: Fixpoint timeout while performing",
    )


@pytest.mark.parametrize(
    "status",
    ["ok", "failed", "skipped", "unavailable", "not_run"],
)
def test_notes_show_once_per_tool_in_every_status(status: str) -> None:
    """The summary shows, else the message; a repeat does not."""
    notes = [
        {"summary": "lagging version", "message": "full text"},
        {"summary": " ", "message": "no summary here"},
        {"summary": "lagging version", "message": "other text"},
    ]
    result = _tool("ruff", status=status, metadata={"notes": notes})
    body = _render(result, result, _tool("mypy", metadata={"notes": notes[:1]}))
    assert_that(_section(body, "Notes")).is_equal_to(
        [
            "- `ruff`: `lagging version`",
            "- `ruff`: `no summary here`",
            "- `mypy`: `lagging version`",
        ],
    )


def test_diagnostics_show_without_findings_or_notes() -> None:
    """A warning-only scan names each part, with paths read from the workspace."""
    diagnostics = [
        "text",
        {"type": "Timeout"},
        {
            "path": "/code/clean/a.py",
            "line": 7,
            "rule_id": "slow-rule",
            "type": "Timeout",
            "message": "timed out on one file",
        },
        {"line": 2, "path": 5, "message": "no path"},
        {"line": True, "type": "Config", "message": "no location"},
    ]
    body = _render(_tool(diagnostics=diagnostics))
    assert_that(_section(body, "Notes")).is_equal_to(
        [
            "- `semgrep`: `clean/a.py:7` `Timeout` `slow-rule` `timed out on one file`",
            "- `semgrep`: `line 2` `no path`",
            "- `semgrep`: `Config` `no location`",
        ],
    )


def test_baselined_and_overdue_suppressions_are_counted() -> None:
    """Hidden findings and suppressions to review stay apart from findings."""
    statuses = ["expired", "stale", "stale", "active", None]
    suppressions = ["text", *({"status": status} for status in statuses)]
    body = _render(
        _tool("ruff", baselined_count=3),
        _tool("mypy", baselined_count=True),
        _tool("osv_scanner", metadata={"suppressions": suppressions}),
        summary={"total_baselined": 4},
    )
    assert_that(_section(body, "Baseline and suppressions")).is_equal_to(
        [
            "- `4` baselined finding(s) in total",
            "- `ruff`: `3` baselined finding(s)",
            "- `osv_scanner`: `1` expired, `2` stale suppression(s)",
        ],
    )
    assert_that(body).does_not_contain("findings</summary>")
    unstated = _render(_tool("ruff", baselined_count=3), summary="text")
    assert_that(unstated).contains("- `3` baselined finding(s) in total")


def test_config_and_timeout_budget_warnings_are_shown() -> None:
    """A budget warning is named as one, not as a timeout."""
    config = {
        "code": "unknown_tool",
        "location": "tools",
        "message": "unknown tool 'ruf'",
        "suggestion": "ruff",
    }
    body = _render(
        _tool("ruff"),
        diagnostics=["text", {"code": "x"}, config],
        summary={"timeout_budget_warnings": [None, {"message": "ruff took 9s"}]},
    )
    assert_that(_section(body, "Warnings")).is_equal_to(
        [
            "- Config `unknown_tool` at `tools`: `unknown tool 'ruf'`"
            " Suggestion: `ruff`",
            "- Timeout budget warning: `ruff took 9s`",
        ],
    )
    assert_that(body).does_not_contain("Skipped or incomplete")


@pytest.mark.parametrize(
    ("fields", "cell"),
    [
        ({"status": "skipped"}, "-"),
        ({"status": "unavailable"}, "-"),
        ({"status": "failed"}, "ERROR"),
        ({"status": "failed", "issues_count": 2}, "2"),
        ({"status": "failed", "issues_count": 2, "execution_failed": True}, "ERROR"),
        ({"status": "failed", "issues_count": 2, "incomplete": True}, "ERROR"),
        ({"incomplete": True, "residual_unknown": True}, "unknown"),
        ({}, "0"),
    ],
)
def test_issue_cell_does_not_fake_a_count(
    fields: dict[str, Any],
    cell: str,
) -> None:
    """A tool that did not run or cannot be counted shows no plain number."""
    result = _tool("ruff", **fields)
    status = result["status"]
    assert_that(_render(result)).contains(f"| `ruff` | `{status}` | `{cell}` |")


@pytest.mark.parametrize(
    ("fields", "reasons"),
    [
        (
            {"incomplete_reason": "timed out", "timed_out": True},
            "`timed out`",
        ),
        (
            {"incomplete_reason": "boom", "timed_out": True, "execution_failed": True},
            "`boom`; `timed out`; `tool failed`",
        ),
        (
            {"skip_reason": "old", "parse_failures_count": 2, "residual_unknown": True},
            "`old`; `2 part(s) of the output could not be parsed`;"
            " `remaining issues unknown`",
        ),
        ({"incomplete": True}, "`incomplete`"),
    ],
)
def test_every_distinct_reason_is_kept(
    fields: dict[str, Any],
    reasons: str,
) -> None:
    """A second signal is not dropped, and the same one is not said twice."""
    body = _render(_tool("ruff", **fields))
    assert_that(_section(body, "Skipped or incomplete")).is_equal_to(
        [f"- `ruff`: {reasons}"],
    )


@pytest.mark.parametrize("last", ["ok", "not_run"])
def test_tools_past_the_table_are_disclosed(last: str) -> None:
    """The count of unlisted tools shows, and all of them say whether any ran."""
    idle = [_tool(f"t{index}", status="not_run") for index in range(101)]
    note = {"notes": [{"summary": "late note", "message": "m"}]}
    body = _render(*idle, _tool("last", status=last, metadata=note))
    assert_that(body).contains("… and 2 more tool(s) not listed.", "`late note`")
    assert_that("No tool checked any file." in body).is_equal_to(last == "not_run")


def test_omitted_entries_are_counted() -> None:
    """Per tool and in all, a cut list says how much it left out."""
    notes = [{"summary": f"note {index}", "message": "m"} for index in range(13)]
    body = _render(_tool("ruff", metadata={"notes": notes}))
    assert_that(_section(body, "Notes")).is_length(11).contains(
        "- `ruff`: … and 3 more",
    )
    long = [{"message": f"{index} {'x' * 400}"} for index in range(13)]
    tools = [_tool(f"t{index}", diagnostics=long) for index in range(20)]
    lines = _section(_render(*tools), "Notes")
    shown = len(lines) - 1
    # Each tool stands for 13 entries: 10 lines and one notice for 3.
    hidden = 20 * 13 - shown - 2 * (shown // 11)
    assert_that(lines[-1]).is_equal_to(f"- … and {hidden} more")


def _fake_lintro(box: Sandbox, report: str, code: int) -> None:
    (box.root / "report.json").write_text(report, encoding="utf-8")
    lintro = box.root / "bin" / "lintro"
    lintro.unlink()
    lintro.write_text(
        "#!/bin/sh\n"
        'for arg in "$@"; do case "$arg" in --output=*)'
        f' cp "{box.root / "report.json"}" "${{arg#--output=}}" ;; esac; done\n'
        f"exit {code}\n",
        encoding="utf-8",
    )
    lintro.chmod(0o755)


def _run(box: Sandbox, mode: str) -> ActionRun:
    (box.workspace / "a.py").write_text("x = 1\n", encoding="utf-8")
    return run_action(
        box,
        {"mode": mode, "runtime": "bare", "paths": "a.py"},
        action=box.action_repo / "actions" / "check",
    )


_SIGNALS: dict[str, Any] = {
    "result": {
        "metadata": {
            "notes": [{"summary": "a note", "message": "::error::from-note"}],
            "suppressions": [{"status": "stale"}],
        },
        "diagnostics": [{"type": "Timeout", "message": "::error::from-diagnostic"}],
        "baselined_count": 2,
        "parse_failures_count": 1,
        "incomplete": True,
        "residual_unknown": True,
    },
    "report": {
        "diagnostics": [{"code": "c", "message": "::error::from-config"}],
        "summary": {
            "total_baselined": 2,
            "timeout_budget_warnings": [{"message": "::error::from-budget"}],
        },
    },
}
_MALFORMED: dict[str, Any] = {
    "result": {
        "metadata": {"notes": {"a": 1}, "suppressions": "x"},
        "diagnostics": [None, "x", {"message": 5}],
        "baselined_count": "2",
        "parse_failures_count": [1],
    },
    "report": {"diagnostics": {"a": 1}, "summary": "x"},
}


@pytest.mark.parametrize("mode", ["check", "format"])
@pytest.mark.parametrize("code", [0, 1, 2, 3])
def test_signals_never_change_the_verdict(box: Sandbox, mode: str, code: int) -> None:
    """Valid or malformed, a signal changes the text but no output of the run."""
    runs = {}
    for name, extra in (("none", {}), ("valid", _SIGNALS), ("bad", _MALFORMED)):
        result = _tool("ruff", **extra.get("result", {}))
        report = json.dumps({"results": [result], **extra.get("report", {})})
        _fake_lintro(box, report, code)
        runs[name] = run = _run(box, mode)
        path = run.outputs["report-path"]
        # Exit 2 rejects the run before the report is offered.
        assert_that(bool(path)).is_equal_to(code != 2)
        if path:
            assert_that(Path(path).read_text(encoding="utf-8")).is_equal_to(report)
        (box.root / "bin" / "lintro").unlink()
        (box.root / "bin" / "lintro").touch()
    for key in ("verdict", "exit-code"):
        assert_that({run.outputs[key] for run in runs.values()}).is_length(1)
    assert_that(runs["valid"].outputs["exit-code"]).is_equal_to(str(code))
    if code != 2:
        assert_that(runs["valid"].summary).contains(
            "**Notes**",
            "**Warnings**",
            "**Baseline and suppressions**",
        )
        stopped = _stopped(runs["valid"].log)
        for source in ("note", "diagnostic", "config", "budget"):
            assert_that(stopped).contains(f"::error::from-{source}")
            assert_that(runs["valid"].log.count(f"::error::from-{source}")).is_equal_to(
                1,
            )


@pytest.mark.parametrize("mode", ["check", "format"])
@pytest.mark.parametrize(
    ("code", "verdict"),
    [(0, "pass"), (1, "findings"), (3, "no-verdict")],
)
def test_counts_too_large_to_add_up_still_publish(
    box: Sandbox,
    mode: str,
    code: int,
    verdict: str,
) -> None:
    """Two readable counts can sum past the digits Python will print."""
    huge = 9 * 10**4299
    counts = {"baselined_count": huge, "parse_failures_count": huge}
    results = [_tool(name, issues_count=huge, **counts) for name in ("ruff", "mypy")]
    _fake_lintro(box, json.dumps({"results": results}), code)

    run = _run(box, mode)

    assert_that(run.returncodes).is_equal_to({"comment": 0, "run": code})
    assert_that(run.outputs["verdict"]).is_equal_to(verdict)
    assert_that(run.outputs["exit-code"]).is_equal_to(str(code))
    assert_that(run.outputs["report-path"]).is_not_empty()
    body = Path(run.outputs["comment-body-path"]).read_text(encoding="utf-8")
    for text in (run.summary, body):
        assert_that(text).contains(
            "- `1000000000+` baselined finding(s) in total",
            "- `ruff`: `1000000000+` baselined finding(s)",
            "| `ruff` | `ok` | `1000000000+` |",
            "`1000000000+ part(s) of the output could not be parsed`",
        )


def test_a_huge_tool_name_does_not_multiply_the_log() -> None:
    """The name before each message is cut, however often it repeats."""
    entries = [{"message": f"m{index}"} for index in range(400)]
    result = _tool("n" * 20_000, metadata={"notes": entries}, diagnostics=entries)
    lines = check.messages({"results": [result]}, "/code")
    assert_that(lines).is_length(800).contains(f"{'n' * 64}: note: m0")
    assert_that(len("\n".join(lines))).is_less_than(70_000)


def test_the_step_log_is_bounded_and_says_what_it_left_out() -> None:
    """Long and numerous messages are cut, and warnings for the run come first."""
    notes = [{"message": f"{index} {'x' * 20_000}"} for index in range(200)]
    lines = check.messages(
        {
            "results": [_tool("ruff", metadata={"notes": notes})],
            "diagnostics": [{"code": "c", "message": "from config"}],
        },
        "/code",
    )
    assert_that(lines[0]).is_equal_to("config: c: from config")
    assert_that(len("\n".join(lines))).is_less_than(510_000)
    assert_that(max(map(len, lines))).is_equal_to(10_001)
    assert_that(lines[-1]).is_equal_to(f"- … and {201 - (len(lines) - 1)} more")


@pytest.mark.parametrize(
    "flag",
    ["timed_out", "execution_failed", "residual_unknown", "incomplete"],
)
@pytest.mark.parametrize("value", ["false", "true", 1, [False]])
def test_only_a_boolean_sets_a_flag(flag: str, value: object) -> None:
    """Text such as ``"false"`` is not taken for a set flag."""
    body = _render(_tool("ruff", **{flag: value}))
    assert_that(body).contains("| `ruff` | `ok` | `0` |")
    assert_that(body).does_not_contain("Skipped or incomplete")


@pytest.mark.parametrize("count", [True, "3", 1.5, -1, None, [2]])
def test_only_a_whole_number_is_shown_as_a_count(count: object) -> None:
    """Another type is not rendered as though it were a number."""
    body = _render(_tool("ruff", issues_count=count))
    assert_that(body).contains("| `ruff` | `ok` | `unknown` |")


@pytest.mark.parametrize("code", [["a"], {"a": 1}, 7, True])
def test_a_config_code_that_is_not_text_is_not_shown(code: object) -> None:
    """No list or mapping is printed as Python would write it."""
    body = _render(diagnostics=[{"code": code, "message": "bad config"}])
    assert_that(_section(body, "Warnings")).is_equal_to(
        ["- Config `-`: `bad config`"],
    )


@pytest.mark.parametrize(
    "results",
    [
        {
            "diagnostics": [
                {"path": "p" * 200, "line": line, "message": "slow"}
                for line in range(1, 14)
            ],
        },
        {
            "metadata": {
                "notes": [{"summary": f"{'s' * 200}{end}"} for end in range(13)],
            },
        },
    ],
    ids=["diagnostics", "notes"],
)
def test_entries_that_look_alike_once_cut_are_all_counted(
    results: dict[str, Any],
) -> None:
    """Shortening for display does not merge different entries unnoticed."""
    lines = _section(_render(_tool("ruff", **results)), "Notes")
    assert_that(lines).is_length(11)
    assert_that(lines[-1]).is_equal_to("- `ruff`: … and 3 more")


def test_an_unrelated_reason_does_not_hide_parse_failures() -> None:
    """Only a reason that counts them stands in for the parse failure count."""
    other = "the config could not be parsed"
    body = _render(_tool("ruff", skip_reason=other, parse_failures_count=2))
    assert_that(_section(body, "Skipped or incomplete")).is_equal_to(
        [f"- `ruff`: `{other}`; `2 part(s) of the output could not be parsed`"],
    )
    said = incomplete_reason(
        ToolResult(name="ruff", success=False, parse_failures_count=2),
    )
    body = _render(_tool("ruff", incomplete_reason=said, parse_failures_count=2))
    assert_that(_section(body, "Skipped or incomplete")).is_equal_to(
        [f"- `ruff`: `{said}`"],
    )
