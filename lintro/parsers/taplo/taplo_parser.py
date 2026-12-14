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
# The path is Rust ``Debug`` output, so a quote or backslash in the file name
# arrives escaped; the field runs to the first unescaped quote.
_FMT_CHECK_PATTERN: re.Pattern[str] = re.compile(
    r'^ERROR\s+(?:taplo:format_files:\s*)?(.+?)\s+path="((?:[^"\\]|\\.)*)"',
)

# One escape in a Rust ``Debug`` string: \u{XXXX} or a single escaped char.
_DEBUG_ESCAPE_PATTERN: re.Pattern[str] = re.compile(r"\\(u\{([0-9a-fA-F]+)\}|.)")
_DEBUG_ESCAPES: dict[str, str] = {
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "0": "\0",
}

_DIFF_HEADER_PREFIX: str = "diff a/"
_DIFF_HEADER_SEPARATOR: str = " b/"
_HUNK_HEADER_PATTERN: re.Pattern[str] = re.compile(
    r"^@@ -\d+,(\d+) \+\d+,(\d+) @@$",
)
# Taplo paints every removed line red and every added line green; context
# lines are printed verbatim and TOML cannot hold a raw ESC, so the colour
# alone tells a changed line from context.
_REMOVED_PREFIX: str = "\x1b[31m-"
_ADDED_PREFIX: str = "\x1b[32m+"
_FMT_MESSAGE: str = "the file is not properly formatted"


def _decode_debug_string(text: str) -> str:
    """Undo the escaping Rust's ``Debug`` applies to a quoted string.

    Args:
        text: The characters between the quotes, still escaped.

    Returns:
        The decoded string.
    """

    def _replace(match: re.Match[str]) -> str:
        if match.group(2) is not None:
            return chr(int(match.group(2), 16))
        char = match.group(1)
        return _DEBUG_ESCAPES.get(char, char)

    return _DEBUG_ESCAPE_PATTERN.sub(_replace, text)


def _diff_header_path(line: str) -> str | None:
    """Return the file a ``taplo fmt --diff`` header names.

    Each file's patch starts ``diff a/<path> b/<path>`` with the same path
    twice. Splitting on the halves, not on ``" b/"``, keeps a path that itself
    contains ``" b/"`` intact.

    Args:
        line: One stdout line.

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


def _skip_hunk_body(lines: list[str], start: int, removed: int, added: int) -> int:
    """Return the index of the first line after one hunk's body.

    Taplo 0.10 prints unchanged lines verbatim, with no leading space, so a
    body line can look like a diff or hunk header. The header's counts say how
    long the body is: a context line counts on both sides, a red ``-`` line on
    the old side and a green ``+`` line on the new side. A hunk with nothing
    in it is followed by one empty line.

    Args:
        lines: The stdout lines, ANSI codes intact.
        start: Index of the first body line.
        removed: Old-side length from the hunk header.
        added: New-side length from the hunk header.

    Returns:
        The index just past the body (at most ``len(lines)``).
    """
    i = start
    if removed == 0 and added == 0:
        return i + 1 if i < len(lines) and not lines[i] else i
    while i < len(lines) and (removed > 0 or added > 0):
        line = lines[i]
        if line.startswith(_REMOVED_PREFIX):
            removed -= 1
        elif line.startswith(_ADDED_PREFIX):
            added -= 1
        else:
            removed -= 1
            added -= 1
        i += 1
    return i


def parse_taplo_fmt_diff(stdout: str | None) -> list[str]:
    """Return the files a ``taplo fmt --check --diff`` patch says are unformatted.

    Taplo 0.10 can exit before its log writer flushes, so the ``ERROR ...
    path=`` line on stderr is sometimes missing (#3709). The patch on stdout
    is always complete. A file header is ``diff a/P b/P``, ``--- a/P`` and
    ``+++ b/P``; hunk bodies are skipped by their declared length, so TOML
    content that looks like a header is never read as one.

    Args:
        stdout: Taplo's standard output, or None.

    Returns:
        The unformatted files, in order, each once.
    """
    if not stdout:
        return []
    lines = stdout.splitlines()
    paths: list[str] = []
    i = 0
    while i < len(lines):
        path = _diff_header_path(lines[i])
        if (
            path is not None
            and i + 2 < len(lines)
            and lines[i + 1] == f"--- a/{path}"
            and lines[i + 2] == f"+++ b/{path}"
        ):
            if path not in paths:
                paths.append(path)
            i += 3
            continue
        hunk = _HUNK_HEADER_PATTERN.match(lines[i])
        if hunk is not None:
            i = _skip_hunk_body(
                lines,
                i + 1,
                removed=int(hunk.group(1)),
                added=int(hunk.group(2)),
            )
            continue
        i += 1
    return paths


def parse_taplo_fmt_check(stdout: str | None, stderr: str | None) -> list[TaploIssue]:
    """Parse ``taplo fmt --check --diff`` into findings.

    Files come from the stdout patch and from the stderr log lines; a file
    named by both is reported once. Stderr diagnostics, such as parse errors,
    are read with :func:`parse_taplo_output` and never mixed with the patch.

    Args:
        stdout: Taplo's standard output (the patch), or None.
        stderr: Taplo's standard error (logs and diagnostics), or None.

    Returns:
        List of TaploIssue objects.
    """
    issues: list[TaploIssue] = [
        TaploIssue(
            file=path,
            line=0,
            column=0,
            level="error",
            code="format",
            message=_FMT_MESSAGE,
        )
        for path in parse_taplo_fmt_diff(stdout)
    ]
    unformatted = {issue.file for issue in issues}
    for issue in parse_taplo_output(stderr):
        if issue.code == "format" and issue.message == _FMT_MESSAGE:
            if issue.file in unformatted:
                continue
            unformatted.add(issue.file)
        issues.append(issue)
    return issues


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
    # Taplo can log the same unformatted file more than once.
    unformatted: set[str] = set()

    while i < len(lines):
        line: str = lines[i]

        # Try to match taplo fmt --check output first
        fmt_match: re.Match[str] | None = _FMT_CHECK_PATTERN.match(line)
        if fmt_match:
            message: str = fmt_match.group(1).strip()
            file_path: str = _decode_debug_string(fmt_match.group(2))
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
