"""Scrubbed lines must not become findings, and scrubbing is recorded (#3485).

A finding on a line the secret scrubber rewrote is dropped when its claim
rests on the ``[REDACTED]`` replacement (an undefined name, a placeholder,
broken syntax); a finding that only quotes the scrubbed code, or a security
finding, is kept. Every drop is named with a scrubbed title. The end-to-end
tests replay a stubbed model through ``run_review`` (no live call) for both
the built-in chunks and a custom-agent-only review. Credential-shaped values
are built at runtime so no committed literal trips a secret scanner.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from assertpy import assert_that
from loguru import logger

from lintro.ai.config import AIConfig
from lintro.ai.enums import AITransport
from lintro.ai.providers.capabilities import ProviderCapabilities
from lintro.ai.providers.response import AIResponse
from lintro.ai.review.custom_agents import parse_custom_agent
from lintro.ai.review.diff_gate import DiffGate, DiffGateCounts, hunks_from_diff
from lintro.ai.review.enums.changed_file_status import ChangedFileStatus
from lintro.ai.review.models.changed_file import ChangedFile
from lintro.ai.review.models.review_context import ReviewContext
from lintro.ai.review.models.review_finding import ReviewFinding, Severity
from lintro.ai.review.models.review_result import ReviewResult
from lintro.ai.review.models.scrubbed_file import ScrubbedFile
from lintro.ai.review.orchestrator import run_review
from lintro.ai.review.output import review_result_to_dict
from lintro.ai.review.prompt_redaction import scrubbed_files
from lintro.ai.review.scrubbed_lines import ScrubbedLineDrop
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

#: A password-shaped value, assembled so no literal is committed.
_PW = "hun" + "ter" + "2xyz"
_PATH = "src/db.py"
_DIFF = f"""diff --git a/{_PATH} b/{_PATH}
index 1111111..2222222 100644
--- a/{_PATH}
+++ b/{_PATH}
@@ -1,2 +1,5 @@
 parts = urlsplit(url)
+password = parts.password
+password = "{_PW}"
+if password:
     connect(password)
