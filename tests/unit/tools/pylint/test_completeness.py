"""pylint certifies complete findings only for a finished, full run (#3699).

Every case runs the real plugin; only the pylint process is doubled. A
complete run is a clean report, or a report whose messages explain every
finding bit in pylint's exit status. Anything else (a fatal message, status
bit 1 or 32, a signal or crash, a dropped record, no report, an unparsable
report, a traceback, a timeout) leaves the findings incomplete: the run is an
execution failure that keeps what pylint reported but certifies nothing.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404 - only TimeoutExpired is used, no process is spawned
from collections import Counter
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.models.core.tool_result import ToolResult
from lintro.tools.pylint.definition import (
    PYLINT_ANALYSED_METADATA_KEY,
    PylintPlugin,
)
from lintro.utils.execution.exit_codes import has_no_verdict
from lintro.utils.fingerprint_baseline import baseline_incomplete_reason
from tests.unit.tools.pylint.conftest import make_result

_VERSION_PATCH = "lintro.plugins.execution_preparation.verify_tool_version"


#: pylint's message categories, in ``messageTypeCount`` order.
_CATEGORIES: tuple[str, ...] = (
    "fatal",
    "error",
    "warning",
    "refactor",
    "convention",
    "info",
)


def _message(
    message_id: str,
    symbol: str,
    path: str = "pkg/module.py",
) -> dict[str, Any]:
    """Build one json2 message.

    Args:
        message_id: pylint message id; its first letter sets the category.
        symbol: Symbolic message name.
        path: File the message names.

    Returns:
        The message as pylint's json2 reporter prints it.
    """
    category = {
        "F": "fatal",
        "E": "error",
        "W": "warning",
        "R": "refactor",
        "C": "convention",
        "I": "info",
    }[message_id[0]]
    return {
        "type": category,
        "symbol": symbol,
        "message": f"{symbol} reported",
        "messageId": message_id,
        "line": 1,
        "column": 0,
        "path": path,
        "absolutePath": f"/repo/{path}",
    }


def _report(
    *messages: dict[str, Any],
    counts: dict[str, int] | None = None,
    score: float | None = 5.0,
) -> str:
    """Render a json2 report.

    Args:
        *messages: Messages the report carries.
        counts: pylint's own per-category counts, when they should differ
            from the messages.
        score: pylint's score, or None for a report without one.

    Returns:
        Raw pylint stdout.
    """
    carried = Counter(str(message.get("type")) for message in messages)
    statistics: dict[str, Any] = {
        "messageTypeCount": (
            {category: carried[category] for category in _CATEGORIES}
            if counts is None
            else counts
        ),
        "score": score,
    }
    return json.dumps({"messages": list(messages), "statistics": statistics})


_UNUSED_IMPORT = _message("W0611", "unused-import")
_DUPLICATE = _message("R0801", "duplicate-code")
_DOCSTRING = _message("C0114", "missing-module-docstring")
_SYNTAX = _message("E0001", "syntax-error", path="pkg/broken.py")
_MISSING = _message("F0001", "fatal", path="pkg/gone.py")
_UNREADABLE = _message("F0010", "parse-error", path="pkg/locked.py")
_CRASHED = _message("F0002", "fatal-checker-error")


def _check(
    plugin: PylintPlugin,
    project: Path,
    *,
    returncode: int,
    stdout: str,
    stderr: str = "",
) -> ToolResult:
    """Run the plugin against one canned pylint process.

    Args:
        plugin: Plugin under test.
        project: Project root carrying pylint configuration.
        returncode: pylint's exit status.
        stdout: pylint's standard output.
        stderr: pylint's standard error.

    Returns:
        The plugin's result.
    """
    with (
        patch(_VERSION_PATCH, return_value=None),
        patch.object(
            plugin,
            "_run_subprocess_result",
            return_value=make_result(
                returncode=returncode,
                stdout=stdout,
                stderr=stderr,
            ),
        ),
    ):
        return plugin.check([str(project)], {})


def test_clean_report_certifies_complete_findings(
    pylint_plugin: PylintPlugin,
    configured_project: Path,
    clean_report: str,
) -> None:
    """A clean, finished run is a complete verdict over every handed file.

    Args:
        pylint_plugin: Plugin under test.
        configured_project: Project root carrying pylint configuration.
        clean_report: json2 output with no messages.
    """
    result = _check(
        pylint_plugin,
        configured_project,
        returncode=0,
        stdout=clean_report,
    )

    assert_that(result.success).is_true()
    assert_that(result.findings_complete).is_true()
    assert_that(result.inspected_files).is_true()
    assert_that(baseline_incomplete_reason(result)).is_none()
    assert_that(pylint_plugin.incremental_checked).is_not_empty()


@pytest.mark.parametrize(
    ("returncode", "messages"),
    [
        (8, [_DUPLICATE]),
        (20, [_UNUSED_IMPORT, _DOCSTRING]),
        (0, [_UNUSED_IMPORT]),
        (22, [_SYNTAX, _UNUSED_IMPORT, _DOCSTRING]),
    ],
    ids=[
        "refactor-bit",
        "warning-and-convention-bits",
        "native-pass-with-findings",
        "syntax-error-with-other-findings",
    ],
)
def test_findings_that_explain_the_status_are_complete(
    pylint_plugin: PylintPlugin,
    configured_project: Path,
    returncode: int,
    messages: list[dict[str, Any]],
) -> None:
    """Findings with a normal exit fail the check but certify completeness.

    A zero status beside findings is pylint's own pass (``exit-zero``, or a
    met ``fail-under``); the findings still fail lintro's check.

    Args:
        pylint_plugin: Plugin under test.
        configured_project: Project root carrying pylint configuration.
        returncode: Status whose finding bits the messages explain.
        messages: Messages the report carries.
    """
    result = _check(
        pylint_plugin,
        configured_project,
        returncode=returncode,
        stdout=_report(*messages),
    )

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_false()
    assert_that(result.issues_count).is_equal_to(len(messages))
    assert_that(result.findings_complete).is_true()
    assert_that(result.metadata).contains_key(PYLINT_ANALYSED_METADATA_KEY)
    assert_that(result.cwd).is_equal_to(str(configured_project))
    assert_that(baseline_incomplete_reason(result)).is_none()


@pytest.mark.parametrize(
    ("returncode", "stdout", "stderr", "named"),
    [
        (1, _report(_MISSING), "", "F0001"),
        (5, _report(_UNREADABLE, _UNUSED_IMPORT), "", "F0010"),
        (9, _report(_CRASHED, _DUPLICATE), "", "F0002"),
        (0, _report(_MISSING, _UNUSED_IMPORT), "", "F0001"),
        (0, _report(counts={"fatal": 1}), "", "counted 1 fatal"),
        (17, _report(_DOCSTRING), "", "status 17"),
        (32, _report(_UNUSED_IMPORT), "", "usage error"),
        (6, _report(_UNUSED_IMPORT), "", "error message(s) the report"),
        (-11, _report(_UNUSED_IMPORT), "", "signal 11"),
        (70, _report(_UNUSED_IMPORT), "", "not a pylint status"),
        (
            0,
            _report(),
            "Traceback (most recent call last):\nRuntimeError: checker died",
            "traceback",
        ),
    ],
    ids=[
        "fatal-missing-file",
        "fatal-unreadable-file",
        "fatal-checker-crash",
        "fatal-under-exit-zero",
        "fatal-count-without-message",
        "fatal-bit-without-message",
        "usage-error-bit",
        "finding-bit-without-message",
        "killed-by-signal",
        "crash-status",
        "traceback-on-stderr",
    ],
)
def test_partial_or_failed_run_is_incomplete(
    pylint_plugin: PylintPlugin,
    configured_project: Path,
    returncode: int,
    stdout: str,
    stderr: str,
    named: str,
) -> None:
    """A run pylint did not finish over every file certifies nothing.

    Args:
        pylint_plugin: Plugin under test.
        configured_project: Project root carrying pylint configuration.
        returncode: pylint's exit status.
        stdout: The json2 report pylint printed.
        stderr: What pylint printed to standard error.
        named: Text the failure output names.
    """
    reported = len(json.loads(stdout)["messages"])

    result = _check(
        pylint_plugin,
        configured_project,
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.findings_complete).is_false()
    assert_that(result.inspected_files).is_none()
    # What pylint did report stays visible; nothing is invented.
    assert_that(result.issues_count).is_equal_to(reported)
    assert_that(result.output).is_not_none().contains(named)
    assert_that(result.metadata).does_not_contain_key(PYLINT_ANALYSED_METADATA_KEY)
    assert_that(baseline_incomplete_reason(result)).is_equal_to(
        "tool execution failed",
    )
    assert_that(pylint_plugin.incremental_checked).is_empty()


def test_dropped_record_is_an_incomplete_parse_failure(
    pylint_plugin: PylintPlugin,
    configured_project: Path,
) -> None:
    """A message lintro had to drop is a lost finding, so nothing is certified.

    Args:
        pylint_plugin: Plugin under test.
        configured_project: Project root carrying pylint configuration.
    """
    pathless = {
        key: value
        for key, value in _DUPLICATE.items()
        if key not in {"path", "absolutePath"}
    }

    result = _check(
        pylint_plugin,
        configured_project,
        returncode=12,
        stdout=_report(_UNUSED_IMPORT, pathless),
    )

    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.parse_failures_count).is_equal_to(1)
    assert_that(result.execution_failed).is_true()
    assert_that(result.findings_complete).is_false()
    assert_that(result.output).is_not_none().contains("could not be fully parsed")


@pytest.mark.parametrize(
    ("returncode", "stdout", "stderr"),
    [
        (0, "", ""),
        (1, "", "Traceback (most recent call last):\nKeyError: 'x'"),
        (32, "", "pylint: error: Unrecognized option found: bogus"),
        (1, '{"messages": [{"messageId": "R0801"', ""),
    ],
    ids=["no-report", "crash-without-report", "usage-error", "truncated-report"],
)
def test_missing_or_unparsable_report_is_incomplete(
    pylint_plugin: PylintPlugin,
    configured_project: Path,
    returncode: int,
    stdout: str,
    stderr: str,
) -> None:
    """The json2 reporter prints on every finished run; no report proves nothing.

    Args:
        pylint_plugin: Plugin under test.
        configured_project: Project root carrying pylint configuration.
        returncode: pylint's exit status.
        stdout: What pylint printed instead of a report.
        stderr: What pylint printed to standard error.
    """
    result = _check(
        pylint_plugin,
        configured_project,
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.findings_complete).is_false()
    assert_that(result.issues).is_empty()
    assert_that(baseline_incomplete_reason(result)).is_not_none()
    assert_that(pylint_plugin.incremental_checked).is_empty()


def test_timeout_is_incomplete_control(
    pylint_plugin: PylintPlugin,
    configured_project: Path,
) -> None:
    """Control: a timed-out run was already incomplete before #3699.

    Args:
        pylint_plugin: Plugin under test.
        configured_project: Project root carrying pylint configuration.
    """
    with (
        patch(_VERSION_PATCH, return_value=None),
        patch.object(
            pylint_plugin,
            "_run_subprocess_result",
            side_effect=subprocess.TimeoutExpired(cmd="pylint", timeout=1),
        ),
    ):
        result = pylint_plugin.check([str(configured_project)], {})

    assert_that(result.timed_out).is_true()
    assert_that(result.findings_complete).is_false()
    assert_that(baseline_incomplete_reason(result)).is_equal_to("execution timed out")


_LOCALLY_DISABLED = _message("I0011", "locally-disabled")


@pytest.mark.parametrize(
    ("returncode", "messages", "counts"),
    [
        (0, [], {"warning": 1}),
        (4, [_UNUSED_IMPORT], {"warning": 2}),
        (8, [_DUPLICATE], {"refactor": 1, "info": 1}),
    ],
    ids=["count-without-message", "count-above-messages", "info-count-short"],
)
def test_report_short_of_its_own_counts_is_incomplete(
    pylint_plugin: PylintPlugin,
    configured_project: Path,
    returncode: int,
    messages: list[dict[str, Any]],
    counts: dict[str, int],
) -> None:
    """A report carrying fewer messages than pylint counted has lost findings.

    This holds even at exit 0, and even when a carried message explains the
    exit bit.

    Args:
        pylint_plugin: Plugin under test.
        configured_project: Project root carrying pylint configuration.
        returncode: pylint's exit status.
        messages: Messages the report carries.
        counts: pylint's own per-category counts.
    """
    result = _check(
        pylint_plugin,
        configured_project,
        returncode=returncode,
        stdout=_report(*messages, counts=counts),
    )

    assert_that(result.issues_count).is_equal_to(len(messages))
    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.findings_complete).is_false()
    assert_that(result.output).is_not_none().contains("pylint counted")
    assert_that(result.metadata).does_not_contain_key(PYLINT_ANALYSED_METADATA_KEY)
    assert_that(pylint_plugin.incremental_checked).is_empty()


def test_native_fail_on_gate_with_reported_info_message_is_complete(
    pylint_plugin: PylintPlugin,
    configured_project: Path,
) -> None:
    """``fail-on=locally-disabled`` exits 1 beside a full report: a lint failure.

    Args:
        pylint_plugin: Plugin under test.
        configured_project: Project root carrying pylint configuration.
    """
    result = _check(
        pylint_plugin,
        configured_project,
        returncode=1,
        stdout=_report(_LOCALLY_DISABLED, score=10.0),
    )

    assert_that([issue.get_code() for issue in result.issues]).is_equal_to(["I0011"])
    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_false()
    assert_that(result.findings_complete).is_true()
    assert_that(has_no_verdict(result)).is_false()
    assert_that(baseline_incomplete_reason(result)).is_none()


def test_score_only_fail_under_gate_stays_a_failure_not_a_crash(
    pylint_plugin: PylintPlugin,
    configured_project: Path,
) -> None:
    """A score below ``fail-under`` with no messages fails, with nothing to baseline.

    Args:
        pylint_plugin: Plugin under test.
        configured_project: Project root carrying pylint configuration.
    """
    result = _check(
        pylint_plugin,
        configured_project,
        returncode=1,
        stdout=_report(score=5.0),
    )

    assert_that(result.success).is_false()
    assert_that(result.issues).is_empty()
    assert_that(result.execution_failed).is_false()
    assert_that(result.findings_complete).is_true()
    assert_that(result.output).is_not_none().contains("fail-under", "score 5.0")
    assert_that(result.output).does_not_contain("fatal")
    assert_that(baseline_incomplete_reason(result)).is_equal_to(
        "failed verdict is not explained by findings",
    )


@pytest.mark.parametrize(
    ("returncode", "messages", "score"),
    [
        (1, [], None),
        (1, [_LOCALLY_DISABLED, _UNUSED_IMPORT], 9.0),
        (5, [_UNUSED_IMPORT], 9.0),
    ],
    ids=["no-score", "gate-status-beside-a-status-message", "fatal-bit-with-warning"],
)
def test_unexplained_status_one_stays_incomplete_control(
    pylint_plugin: PylintPlugin,
    configured_project: Path,
    returncode: int,
    messages: list[dict[str, Any]],
    score: float | None,
) -> None:
    """Control: status 1 is a gate only when no message sets a status bit.

    Args:
        pylint_plugin: Plugin under test.
        configured_project: Project root carrying pylint configuration.
        returncode: pylint's exit status.
        messages: Messages the report carries.
        score: pylint's score.
    """
    result = _check(
        pylint_plugin,
        configured_project,
        returncode=returncode,
        stdout=_report(*messages, score=score),
    )

    assert_that(result.execution_failed).is_true()
    assert_that(result.findings_complete).is_false()
    assert_that(result.issues_count).is_equal_to(len(messages))


def test_handed_file_that_vanished_is_incomplete(
    pylint_plugin: PylintPlugin,
    configured_project: Path,
) -> None:
    """A handed file that cannot be opened is not analysed, whatever pylint says.

    Native configuration can disable the fatal message that would report it,
    so the plugin checks the files itself.

    Args:
        pylint_plugin: Plugin under test.
        configured_project: Project root carrying pylint configuration.
    """
    module = configured_project / "pkg" / "module.py"

    def vanish(**kwargs: object) -> object:
        """Remove one handed file while pylint "runs", then report a finding.

        Args:
            **kwargs: The subprocess call's arguments, unused.

        Returns:
            A finished run that names no fatal message.
        """
        del kwargs
        module.unlink()
        return make_result(returncode=4, stdout=_report(_UNUSED_IMPORT))

    with (
        patch(_VERSION_PATCH, return_value=None),
        patch.object(pylint_plugin, "_run_subprocess_result", side_effect=vanish),
    ):
        result = pylint_plugin.check([str(configured_project)], {})

    assert_that([issue.get_code() for issue in result.issues]).is_equal_to(["W0611"])
    assert_that(result.execution_failed).is_true()
    assert_that(result.findings_complete).is_false()
    assert_that(result.output).is_not_none().contains("module.py", "cannot be read")
    assert_that(result.metadata).does_not_contain_key(PYLINT_ANALYSED_METADATA_KEY)
    assert_that(pylint_plugin.incremental_checked).is_empty()
