"""Scrubbed lines must not become findings, and scrubbing is recorded (#3485).

The diff gate drops a finding that reports the scrubber's ``[REDACTED]``
marker as the defect on a line the scrubber rewrote, and names each drop on
its counts. The end-to-end test replays a stubbed model through ``run_review``
(no live call) and checks the prompt guidance, the drop and the per-file
scrubbing metadata in the JSON output.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from assertpy import assert_that

from lintro.ai.config import AIConfig
from lintro.ai.enums import AITransport
from lintro.ai.providers.capabilities import ProviderCapabilities
from lintro.ai.providers.response import AIResponse
from lintro.ai.review.diff_gate import (
    DiffGate,
    DiffGateCounts,
    ScrubbedLineDrop,
    hunks_from_diff,
)
from lintro.ai.review.models.review_finding import ReviewFinding, Severity
from lintro.ai.review.models.review_result import ReviewResult
from lintro.ai.review.models.scrubbed_file import ScrubbedFile
from lintro.ai.review.orchestrator import run_review
from lintro.ai.review.output import review_result_to_dict
from lintro.ai.review.prompt_redaction import scrubbed_files
from lintro.ai.review.session import ReviewSessionOptions
from tests.unit.ai.review.golden.golden_fixtures import (
    FAKE_SECRET_LINE,
    GOLDEN_BOUNDARY,
    RENAMED_FROM,
    TEXT_FILE,
    golden_checklist_items,
    golden_checklist_text,
    golden_chunks,
    golden_classifications,
    golden_review_context,
)
from tests.unit.ai.review.golden.golden_io import dump_json, load_payload

_PATH = "src/db.py"
_DIFF = f"""diff --git a/{_PATH} b/{_PATH}
index 1111111..2222222 100644
--- a/{_PATH}
+++ b/{_PATH}
@@ -1,2 +1,5 @@
 parts = urlsplit(url)
+password = parts.password
+password = "hunter2xyz"
+if password:
     connect(password)