"""
#: The new-file line holding the scrubbed literal.
_SCRUBBED_LINE = 3
#: A one-line hunk that adds only the scrubbed assignment, at line 3.
_ONE_LINE_DIFF = f"""diff --git a/{_PATH} b/{_PATH}
--- a/{_PATH}
+++ b/{_PATH}
@@ -2,0 +3 @@
+password = "{_PW}"
"""

#: The reviewer's placeholder-dependent finding, with no marker in its text.
_PLACEHOLDER_CLAIM = {
    "title": "Missing assignment on this line",
    "description": "Invalid syntax here raises NameError on use.",
    "cause": "The right side is a placeholder, so the variable is never initialized.",
}


def _finding(
    *,
    line: int,
    category: str = "logic-bug",
    title: str = "password is assigned [REDACTED], an undefined name",
    description: str = "The model read the marker as code.",
    cause: str = "",
) -> ReviewFinding:
    """Build a finding on the fixture file.

    Args:
        line: The line the finding cites.
        category: The finding category.
        title: The finding title.
        description: The finding description.
        cause: The finding cause.

    Returns:
        The finding.
    """
    return ReviewFinding(
        severity=Severity.P2,
        category=category,
        file=_PATH,
        line=line,
        title=title,
        description=description,
        cause=cause,
        fix="Define the name.",
        confidence="high",
    )


@pytest.fixture
def info_log() -> Iterator[list[str]]:
    """Capture INFO-level log messages for the duration of a test.

    Yields:
        list[str]: The list the captured messages are appended to.
    """
    messages: list[str] = []
    handler = logger.add(messages.append, format="{message}", level="INFO")
    yield messages
    logger.remove(handler)


def test_hunks_record_the_lines_the_scrubber_rewrites() -> None:
    """Only the literal assignment is a scrubbed line; code assignments are not."""
    hunks = hunks_from_diff(diff=_DIFF)

    assert_that(hunks[_PATH].scrubbed_lines).is_equal_to(
        frozenset({_SCRUBBED_LINE}),
    )


@pytest.mark.parametrize(
    "finding",
    [
        _finding(line=_SCRUBBED_LINE),
        _finding(line=_SCRUBBED_LINE, **_PLACEHOLDER_CLAIM),
        _finding(
            line=_SCRUBBED_LINE,
            title="`[REDACTED]` is not valid Python",
            description="P2 because the module fails to import.",
        ),
    ],
    ids=["marker-undefined", "placeholder-claim-without-marker", "marker-subject"],
)
def test_claim_resting_on_the_placeholder_is_dropped_and_named(
    finding: ReviewFinding,
) -> None:
    """A claim the replaced literal could not support is dropped and recorded.

    Args:
        finding: A finding whose claim rests on the replacement.
    """
    gate = DiffGate(hunks=hunks_from_diff(diff=_DIFF))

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
        _finding(
            line=_SCRUBBED_LINE,
            title="Literal overwrites the password parsed from the URL",
            description=(
                'P2 because `password = "[REDACTED]"` replaces the value read '
                "from parts.password on the line before."
            ),
        ),
        _finding(
            line=_SCRUBBED_LINE,
            title="Logs the unredacted password",
            description="The value reaches the debug log in clear text.",
        ),
        _finding(
            line=4,
            title="`password` may be undefined here",
            description="NameError when the branch runs first.",
        ),
    ],
    ids=[
        "security-on-scrubbed-line",
        "overwrite-quoting-sanitized-code",
        "unredacted-word",
        "undefined-claim-on-unscrubbed-next-line",
    ],
)
def test_finding_not_resting_on_the_placeholder_is_kept(
    finding: ReviewFinding,
) -> None:
    """A real defect on or next to a scrubbed line survives the gate.

    Args:
        finding: A finding the gate must keep.
    """
    gate = DiffGate(hunks=hunks_from_diff(diff=_DIFF))

    kept = gate.apply(findings=(finding,))

    assert_that(kept).is_equal_to((finding,))
    assert_that(gate.counts).is_equal_to(DiffGateCounts())


def test_finding_reanchored_onto_a_scrubbed_line_is_judged_there() -> None:
    """A finding moved onto the scrubbed line by the gate is checked at that line."""
    gate = DiffGate(hunks=hunks_from_diff(diff=_ONE_LINE_DIFF))

    kept = gate.apply(findings=(_finding(line=4, **_PLACEHOLDER_CLAIM),))

    assert_that(kept).is_empty()
    assert_that([drop.line for drop in gate.counts.scrubbed_line]).is_equal_to([3])


def test_drop_title_and_log_are_scrubbed(info_log: list[str]) -> None:
    """A credential the model echoed in its title is not recorded or logged.

    Args:
        info_log: Captured INFO messages.
    """
    title = f'[REDACTED] placeholder instead of password = "{_PW}"'
    gate = DiffGate(hunks=hunks_from_diff(diff=_DIFF))

    gate.apply(findings=(_finding(line=_SCRUBBED_LINE, title=title),))

    recorded = gate.counts.scrubbed_line[0].title
    assert_that(recorded).is_equal_to(
        '[REDACTED] placeholder instead of password = "[REDACTED]"',
    )
    logged = "\n".join(info_log)
    assert_that(logged).contains(recorded)
    assert_that(logged).does_not_contain(_PW)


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


def test_scrubbed_files_reads_a_crlf_diff() -> None:
    """A CRLF diff still names its files."""
    crlf = _DIFF.replace("\n", "\r\n")

    assert_that(scrubbed_files(diffs=[crlf])).is_equal_to(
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


def _response(*, payload: dict[str, Any]) -> AIResponse:
    """Wrap a payload as the stubbed provider's response.

    Args:
        payload: The JSON payload the model "answers".

    Returns:
        The provider response.
    """
    return AIResponse(
        content=dump_json(value=payload),
        model="stub-model",
        input_tokens=10,
        output_tokens=10,
        cost_estimate=0.0,
        provider="stub-provider",
    )


def _builtin_run(
    *,
    extra: list[dict[str, Any]],
) -> tuple[ReviewResult, list[dict[str, Any]]]:
    """Run the golden fixture review with extra findings on chunk 1.

    Args:
        extra: Raw findings the stubbed model adds to its chunk-1 answer.

    Returns:
        The review result and every captured ``call_ai`` keyword set.
    """
    calls: list[dict[str, Any]] = []
    first = load_payload(name="chunk_1.json")
    first["findings"] = [*first["findings"], *extra]

    async def _replay(*, user_prompt: str, budget: Any = None, **kwargs: Any) -> Any:
        """Answer a chunk call with the fixed payload for that chunk.

        Args:
            user_prompt: The prompt the orchestrator built.
            budget: The run's cost budget, charged with the response.
            **kwargs: Remaining ``call_ai`` arguments, captured for asserts.

        Returns:
            The stubbed provider response.
        """
        calls.append({"user_prompt": user_prompt, **kwargs})
        payload = (
            load_payload(name="chunk_2.json") if RENAMED_FROM in user_prompt else first
        )
        response = _response(payload=payload)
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


def _raw(*, title: str, description: str, cause: str = "") -> dict[str, Any]:
    """Build a raw P2 logic-bug finding on the fixture's scrubbed line 3.

    Args:
        title: Finding title.
        description: Finding description.
        cause: Finding cause.

    Returns:
        The raw finding mapping.
    """
    return {
        "severity": "P2",
        "category": "logic-bug",
        "file": TEXT_FILE,
        "line": 3,
        "title": title,
        "description": description,
        "cause": cause,
        "fix": "Define the name.",
        "confidence": "high",
    }


def test_review_prompt_explains_the_marker_and_keeps_the_key() -> None:
    """The system prompt explains [REDACTED]; the diff keeps the assignment's key."""
    _result, calls = _builtin_run(extra=[])
    chunk_calls = [call for call in calls if TEXT_FILE in call["user_prompt"]]

    assert_that(chunk_calls).is_not_empty()
    system_prompt = str(chunk_calls[0].get("system_prompt"))
    assert_that(system_prompt).contains("The `[REDACTED]` marker")
    assert_that(system_prompt).contains("it is not code")
    user_prompt = chunk_calls[0]["user_prompt"]
    assert_that(user_prompt).contains('+API_KEY = "[REDACTED]"')
    assert_that(user_prompt).does_not_contain(FAKE_SECRET_LINE)


