"""Prompt rendering for the verification pass (#2728).

Each selected finding is rendered with its cited hunk and the surrounding
post-change code, every untrusted byte inside the prompt's per-call boundary
fence and redacted through the same choke point as the diff.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from lintro.ai.review.context_windows import fit_content_with_spans
from lintro.ai.review.finding_identity import normalize_file_path
from lintro.ai.review.prompt_redaction import redact_prompt_text

if TYPE_CHECKING:
    from collections.abc import Sequence

    from lintro.ai.review.models.review_finding import ReviewFinding
    from lintro.ai.review.repo_context import RepoContextSource

__all__ = ["render_verification_findings"]

#: Token allowance for one finding's cited code window.
_CITED_CODE_TOKENS = 1_200


def _cited_code(
    *,
    path: str,
    finding: ReviewFinding,
    source: RepoContextSource | None,
) -> tuple[str, frozenset[int]]:
    """Return the post-change code around the finding's cited line.

    Args:
        path: The finding's path, normalized (the spelling the reader and
            the allow-list use).
        finding: The finding whose ``file:line`` to show.
        source: Head-side reader, or ``None``.

    Returns:
        The fenced block's code section and its citable head lines.
    """
    if source is None or not path:
        return "", frozenset()
    content = source.read(path)
    if not content:
        return "", frozenset()
    # Git counts LF-delimited lines. Python's splitlines() additionally
    # splits on form feeds and Unicode separators, which can invent lines.
    line_count = content.count("\n") + int(not content.endswith("\n"))
    line = max(finding.line, 1)
    text, cut, spans = fit_content_with_spans(
        path=path,
        content=content,
        hunks=((line, line),),
        allowance=_CITED_CODE_TOKENS,
    )
    if not spans:
        return "", frozenset()
    # A single hunk produces at most one window. Never recover line numbers
    # from the text itself: source can contain a forged "# lines" header.
    ((start, end),) = spans
    header = f"\n{finding.file} (post-change, around line {finding.line}):\n"
    code = header + text
    shown = redact_prompt_text(text=code, source="cited code", path=path)
    before = code.splitlines()
    after = shown.splitlines()
    # A multiline redaction may remove line breaks. Without a reliable
    # mapping, none of this block can justify dropping a finding.
    if len(before) != len(after) or len(content.splitlines()) != line_count:
        return shown, frozenset()
    offset = len(header.splitlines()) + int(cut)
    return shown, frozenset(
        number
        for index, number in enumerate(range(start, end + 1), start=offset)
        if before[index] == after[index]
    )


def render_verification_findings(
    *,
    findings: Sequence[ReviewFinding],
    indices: Sequence[int],
    source: RepoContextSource | None,
    boundary: str,
    allowed_paths: frozenset[str],
) -> tuple[str, dict[int, frozenset[int]]]:
    """Render the selected findings, each fenced, for the user prompt.

    Args:
        findings: The round's findings.
        indices: Which of them to render, in prompt order.
        source: Head-side reader for the cited code.
        boundary: The prompt's per-call boundary marker.
        allowed_paths: The only paths whose head content may be read. A
            finding is model output and may name any file; the synthesis
            pass's findings are not diff-gated before this point, so
            without the check a finding could put an unchanged file's
            content in front of the provider (#2734 review).

    Returns:
        The fenced text and visible head lines keyed by original finding index.
    """
    allowed = {normalize_file_path(item) for item in allowed_paths}
    blocks: list[str] = []
    visible: dict[int, frozenset[int]] = {}
    for position, index in enumerate(indices, start=1):
        finding = findings[index]
        body = "\n".join(
            [
                f"severity: {finding.severity}",
                f"category: {finding.category}",
                f"confidence: {finding.confidence}",
                f"file: {finding.file}:{finding.line}",
                f"title: {finding.title}",
                f"description: {finding.description}",
                f"cause: {finding.cause}",
                f"failure_scenario: {finding.failure_scenario}",
            ],
        )
        # The model may spell a path ``./pkg/api.py`` or with backslashes;
        # compare and read in the same normalized form the path gates use.
        path = normalize_file_path(finding.file)
        code, visible[index] = (
            _cited_code(path=path, finding=finding, source=source)
            if path in allowed
            else ("", frozenset())
        )
        blocks.append(
            f"Finding {position}:\n<{boundary}>\n"
            f"{redact_prompt_text(text=body, source='finding')}"
            f"{code}\n"
            f"</{boundary}>",
        )
    return "\n\n".join(blocks), visible
