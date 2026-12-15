"""Drop findings that misread a line the secret scrubber rewrote (#3485).

The review scrubs credential values out of the diff before the prompt is sent
(:mod:`lintro.ai.secrets`), so a line can reach the model as
``password = "[REDACTED]"``. A finding whose claim only holds for that
replacement (the line is undefined, a placeholder, a syntax error, a missing
assignment) is about lintro's marker, not the author's code. Such a finding is
dropped when it sits on a scrubbed line, at its final (re-anchored) line, and
every drop is recorded with its title passed through the scrubber, so neither
the drop nor a credential the model echoed is silent or leaked.

A ``security`` finding is never dropped: a committed literal credential is a
real defect. A finding that only quotes the scrubbed code while claiming
something else (an overwrite of an earlier value, say) is kept too. The diff
gate (:mod:`lintro.ai.review.diff_gate`) applies the check to the built-in
chunks; custom review agents apply it through
:func:`drop_scrubbed_line_findings`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from loguru import logger

from lintro.ai.review.response_recovery import UNSTRUCTURED_CATEGORY
from lintro.ai.secrets import redact_secrets
from lintro.enums.review_category import ReviewCategory

if TYPE_CHECKING:
    from lintro.ai.review.models.review_finding import ReviewFinding

__all__ = [
    "ScrubbedLineDrop",
    "drop_scrubbed_line_findings",
    "scrubbed_line_drop",
]

#: Claims that only make sense about the scrubber's replacement, not about
#: the literal it replaced: the line is undefined, a placeholder, broken
#: syntax or a missing assignment, or the marker is the sentence's subject.
_PLACEHOLDER_CLAIM = re.compile(
    r"\bundefined\b|\bnot defined\b|\bNameError\b|\bunbound\b"
    r"|\bplaceholder\b|\bsyntax ?error\b|\binvalid syntax\b|\bparse error\b"
    r"|\bmissing (?:assignment|value|right[- ]hand side)\b"
    r"|\bnever (?:initiali[sz]ed|assigned|defined)\b|\buninitiali[sz]ed\b"
    r"|\[REDACTED\]\W{0,3}\s+(?:is|was|looks|appears|reads)\b",
    re.IGNORECASE,
)
#: Categories a scrubbed-line drop never applies to: a literal credential is
#: a real security defect, and the prose-recovery finding is the whole answer.
_NEVER_DROPPED = frozenset({str(ReviewCategory.SECURITY), UNSTRUCTURED_CATEGORY})


@dataclass(frozen=True, slots=True)
class ScrubbedLineDrop:
    """A finding dropped because its claim rested on the scrubber's marker.

    Attributes:
        file: The finding's file.
        line: The scrubbed line it cited (its final, re-anchored line).
        title: The finding's title, passed through the secret scrubber.
    """

    file: str
    line: int
    title: str

    def to_dict(self) -> dict[str, str | int]:
        """Return the drop as a plain mapping for JSON output."""
        return {"file": self.file, "line": self.line, "title": self.title}


def _depends_on_placeholder(*, finding: ReviewFinding) -> bool:
    """Return whether a finding's claim only holds for the scrubbed text.

    Args:
        finding: A finding on a scrubbed line.

    Returns:
        True when its title, description, cause or failure scenario makes a
        claim that the replaced literal could not support.
    """
    text = " ".join(
        (
            finding.title,
            finding.description,
            finding.cause,
            finding.failure_scenario,
        ),
    )
    return _PLACEHOLDER_CLAIM.search(text) is not None


def scrubbed_line_drop(
    *,
    finding: ReviewFinding,
    scrubbed_lines: frozenset[int],
    line: int,
) -> ScrubbedLineDrop | None:
    """Return the drop record when a finding misreads a scrubbed line.

    The drop is logged here, with the finding's title passed through the
    scrubber so a credential the model echoed is not written out.

    Args:
        finding: A finding that passed the location check.
        scrubbed_lines: New-file lines of the finding's file that the
            scrubber rewrote in the prompt's diff.
        line: The finding's final line, after any re-anchor.

    Returns:
        The drop to record, or ``None`` to keep the finding.
    """
    if finding.category.strip().lower() in _NEVER_DROPPED:
        return None
    if line not in scrubbed_lines:
        return None
    if not _depends_on_placeholder(finding=finding):
        return None
    drop = ScrubbedLineDrop(
        file=finding.file,
        line=line,
        title=redact_secrets(finding.title),
    )
    logger.info(
        "Dropped finding whose claim rests on the secret scrubber's "
        "[REDACTED] marker: {path}:{line} ({title})",
        path=drop.file,
        line=drop.line,
        title=drop.title,
    )
    return drop


def drop_scrubbed_line_findings(
    *,
    findings: tuple[ReviewFinding, ...],
    scrubbed: Mapping[str, frozenset[int]],
) -> tuple[tuple[ReviewFinding, ...], tuple[ScrubbedLineDrop, ...]]:
    """Drop findings that misread a scrubbed line, for a pass with no diff gate.

    Custom review agents (#1245) are not bounded to hunks, but their prompts
    carry the same scrubbed diff, so the same check applies at each finding's
    own line.

    Args:
        findings: Parsed findings of one pass.
        scrubbed: Scrubbed new-file lines per path of the diff the pass's
            prompt embedded (``FileHunks.scrubbed_lines``).

    Returns:
        The kept findings and the drops, both in reported order.
    """
    kept: list[ReviewFinding] = []
    drops: list[ScrubbedLineDrop] = []
    for finding in findings:
        # The same path normalisation the diff gate applies to model paths.
        path = finding.file.strip().replace("\\", "/").removeprefix("./")
        drop = scrubbed_line_drop(
            finding=finding,
            scrubbed_lines=scrubbed.get(path, frozenset()),
            line=finding.line,
        )
        if drop is None:
            kept.append(finding)
        else:
            drops.append(drop)
    return tuple(kept), tuple(drops)
