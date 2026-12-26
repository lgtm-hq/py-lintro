"""Publish a detailed Lintro verdict without echoing caller data."""

import json
import os
import re
import secrets
import sys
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
    try:
        result = json.loads(report.read_text(encoding="utf-8"))["results"][0]
        findings = [
            (str(issue["code"]), str(issue["message"]))
            for issue in result.get("issues", [])
        ]
        return findings, str(result.get("incomplete_reason") or reason), ""
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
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


if __name__ == "__main__":
    issues, explanation, captured = diagnostics(
        Path(sys.argv[2]),
        sys.argv[3],
        Path(sys.argv[4]),
    )
    raise SystemExit(
        publish(
            int(sys.argv[1]),
            Path(os.environ["GITHUB_OUTPUT"]),
            Path(os.environ["GITHUB_STEP_SUMMARY"]),
            findings=issues,
            reason=explanation,
            owned=os.environ["ALLOW_REPO_CONFIG"] == "false",
            log=captured,
        ),
    )
