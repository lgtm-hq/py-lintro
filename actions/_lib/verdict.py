"""Publish a detailed Lintro verdict without echoing caller data."""

import contextlib
import json
import os
import re
import secrets
import sys
from collections.abc import Mapping
from pathlib import Path

VERDICTS = ("pass", "findings", "usage-error", "no-verdict")


def diagnostics(
    report: Path,
    reason: str,
    log: Path | None = None,
) -> tuple[list[tuple[str, str]], str, str]:
    """Read only finding fields and a failure reason from Lintro's JSON.

    Args:
        report: Isolated Lintro output path.
        reason: Fallback if setup or argument validation failed.
        log: Captured Lintro output, used only if the report cannot be read.

    Returns:
        Rule and message pairs, the best available failure explanation, and
        the captured output when there is no readable report.
    """
    with contextlib.suppress(
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
    ):
        result = json.loads(report.read_text(encoding="utf-8"))["results"][0]
        findings = [
            (issue["code"], issue["message"]) for issue in result.get("issues", [])
        ]
        # A null or other non-string field means the report is malformed.
        if all(isinstance(field, str) for finding in findings for field in finding):
            return findings, str(result.get("incomplete_reason") or reason), ""
    output = ""
    if log is not None and log.is_file():
        output = log.read_text(encoding="utf-8", errors="replace")
    return [], reason, output


def publish(
    code: int,
    output: Path,
    summary: Path,
    *,
    findings: list[tuple[str, str]] | None = None,
    reason: str = "",
    owned: bool = False,
    log: str = "",
    body: str = "",
) -> int:
    """Map unexpected exits to no-verdict and publish both outputs.

    Args:
        code: Detailed exit status.
        output: GitHub output file.
        summary: Job summary file.
        findings: Rule names and diagnostics.
        reason: Explanation when the check could not run.
        owned: Whether the action controlled all rule names.
        log: Raw Lintro output to show only in the step log.
        body: Inert Markdown for the job summary, instead of the default one.

    Returns:
        Normalized exit code for the step.
    """
    if code not in range(len(VERDICTS)):
        code = 3
    verdict = VERDICTS[code]
    token = secrets.token_hex(32)
    print(f"::stop-commands::{token}")
    print(verdict, " ".join(reason.splitlines()) if code >= 2 else "")
    rules = set()
    for rule, message in findings or []:
        print(f"[{rule}] {message}")
        if owned and re.fullmatch(r"[a-z][a-z0-9-]*", rule):
            rules.add(rule)
    if log:
        print(log.rstrip("\n"))
    print(f"::{token}::")
    with output.open("a", encoding="utf-8") as stream:
        stream.write(f"verdict={verdict}\nexit-code={code}\n")
    with summary.open("a", encoding="utf-8") as stream:
        if body:
            stream.write(body)
            return code
        stream.write(f"### Lintro\n\n**{verdict}** (exit code {code})\n")
        for rule in sorted(rules):
            stream.write(f"\n- `{rule}`\n")
    return code


def main(argv: list[str], env: Mapping[str, str]) -> int:
    """Publish the commit-message action's verdict.

    Exit 1 without a finding in a readable report is no-verdict here. Other
    callers of publish() may report findings without listing them.

    Args:
        argv: Exit status, report path, fallback reason and captured log path.
        env: Step environment.

    Returns:
        Normalized exit code for the step.
    """
    code, report, fallback, log = argv
    findings, reason, captured = diagnostics(Path(report), fallback, Path(log))
    status = int(code)
    # A crash before the report also exits 1, with nothing to show for it.
    if status == 1 and not findings:
        status = 3
    return publish(
        status,
        Path(env["GITHUB_OUTPUT"]),
        Path(env["GITHUB_STEP_SUMMARY"]),
        findings=findings,
        reason=reason,
        owned=env["ALLOW_REPO_CONFIG"] == "false",
        log=captured,
    )


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:], os.environ))