def test_review_drops_placeholder_claims_and_keeps_real_findings() -> None:
    """A placeholder claim is dropped and named; quoting and security findings stay."""
    overwrite = _raw(
        title="Constant overwrites the configured key",
        description='P2 because `API_KEY = "[REDACTED]"` shadows the env value.',
    )
    result, _calls = _builtin_run(
        extra=[_raw(**_PLACEHOLDER_CLAIM), overwrite],
    )
    payload = json.loads(json.dumps(review_result_to_dict(result=result)))

    titles = [finding.title for finding in result.findings]
    assert_that(titles).does_not_contain(_PLACEHOLDER_CLAIM["title"])
    assert_that(titles).contains(overwrite["title"])
    assert_that(titles).contains("Credential committed to the repository")
    assert_that(payload["findings_dropped_by_reason"]["scrubbed_line"]).is_equal_to(1)
    assert_that(payload["findings_dropped_scrubbed_line"]).is_equal_to(
        [{"file": TEXT_FILE, "line": 3, "title": _PLACEHOLDER_CLAIM["title"]}],
    )
    assert_that(payload["metadata"]["scrubbed_files"]).is_equal_to(
        [{"path": TEXT_FILE, "redactions": 1}],
    )


# -- custom-agent-only review --------------------------------------------------

_AGENT_TEXT = """---
name: config-check
description: Checks connection settings
include:
  - "src/**/*.py"
---

Report connection-setting defects.
"""
_APP_PATH = "src/app.py"


def _custom_only_run(*, tmp_path: Path, crlf: bool) -> ReviewResult:
    """Run a custom-agent-only review whose model reports the marker as a bug.

    Args:
        tmp_path: Directory the agent file is parsed from.
        crlf: Whether the diff uses CRLF line endings.

    Returns:
        The review result.
    """
    diff = (
        f"diff --git a/{_APP_PATH} b/{_APP_PATH}\n"
        f"--- a/{_APP_PATH}\n"
        f"+++ b/{_APP_PATH}\n"
        "@@ -1,2 +1,3 @@\n"
        " import db\n"
        f'+password = "{_PW}"\n'
    )
    if crlf:
        diff = diff.replace("\n", "\r\n")
    context = ReviewContext(
        base_ref="base",
        head_ref="head",
        changed_files=[
            ChangedFile(
                path=_APP_PATH,
                status=ChangedFileStatus.MODIFIED,
                additions=1,
                deletions=0,
            ),
        ],
        unified_diff=diff,
    )
    agent = parse_custom_agent(path=tmp_path / "agent.md", text=_AGENT_TEXT)
    answer = {
        "findings": [
            {
                "severity": "P2",
                "category": "logic-bug",
                "file": _APP_PATH,
                "line": 2,
                "title": "[REDACTED] is undefined",
                "description": "NameError on import.",
                "cause": "",
                "fix": "Define it.",
                "confidence": "high",
            },
        ],
    }
    with patch(
        "lintro.ai.review.custom_agent_runner.call_ai",
        return_value=_response(payload=answer),
    ):
        return run_review(
            context,
            options=ReviewSessionOptions(
                provider=_stub_provider(),
                ai_config=AIConfig(
                    enabled=True,
                    review=True,
                    transport=AITransport.API,
                ),
                checklist_items=[],
                checklist_text="",
                classifications=[],
                custom_agents=(agent,),
                run_builtin_checklist=False,
            ),
        )


@pytest.mark.parametrize("crlf", [False, True], ids=["lf", "crlf"])
def test_custom_only_review_drops_marker_findings_and_records_scrubbing(
    tmp_path: Path,
    crlf: bool,
) -> None:
    """A custom agent's marker finding is dropped and its file is listed.

    Args:
        tmp_path: Directory the agent file is parsed from.
        crlf: Whether the diff uses CRLF line endings.
    """
    result = _custom_only_run(tmp_path=tmp_path, crlf=crlf)
    payload = review_result_to_dict(result=result)

    assert_that(result.findings).is_empty()
    assert_that(payload["findings_dropped_by_reason"]["scrubbed_line"]).is_equal_to(1)
    assert_that(payload["findings_dropped_scrubbed_line"]).is_equal_to(
        [{"file": _APP_PATH, "line": 2, "title": "[REDACTED] is undefined"}],
    )
    assert_that(result.metadata.scrubbed_files).is_equal_to(
        (ScrubbedFile(path=_APP_PATH, redactions=1),),
    )
