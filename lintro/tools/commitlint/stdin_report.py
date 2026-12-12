"""Machine-readable commitlint report for stdin mode (#3620).

Stdin mode must tell "the message breaks a rule" from "commitlint never linted
it" (a config or preset that fails to load, a rule that throws). Reading that
from commitlint's human report fails both ways: a plugin rule named
``team/subject`` is not recognised as a violation, and a crash whose error text
contains a report-like line is mistaken for one.

commitlint's own ``--format <module>`` option loads a formatter by path and
hands it the lint report object. lintro writes the small formatter below to a
private temporary directory and passes its path. commitlint calls a formatter
only after it has loaded the config and run every rule, and prints what the
formatter returns on stdout; every crash before that point leaves through an
uncaught exception on stderr. The formatter prints one line: a fixed marker,
a random token lintro generated for this run (passed in the environment), and
the report as JSON. Text a crash prints cannot know the token, and the user's
message is JSON-escaped inside the line, so the report cannot be imitated.

The decision therefore rests on the presence of that line on stdout and on the
exit status agreeing with it, not on the wording or layout of either report.
``--format`` and the report object (``results[].errors/warnings`` with
``level``, ``name`` and ``message``) are commitlint's documented formatter
interface, which ``@commitlint/format`` itself implements.
"""

from __future__ import annotations

import json
import secrets
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from lintro.parsers.commitlint.commitlint_issue import CommitlintIssue

#: Environment variable carrying the per-run token to the formatter.
REPORT_TOKEN_ENV: str = "LINTRO_COMMITLINT_REPORT_TOKEN"
#: Fixed prefix of the formatter's report line; the token follows it.
REPORT_MARKER: str = "lintro-commitlint-report:"
#: Rule name commitlint reports when the resolved config has no rules.
EMPTY_RULES_RULE: str = "empty-rules"
#: Exit status commitlint uses for that report (``CommitlintInvalidArgument``).
EMPTY_RULES_EXIT: int = 9

_FORMATTER_NAME: str = "lintro-commitlint-report.mjs"
_FORMATTER_SOURCE: str = f"""\
// Written by lintro for one commitlint run (#3620). commitlint loads it via
// --format and prints what it returns: one line with a marker, lintro's
// per-run token and the lint report as JSON.
export default function format(report) {{
  const token = process.env.{REPORT_TOKEN_ENV} ?? "";
  return "{REPORT_MARKER}" + token + " " + JSON.stringify(report);
}}
"""


@dataclass(frozen=True)
class ReportChannel:
    """What one commitlint run needs to emit the machine-readable report.

    Attributes:
        args: Arguments that select lintro's formatter.
        env: Environment entries that carry the run's token.
        token: The random token the report line must carry.
    """

    args: list[str]
    env: dict[str, str]
    token: str


@dataclass(frozen=True)
class StdinReport:
    """commitlint's verdict on the message, read from the formatter line.

    Attributes:
        errors: Error-level findings, in report order.
        warnings: Warning-level findings, in report order.
        rules_missing: True when commitlint found no rules to lint with.
    """

    errors: list[CommitlintIssue] = field(default_factory=list)
    warnings: list[CommitlintIssue] = field(default_factory=list)
    rules_missing: bool = False


@contextmanager
def report_channel() -> Iterator[ReportChannel]:
    """Write the formatter to a private directory for one run.

    Yields:
        ReportChannel: The ``--format`` arguments, the environment and the
        token, valid until the context exits.
    """
    token = secrets.token_hex(16)
    with tempfile.TemporaryDirectory(prefix="lintro-commitlint-") as directory:
        formatter = Path(directory) / _FORMATTER_NAME
        formatter.write_text(_FORMATTER_SOURCE, encoding="utf-8")
        yield ReportChannel(
            args=["--format", str(formatter)],
            env={REPORT_TOKEN_ENV: token},
            token=token,
        )


def read_stdin_report(stdout: str, token: str) -> StdinReport | None:
    """Find and read the formatter's report line on commitlint's stdout.

    Args:
        stdout: commitlint's standard output only, never its stderr.
        token: The token this run passed to the formatter.

    Returns:
        The findings, or None when no well-formed report line is present,
        which means commitlint did not finish linting the message.
    """
    prefix = f"{REPORT_MARKER}{token} "
    # Split on the line feed only. ``str.splitlines`` also breaks on U+0085,
    # U+2028 and U+2029, which JSON leaves unescaped inside the report.
    for line in stdout.split("\n"):
        if line.startswith(prefix):
            return _parse_report(line[len(prefix) :].removesuffix("\r"))
    return None


def _parse_report(payload: str) -> StdinReport | None:
    """Turn the JSON report into findings.

    Args:
        payload: The report as JSON.

    Returns:
        The findings, or None when the payload is not a report.
    """
    try:
        report = json.loads(payload)
    except ValueError:
        return None
    results = report.get("results") if isinstance(report, dict) else None
    if not isinstance(results, list):
        return None
    errors: list[CommitlintIssue] = []
    warnings: list[CommitlintIssue] = []
    for result in results:
        if not isinstance(result, dict):
            return None
        raw_input = result.get("input")
        lines = raw_input.strip().splitlines() if isinstance(raw_input, str) else []
        subject = lines[0] if lines else ""
        for key, level, found in (
            ("errors", "error", errors),
            ("warnings", "warning", warnings),
        ):
            entries = result.get(key, [])
            if not isinstance(entries, list):
                return None
            for entry in entries:
                issue = _issue(entry=entry, subject=subject, level=level)
                if issue is None:
                    return None
                found.append(issue)
    return StdinReport(
        errors=errors,
        warnings=warnings,
        rules_missing=any(issue.rule == EMPTY_RULES_RULE for issue in errors),
    )


def _issue(*, entry: object, subject: str, level: str) -> CommitlintIssue | None:
    """Build one finding from a report entry.

    commitlint files each finding under ``errors`` or ``warnings`` by its
    configured severity, so the list it sits in gives its level.

    Args:
        entry: One ``errors``/``warnings`` item of the report.
        subject: The first line of the linted message.
        level: ``error`` or ``warning``, from the list holding the entry.

    Returns:
        The finding, or None when the entry is malformed.
    """
    if not isinstance(entry, dict):
        return None
    name = entry.get("name")
    message = entry.get("message")
    if not isinstance(name, str) or not isinstance(message, str):
        return None
    return CommitlintIssue(
        file=subject,
        line=0,
        column=0,
        message=message,
        rule=name,
        level=level,
    )
