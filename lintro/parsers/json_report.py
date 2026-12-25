"""Decode the one JSON report a tool prints, allowing surrounding prose."""

from __future__ import annotations

import json
import re
from typing import Any

# Skip bracketed prose labels, numbered notes (``note [1]``) and inline,
# unquoted brace fragments. No pattern can consume a nested container or a
# quoted JSON object key. JSON literals remain array candidates rather than
# being mistaken for log labels. Unrecognized labels need following prose;
# standalone malformed arrays fail.
_REPORT_START = re.compile(
    r"\[(?:WARN(?:ING)?|INFO|DEBUG|TRACE|ERROR)\]"
    r"|\[(?!(?:true|false|null|NaN|Infinity)[ \t]*\])"
    r"(?:[A-Za-z][\w :/.-]*|\d+/\d+)\](?=[ \t]+[A-Za-z])"
    r"|\b[A-Za-z]\w*[ \t]+\[\d+\]"
    r'|\b[A-Za-z]\w*[ \t]+\{[A-Za-z_][^{}\[\]"\r\n]*\}'
    r"|[\[{]",
    re.I,
)
NO_REPORT = object()


def decode_report(output: str) -> Any:
    """Decode one JSON value, allowing surrounding prose.

    Malformed JSON at the first candidate propagates to the caller; searching
    again could accept a nested object from an invalid envelope.

    Args:
        output: Raw output surrounding the report.

    Returns:
        The decoded value, or ``NO_REPORT`` if there is no container opener.

    Raises:
        ValueError: If a candidate is malformed or another container follows it.
    """
    try:
        return json.loads(output)
    except json.JSONDecodeError:
        for match in _REPORT_START.finditer(output):
            if len(match.group()) == 1:
                value, end = json.JSONDecoder().raw_decode(output, match.start())
                suffix = output[end:]
                if suffix.lstrip().startswith(("}", "]")) or any(
                    len(tail.group()) == 1 for tail in _REPORT_START.finditer(suffix)
                ):
                    raise ValueError(
                        "Additional or malformed report container",
                    ) from None
                return value
    return NO_REPORT