"""
#: The new-file line holding the scrubbed literal.
_SCRUBBED_LINE = 3

#: Title of the false finding the stubbed model reports in the run test.
_MARKER_TITLE = "API_KEY is assigned the undefined name [REDACTED]"


def _finding(
    *,
    line: int,
    category: str = "logic-bug",
    title: str = "password is assigned [REDACTED], an undefined name",
) -> ReviewFinding:
    """Build a finding on the fixture file.

    Args:
        line: The line the finding cites.
        category: The finding category.
        title: The finding title.

    Returns:
        The finding.
    """
    return ReviewFinding(
        severity=Severity.P2,
        category=category,
        file=_PATH,
        line=line,
        title=title,
        description="The model read the marker as code.",
        cause="",
        fix="Define the name.",
        confidence="high",
    )


def test_hunks_record_the_lines_the_scrubber_rewrites() -> None:
    """Only the literal assignment is a scrubbed line; code assignments are not."""
    hunks = hunks_from_diff(diff=_DIFF)

    assert_that(hunks[_PATH].scrubbed_lines).is_equal_to(
        frozenset({_SCRUBBED_LINE}),
    )


def test_finding_reporting_the_marker_is_dropped_and_named() -> None:
    """A finding that reports [REDACTED] on a scrubbed line is dropped, never silently."""
    gate = DiffGate(hunks=hunks_from_diff(diff=_DIFF))
    finding = _finding(line=_SCRUBBED_LINE)

    kept = gate.apply(findings=(finding,))

    assert_that(kept).is_empty()
    assert_that(gate.counts.scrubbed_line).is_equal_to(
        (ScrubbedLineDrop(file=_PATH, line=_SCRUBBED_LINE, title=finding.title),),
    )
    assert_that(gate.counts.outside_diff).is_equal_to(0)


@pytest.mark.parametrize(
    "finding",
    [
        _finding(line=_SCRUBBED_LINE, category="security"),
        _finding(line=_SCRUBBED_LINE, title="password is reassigned before use"),
        _finding(line=2),
    ],
    ids=["security-on-scrubbed-line", "no-marker-mention", "unscrubbed-line"],
)
def test_finding_not_about_the_marker_is_kept(finding: ReviewFinding) -> None:
    """A real defect on or near a scrubbed line survives the gate.

    Args:
        finding: A finding the gate must keep.
    """
    gate = DiffGate(hunks=hunks_from_diff(diff=_DIFF))

    kept = gate.apply(findings=(finding,))

    assert_that(kept).is_equal_to((finding,))
    assert_that(gate.counts).is_equal_to(DiffGateCounts())


def test_scrubbed_files_counts_per_file_and_honours_the_reviewed_set() -> None:
    """Per-file counts cover only files with a redaction, and only reviewed ones."""
    other = _DIFF.replace(_PATH, "src/other.py")

    assert_that(scrubbed_files(diffs=[_DIFF, other])).is_equal_to(
        (
            ScrubbedFile(path=_PATH, redactions=1),
            ScrubbedFile(path="src/other.py", redactions=1),
        ),
    )
    assert_that(scrubbed_files(diffs=[_DIFF, other], paths=[_PATH])).is_equal_to(
        (ScrubbedFile(path=_PATH, redactions=1),),
    )


# -- end to end through run_review with a stubbed model ------------------------


def _stub_provider() -> MagicMock:
    """Build a provider stub whose calls are answered by the patched seam.

    Returns:
        A provider with a stable identity and an awaitable ``aclose``.
    """
    provider = MagicMock()
    provider.aclose = AsyncMock()
    provider.name = "stub-provider"
    provider.model_name = "stub-model"
    provider.capabilities = ProviderCapabilities(supports_sessions=False)
    return provider


def _run_with_marker_finding() -> tuple[ReviewResult, list[dict[str, Any]]]:
    """Run the fixture review with a model that reports the marker as a bug.

    Returns:
        The review result and every captured ``call_ai`` keyword set.
    """
    calls: list[dict[str, Any]] = []
    first = load_payload(name="chunk_1.json")
    first["findings"] = [
        *first["findings"],
        {
            "severity": "P2",
            "category": "logic-bug",
            "file": TEXT_FILE,
            "line": 3,
            "title": _MARKER_TITLE,
            "description": "P2 because the name is undefined and raises NameError.",
            "cause": "[REDACTED] is not defined anywhere.",
            "fix": "Define the name.",
            "confidence": "high",
        },
    ]

    async def _replay(*, user_prompt: str, budget: Any = None, **kwargs: Any) -> Any:
        calls.append({"user_prompt": user_prompt, **kwargs})
        payload = (
            load_payload(name="chunk_2.json") if RENAMED_FROM in user_prompt else first
        )
        response = AIResponse(
            content=dump_json(value=payload),
            model="stub-model",
            input_tokens=10,
            output_tokens=10,
            cost_estimate=0.0,
            provider="stub-provider",
        )
        if budget is not None:
            budget.record(response.cost_estimate)
        return response

    with (
        patch(
            "lintro.ai.review.prompts.make_boundary_marker",
            return_value=GOLDEN_BOUNDARY,
        ),
        patch(
            "lintro.ai.review.run_planning.resolve_review_chunks",
            return_value=golden_chunks(),
        ),
        patch("lintro.ai.review.provider_call.call_ai", side_effect=_replay),
    ):
        result = run_review(
            golden_review_context(),
            options=ReviewSessionOptions(
                provider=_stub_provider(),
                ai_config=AIConfig(
                    enabled=True,
                    review=True,
                    transport=AITransport.API,
                    max_parallel_calls=1,
                ),
                depth=1,
                checklist_items=golden_checklist_items(),
                checklist_text=golden_checklist_text(),
                classifications=golden_classifications(),
                context_window_override=200_000,
                workspace_root=Path("/workspace/py-lintro"),
            ),
        )
    return result, calls


def test_review_prompt_explains_the_marker_and_keeps_the_key() -> None:
    """The system prompt explains [REDACTED]; the diff keeps the assignment's key."""
    _result, calls = _run_with_marker_finding()
    chunk_calls = [call for call in calls if TEXT_FILE in call["user_prompt"]]

    assert_that(chunk_calls).is_not_empty()
    system_prompt = str(chunk_calls[0].get("system_prompt"))
    assert_that(system_prompt).contains("The `[REDACTED]` marker")
    assert_that(system_prompt).contains("it is not code")
    user_prompt = chunk_calls[0]["user_prompt"]
    assert_that(user_prompt).contains('+API_KEY = "[REDACTED]"')
    assert_that(user_prompt).does_not_contain(FAKE_SECRET_LINE)


def test_review_drops_the_marker_finding_and_records_scrubbing() -> None:
    """The marker finding is dropped and named; the real findings survive."""
    result, _calls = _run_with_marker_finding()
    payload = json.loads(json.dumps(review_result_to_dict(result=result)))

    titles = [finding.title for finding in result.findings]
    assert_that(titles).does_not_contain(_MARKER_TITLE)
    assert_that(titles).contains("Credential committed to the repository")
    assert_that(payload["findings_dropped_by_reason"]["scrubbed_line"]).is_equal_to(1)
    assert_that(payload["findings_dropped_scrubbed_line"]).is_equal_to(
        [{"file": TEXT_FILE, "line": 3, "title": _MARKER_TITLE}],
    )
    assert_that(payload["metadata"]["scrubbed_files"]).is_equal_to(
        [{"path": TEXT_FILE, "redactions": 1}],
    )
