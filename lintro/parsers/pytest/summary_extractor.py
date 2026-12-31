"""Summary extraction from pytest output.

This module provides functions to extract summary statistics from pytest output.
"""

from __future__ import annotations

import re

from lintro.models.core.suite_summary import SuiteSummary
from lintro.parsers.base_parser import strip_ansi_codes

_COUNT: str = r"\d+ [a-z][a-z ]*"
#: pytest's closing line, such as ``== 1 failed, 2 passed in 0.12s ==``.
_CLOSING_LINE: re.Pattern[str] = re.compile(
    rf"^=*\s*({_COUNT}(?:, {_COUNT})*|no tests ran) in ([\d.]+)s\b",
    re.MULTILINE,
)
_OUTCOMES: tuple[str, ...] = (
    "passed",
    "failed",
    "error",
    "skipped",
    "xfailed",
    "xpassed",
)


def extract_pytest_summary(output: str) -> SuiteSummary:
    """Extract test summary statistics from pytest output.

    Reads pytest's closing line, the last one that looks like it, because a test
    can print similar text. Output without that line, which a plugin or a quiet
    mode can cause, is searched for each count.

    Args:
        output: Raw output from pytest.

    Returns:
        SuiteSummary: Extracted summary statistics.
    """
    summary = SuiteSummary()
    text = strip_ansi_codes(output or "")

    closing = _CLOSING_LINE.findall(text)
    if not closing:
        for outcome in _OUTCOMES:
            if match := re.search(rf"(\d+)\s+{outcome}", text):
                setattr(summary, outcome, int(match[1]))
        if match := re.search(r"in\s+([\d.]+)s", text):
            summary.duration = float(match[1])
        return summary

    counts, seconds = closing[-1]
    summary.duration = float(seconds)
    for number, name in re.findall(r"(\d+) ([a-z ]+)", counts):
        outcome = "error" if name == "errors" else name
        if outcome in _OUTCOMES:
            setattr(summary, outcome, int(number))
        elif outcome not in ("warning", "warnings"):
            summary.other[outcome] = int(number)
    return summary
