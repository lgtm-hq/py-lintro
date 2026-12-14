"""Parser for taplo output.

This module provides parsing functionality for taplo TOML linter/formatter
text output format.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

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


def _split_lines(text: str) -> list[str]:
    """Split taplo output into physical lines the way taplo counts them.

    Only LF ends a line; a trailing CR is dropped. :meth:`str.splitlines`
    also breaks on U+2028, U+2029, NEL and other separators that valid TOML
    strings can hold, so it would count more lines than a hunk declares and
    let TOML content be read as a header.

    Args:
        text: Captured output.

    Returns:
        The lines, without their terminators.
    """
    lines = text.split("\n")
    if lines and not lines[-1]:
        lines.pop()
    return [line.removesuffix("\r") for line in lines]


def _file_header_lines(path: str) -> list[str]:
    """Return the physical lines of the ``--diff`` file header for *path*.

    Args:
        path: The file as taplo names it.

    Returns:
        The ``diff``, ``---`` and ``+++`` lines, split as taplo's output is.
    """
    return _split_lines(f"diff a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n")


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


def _match_known_header(
    lines: list[str],
    i: int,
    headers: list[tuple[str, list[str]]],
) -> tuple[str, int] | None:
    """Match a known target's file header starting at line *i*.

    Args:
        lines: The stdout lines.
        i: Index of the candidate ``diff`` line.
        headers: Each known path with its header lines, longest header first.

    Returns:
        The path and its header's line count, or None.
    """
    for path, header in headers:
        if lines[i : i + len(header)] == header:
            return path, len(header)
    return None


def _match_any_header(lines: list[str], i: int) -> tuple[str, int] | None:
    """Match a one-line-path file header starting at line *i*.

    Args:
        lines: The stdout lines.
        i: Index of the candidate ``diff`` line.

    Returns:
        The path and the header's line count, or None.
    """
    path = _diff_header_path(lines[i])
    if path is None:
        return None
    if lines[i + 1 : i + 3] != [f"--- a/{path}", f"+++ b/{path}"]:
        return None
    return path, 3


def parse_taplo_fmt_diff(
    stdout: str | None,
    targets: Iterable[str] | None = None,
) -> list[str]:
    """Return the files a ``taplo fmt --check --diff`` patch says are unformatted.

    Taplo 0.10 can exit before its log writer flushes, so the ``ERROR ...
    path=`` line on stderr is sometimes missing (#3709). The patch on stdout
    is always complete. A file header is ``diff a/P b/P``, ``--- a/P`` and
    ``+++ b/P``; hunk bodies are skipped by their declared length, so TOML
    content that looks like a header is never read as one.

    With *targets*, only a header naming one of those paths counts, and it is
    matched across physical lines, so a file name holding a raw newline is
    still found. A path is never assembled from header fragments.

    Args:
        stdout: Taplo's standard output, or None.
        targets: The paths taplo prints for the files it was given, or None
            to accept any header whose path has no line break.

    Returns:
        The unformatted files, in order, each once.
    """
    if not stdout:
        return []
    lines = _split_lines(stdout)
    headers = (
        None
        if targets is None
        else sorted(
            ((path, _file_header_lines(path)) for path in set(targets)),
            key=lambda item: len(item[1]),
            reverse=True,
        )
    )
    paths: list[str] = []
    i = 0
    while i < len(lines):
        header = (
            _match_any_header(lines, i)
            if headers is None
            else _match_known_header(lines, i, headers)
        )
        if header is not None:
            path, length = header
            if path not in paths:
                paths.append(path)
            i += length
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


def parse_taplo_fmt_check(
    stdout: str | None,
    stderr: str | None,
    targets: Iterable[str] | None = None,
) -> list[TaploIssue]:
    """Parse ``taplo fmt --check --diff`` into findings.

    Files come from the stdout patch and from the stderr log lines; a file
    named by both is reported once. Stderr diagnostics, such as parse errors,
    are read with :func:`parse_taplo_output` and never mixed with the patch.

    Args:
        stdout: Taplo's standard output (the patch), or None.
        stderr: Taplo's standard error (logs and diagnostics), or None.
        targets: The paths taplo prints for its inputs; see
            :func:`parse_taplo_fmt_diff`.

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
        for path in parse_taplo_fmt_diff(stdout, targets)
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

    lines: list[str] = _split_lines(output)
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
