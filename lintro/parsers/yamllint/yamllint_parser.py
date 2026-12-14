"""Parser for yamllint output."""

import re

from loguru import logger

from lintro.enums.severity_level import normalize_severity_level
from lintro.parsers.base_parser import strip_ansi_codes
from lintro.parsers.yamllint.yamllint_issue import YamllintIssue

# Pattern for yamllint parsable format: "filename:line:column: [level] message (rule)"
_YAMLLINT_PATTERN: re.Pattern[str] = re.compile(
    r"^([^:]+):(\d+):(\d+):\s*\[(error|warning)\]\s+(.+?)(?:\s+\(([^)]+)\))?$",
)

# ``github`` format: "::level file=path,line=N,col=N::N:N [rule] message". A
# syntax error names its rule in trailing parentheses instead of brackets. A
# bracketed rule keeps the whole rest of the line as the message, because that
# message may itself end in parentheses ("line too long (90 > 80 characters)").
_GITHUB_PATTERN: re.Pattern[str] = re.compile(
    r"^::(error|warning) file=(.+?),line=(\d+),col=(\d+)::\d+:\d+\s+"
    r"(?:\[([^\]]+)\]\s+(.+)|(.+?)(?:\s+\(([^)]+)\))?)$",
)

# ``standard`` format (also ``colored`` once the colour codes are stripped, and
# ``auto``): a bare path header, then "  line:col  level  message  (rule)".
_STANDARD_PATTERN: re.Pattern[str] = re.compile(
    r"^\s+(\d+):(\d+)\s+(error|warning)\s+(.+?)(?:\s+\(([^)]+)\))?$",
)


def _issue(
    file: str,
    line: str,
    column: str,
    level: str,
    message: str,
    rule: str | None,
) -> YamllintIssue | None:
    """Build an issue from the text captured from one output line.

    Args:
        file: Path as yamllint printed it.
        line: Line number text.
        column: Column number text.
        level: ``error`` or ``warning``.
        message: Problem description.
        rule: Rule name, if the line carried one.

    Returns:
        The issue, or None when the line number is not a number.
    """
    try:
        line_int = int(line)
    except ValueError:
        logger.debug(f"Invalid line number in yamllint output: {line}")
        return None
    try:
        column_int = int(column) if column else 0
    except ValueError:
        logger.debug(f"Invalid column number in yamllint output: {column}")
        column_int = 0
    return YamllintIssue(
        file=file,
        line=line_int,
        column=column_int,
        level=normalize_severity_level(level),
        rule=rule,
        message=message.strip(),
    )


def parse_yamllint_output(output: str) -> list[YamllintIssue]:
    """Parse yamllint output into a list of YamllintIssue objects.

    Every output format yamllint has is understood, so the findings do not
    depend on how the raw output is displayed:

    - ``parsable``: ``filename:line:column: [level] message (rule)``
    - ``standard``, ``colored`` and ``auto``: a path header, then
      ``  line:column  level  message  (rule)`` lines
    - ``github``: ``::level file=path,line=N,col=N::N:N [rule] message``

    Example parsable outputs:
    test_samples/yaml_violations.yml:3:1: [warning] missing document start
        "---" (document-start)
    test_samples/yaml_violations.yml:6:32: [error] trailing spaces
        (trailing-spaces)
    test_samples/yaml_violations.yml:11:81: [error] line too long (149 > 80
        characters) (line-length)

    Args:
        output: The raw output from yamllint

    Returns:
        List of YamllintIssue objects
    """
    issues: list[YamllintIssue] = []

    # Skip empty output
    if not output.strip():
        return issues

    # Strip ANSI codes for consistent parsing across environments
    output = strip_ansi_codes(output)

    current_file: str | None = None
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        issue: YamllintIssue | None = None
        if match := _YAMLLINT_PATTERN.match(line):
            file, line_num, column, level, message, rule = match.groups()
            issue = _issue(file, line_num, column, level, message, rule)
        elif match := _GITHUB_PATTERN.match(line):
            (
                level,
                file,
                line_num,
                column,
                bracket_rule,
                bracket_message,
                paren_message,
                paren_rule,
            ) = match.groups()
            issue = _issue(
                file,
                line_num,
                column,
                level,
                bracket_message or paren_message,
                bracket_rule or paren_rule,
            )
        elif raw_line[0].isspace():
            match = _STANDARD_PATTERN.match(raw_line)
            if match and current_file is not None:
                line_num, column, level, message, rule = match.groups()
                issue = _issue(current_file, line_num, column, level, message, rule)
        elif not line.startswith("::"):
            current_file = line

        if issue is not None:
            issues.append(issue)

    return issues
