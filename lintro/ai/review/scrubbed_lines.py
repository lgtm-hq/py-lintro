"""Drop findings that misread a line the secret scrubber rewrote (#3485).

The review scrubs credential values out of the diff before the prompt is sent
(:mod:`lintro.ai.secrets`), so a line can reach the model as
``password = "[REDACTED]"``. A finding whose claim only holds for that
replacement (the line is undefined, a placeholder, a syntax error, a missing
assignment) is about lintro's marker, not the author's code. Such a finding is
dropped when it sits on a scrubbed line, at its final (re-anchored) line,
and one of its sentences both points at the replaced value and calls it
undefined, invalid, empty or wrong. Every drop is recorded with a fixed
summary (file, line, category, reason), never the model's prose, so neither
the drop nor a credential the model echoed is silent or leaked.

A ``security`` finding is never dropped: a committed literal credential is a
real defect. A finding that only quotes the scrubbed code while claiming
something else (an overwrite of an earlier value, say), or that calls another
name on the same line undefined, is kept too. The diff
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
from lintro.enums.review_category import ReviewCategory

if TYPE_CHECKING:
    from lintro.ai.review.models.review_finding import ReviewFinding

__all__ = [
    "DROP_REASON",
    "ScrubbedLineDrop",
    "drop_scrubbed_line_findings",
    "normalize_finding_path",
    "scrubbed_line_drop",
]

#: The scrubbed value itself: the marker, the placeholder, a redacted
#: value, or the assignment's right-hand side.
_REF = (
    r"(?:\[REDACTED\]|redacted (?:value|token|marker|string|text)"
    r"|placeholder|right[- ]?(?:hand[- ])?side)"
    r"(?:\W{0,2}\s+(?:placeholder|value|token|marker|string|literal))?"
)
#: A defect adjective (``undefined``) and what a negated one turns into:
#: ``not valid`` is a defect, ``not invalid`` is not.
_DEFECT = r"(?:invalid|undefined|uninitiali[sz]ed|empty|unbound|bogus|wrong|incorrect"
_DEFECT += r"|broken|missing|a placeholder|placeholder|a syntax error)"
_NEGATED_DEFECT = r"(?:valid|defined|initiali[sz]ed|set|assigned|a valid)"
#: An affirmative claim whose subject opens the clause and is the scrubbed
#: value: "[REDACTED] is undefined", "the right side is a placeholder",
#: "the redacted value is not valid". A negated defect ("is not invalid")
#: does not match.
_SUBJECT_CLAIM = re.compile(
    r"^\W*(?:the\s+)?\W*" + _REF + r"\W{0,2}\s+(?:is|was|looks|appears|seems|becomes)"
    r"\s+(?:(?:an?|the)\s+)?(?:"
    + _DEFECT
    + r"|(?:not|never)\s+"
    + _NEGATED_DEFECT
    + r")\b",
    re.IGNORECASE,
)
#: A defect named in apposition to the scrubbed value: "[REDACTED], an
#: undefined name" or "the undefined name [REDACTED]".
_APPOSITION_CLAIM = re.compile(
    r"\[REDACTED\]\W{0,2},\s+(?:an?|the)\s+"
    + _DEFECT
    + r"|\b(?:an?|the)\s+"
    + _DEFECT
    + r"\s+(?:name|value|identifier|variable|token)\s+\W{0,2}\[REDACTED\]",
    re.IGNORECASE,
)
#: Clause boundaries: a sentence end, a semicolon, or a line break.
_CLAUSE_BREAK = re.compile(r"(?<=[.!?;])\s+|\n+")
#: Categories a scrubbed-line drop never applies to: a literal credential is
#: a real security defect, and the prose-recovery finding is the whole answer.
_NEVER_DROPPED = frozenset({str(ReviewCategory.SECURITY), UNSTRUCTURED_CATEGORY})
#: The categories a drop record may name; anything else is recorded as
#: ``other`` so no model-written text reaches a log or the JSON output.
_KNOWN_CATEGORIES = frozenset(str(category) for category in ReviewCategory)
#: The fixed reason every drop record carries.
DROP_REASON = "claim rests on the [REDACTED] placeholder"


@dataclass(frozen=True, slots=True)
class ScrubbedLineDrop:
    """A finding dropped because its claim rested on the scrubber's marker.

    Only fixed or validated values are kept, never the model's own prose, so
    a credential the model echoed cannot reach a log or the JSON output.

    Attributes:
        file: The finding's diff path (normalised).
        line: The scrubbed line it cited (its final, re-anchored line).
        category: The finding's category when it is a known one, else
            ``other``.
        reason: Why it was dropped (always :data:`DROP_REASON`).
    """

    file: str
    line: int
    category: str
    reason: str = DROP_REASON

    def to_dict(self) -> dict[str, str | int]:
        """Return the drop as a plain mapping for JSON output."""
        return {
            "file": self.file,
            "line": self.line,
            "category": self.category,
            "reason": self.reason,
        }


def normalize_finding_path(path: str) -> str:
    """Normalise a model-reported path the way the path gate does.

    Args:
        path: The path a finding reported.

    Returns:
        The path without surrounding blanks, with ``/`` separators and no
        leading ``./``.
    """
    return path.strip().replace("\\", "/").removeprefix("./")


def _depends_on_placeholder(*, finding: ReviewFinding) -> bool:
    """Return whether a finding affirmatively calls the scrubbed value defective.

    Only a clause whose subject is the scrubbed value (or which names the
    defect in apposition to the marker) counts. A clause that names another
    defective expression, a negated claim ("is not invalid"), and an
    ambiguous one are not claims about the placeholder, so the finding is
    kept.

    Args:
        finding: A finding on a scrubbed line.

    Returns:
        True when one clause of its title, description, cause or failure
        scenario claims the scrubbed value is undefined, invalid, empty,
        a placeholder or wrong.
    """
    for field_text in (
        finding.title,
        finding.description,
        finding.cause,
        finding.failure_scenario,
    ):
        for clause in _CLAUSE_BREAK.split(field_text):
            if _SUBJECT_CLAIM.search(clause) or _APPOSITION_CLAIM.search(clause):
                return True
    return False


def scrubbed_line_drop(
    *,
    finding: ReviewFinding,
    scrubbed_lines: frozenset[int],
    line: int,
) -> ScrubbedLineDrop | None:
    """Return the drop record when a finding misreads a scrubbed line.

    The drop is logged here with a fixed summary (file, line, category,
    reason); the model's title and prose are never echoed.

    Args:
        finding: A finding that passed the location check.
        scrubbed_lines: New-file lines of the finding's file that the
            scrubber rewrote in the prompt's diff.
        line: The finding's final line, after any re-anchor.

    Returns:
        The drop to record, or ``None`` to keep the finding.
    """
    category = finding.category.strip().lower()
    if category in _NEVER_DROPPED:
        return None
    if line not in scrubbed_lines:
        return None
    if not _depends_on_placeholder(finding=finding):
        return None
    drop = ScrubbedLineDrop(
        file=normalize_finding_path(finding.file),
        line=line,
        category=category if category in _KNOWN_CATEGORIES else "other",
    )
    logger.info(
        "Dropped a {category} finding at {path}:{line}: {reason}",
        category=drop.category,
        path=drop.file,
        line=drop.line,
        reason=drop.reason,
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
        path = normalize_finding_path(finding.file)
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
