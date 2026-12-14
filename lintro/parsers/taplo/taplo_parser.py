"""Parser for taplo output.

This module provides parsing functionality for taplo TOML linter/formatter
text output format.
"""

from __future__ import annotations

import re

from lintro.parsers.base_parser import strip_ansi_codes
from lintro.parsers.taplo.taplo_issue import TaploIssue

# Pre-compiled regex patterns for taplo output parsing
# Pattern for taplo error header: error[code]: message or warning[code]: message
_HEADER_PATTERN: re.Pattern[str] = re.compile(
    r"^(error|warning)\[([^\]]+)\]:\s*(.+)$",
)

# Pattern for location line:   --> file:line:column
_LOCATION_PATTERN: re.Pattern[str] = re.compile(
    r"^\s*-->\s*(.+):(\d+):(\d+)\s*$",
)

# Pattern for taplo fmt --check output:
# ERROR taplo:format_files: the file is not properly formatted path="..."
# Also handles RUST_LOG=error format:
# ERROR the file is not properly formatted path="..."
_FMT_CHECK_PATTERN: re.Pattern[str] = re.compile(
    r'^ERROR\s+(?:taplo:format_files:\s*)?(.+?)\s+path="([^"]+)"',
)

_DIFF_HEADER_PREFIX: str = "diff a/"
_DIFF_HEADER_SEPARATOR: str = " b/"
_FMT_MESSAGE: str = "the file is not properly formatted"


def _diff_header_path(line: str) -> str | None:
    """Return the file a ``taplo fmt --diff`` header names.

    Taplo 0.10 can exit before its log writer flushes, so the ``ERROR ... path=``
    line on stderr is sometimes missing (#3709). The ``--diff`` patch goes to
    stdout and is always complete; each one starts ``diff a/<path> b/<path>``
    with the same path twice. Splitting on the halves, not on ``" b/"``, keeps a
    path that itself contains ``" b/"`` intact.

    Args:
        line: One output line with ANSI codes already removed.

    Returns:
        The path, or None when the line is not a diff header.
    """
    if not line.startswith(_DIFF_HEADER_PREFIX):
        return None
    rest = line[len(_DIFF_HEADER_PREFIX) :]
    half, odd = divmod(len(rest) - len(_DIFF_HEADER_SEPARATOR), 2)
    if odd or half <= 0:
        return None
    path = rest[:half]
    if rest[half:] != _DIFF_HEADER_SEPARATOR + path:
        return None
    return path


def parse_taplo_output(output: str | None) -> list[TaploIssue]:
    """Parse taplo output into a list of TaploIssue objects.

    Taplo outputs errors in the format:
    error[code]: message
      --> file:line:column
       |
     N | code line content
       |          ^ error indicator

    Example output:
    error[invalid_value]: invalid value
      --> pyproject.toml:5:10
       |
     5 | version =
       |          ^ expected a value

    Args:
        output: The raw output from taplo, or None.

    Returns:
        List of TaploIssue objects parsed from the output.
    """
    issues: list[TaploIssue] = []

    # Handle None or empty output
    if not output or not output.strip():
        return issues

    # Strip ANSI codes for consistent parsing across environments
    output = strip_ansi_codes(output)

    lines: list[str] = output.splitlines()
    i: int = 0
    # A file can be named by both its diff header and its log line.
    unformatted: set[str] = set()

    while i < len(lines):
        line: str = lines[i]

        diff_path = _diff_header_path(line)
        if diff_path is not None:
            if diff_path not in unformatted:
                unformatted.add(diff_path)
                issues.append(
                    TaploIssue(
                        file=diff_path,
                        line=0,
                        column=0,
                        level="error",
                        code="format",
                        message=_FMT_MESSAGE,
                    ),
                )
            i += 1
            continue

        # Try to match taplo fmt --check output first
        fmt_match: re.Match[str] | None = _FMT_CHECK_PATTERN.match(line)
        if fmt_match:
            message: str = fmt_match.group(1).strip()
            file_path: str = fmt_match.group(2)
            if message == _FMT_MESSAGE:
                if file_path in unformatted:
                    i += 1
                    continue
                unformatted.add(file_path)
            issues.append(
                TaploIssue(
                    file=file_path,
                    line=0,
                    column=0,
                    level="error",
                    code="format",
                    message=message,
                ),
            )
            i += 1
            continue

        # Try to match error/warning header
        header_match: re.Match[str] | None = _HEADER_PATTERN.match(line)
        if header_match:
            level: str = header_match.group(1)
            code: str = header_match.group(2)
            message = header_match.group(3).strip()

            # Look for location in next lines
            file_path = ""
            line_num: int = 0
            column: int = 0

            # Search ahead for the location line (usually within 1-2 lines)
            for j in range(i + 1, min(i + 5, len(lines))):
                location_match: re.Match[str] | None = _LOCATION_PATTERN.match(lines[j])
                if location_match:
                    file_path = location_match.group(1)
                    line_num = int(location_match.group(2))
                    column = int(location_match.group(3))
                    break

            issues.append(
                TaploIssue(
                    file=file_path,
                    line=line_num,
                    column=column,
                    level=level,
                    code=code,
                    message=message,
                ),
            )

        i += 1

    return issues
