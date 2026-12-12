"""Publish a detailed Lintro verdict without echoing caller data."""

import os
import sys
from pathlib import Path

VERDICTS = ("pass", "findings", "usage-error", "no-verdict")


def publish(code: int, output: Path, summary: Path) -> None:
    """Map unexpected exits to no-verdict and publish both outputs.

    Args:
        code: Detailed exit status.
        output: GitHub output file.
        summary: Job summary file.
    """
    if code not in range(len(VERDICTS)):
        code = 3
    verdict = VERDICTS[code]
    with output.open("a", encoding="utf-8") as stream:
        stream.write(f"verdict={verdict}\nexit-code={code}\n")
    with summary.open("a", encoding="utf-8") as stream:
        stream.write(f"### Lintro\n\n**{verdict}** (exit code {code})\n")


if __name__ == "__main__":
    publish(
        int(sys.argv[1]),
        Path(os.environ["GITHUB_OUTPUT"]),
        Path(os.environ["GITHUB_STEP_SUMMARY"]),
    )
