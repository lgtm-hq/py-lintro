"""End-to-end tests for the ``lintro_review`` MCP tool.

Every call goes through a real :class:`mcp.client.Client` over in-memory
streams, so the schema validation, the workspace path guard, and the error
envelope under test are the ones the stdio server actually applies.

The AI provider is always mocked. Since #2300 the handler reaches the
orchestrator through ``lintro.ai.review.preparation.execute_review``, so the
orchestrator is stubbed at ``lintro.ai.review.preparation.run_review`` — that
module holds the ``from``-import the shared path actually calls. The lint
helpers are stubbed on ``lintro.ai.review.preparation_resolvers`` for the same
reason: since #2301 that is the module whose globals the digest builder reads.
That keeps the tests free of
network calls, credentials, and cost while still exercising context
collection, budget resolution, and payload shaping for real.
"""

from __future__ import annotations

import subprocess  # nosec B404 - subprocess runs fixed git argv in a temp repo
from collections.abc import Awaitable, Callable
from dataclasses import fields, replace
from pathlib import Path
from typing import Any, TypeVar

import pytest
from assertpy import assert_that
from mcp.client import Client
from mcp.types import CallToolResult, Tool

from lintro.ai.review.models.review_finding import ReviewFinding, Severity
from lintro.ai.review.models.review_metadata import ReviewMetadata
from lintro.ai.review.models.review_result import ReviewResult
from lintro.ai.review.models.suggested_change import SuggestedChange
from lintro.ai.review.session import ReviewSessionOptions
from lintro.mcp.enums.mcp_error_code import McpErrorCode
from lintro.mcp.toolkits.review import (
    REVIEW_TIMEOUT_SECONDS,
    STRICTNESS_VALUES,
    build_review_toolkit,
    resolve_budget_policy,
)
from tests.unit.mcp.session_helpers import payload_from_result, run_in_memory_client

_T = TypeVar("_T")

_CONFIG = """ai:
  enabled: true
  review: true
  provider: anthropic
  model: test-model
  max_cost_usd: 1.0
"""

_CONFIG_REVIEW_OFF = """ai:
  enabled: true
  review: false
  provider: anthropic
"""

_CONFIG_NO_PROVIDER = """ai:
  enabled: true
  review: true
"""


def _run_session(
    *,
    workspace: Path,
    check: Callable[[Client], Awaitable[_T]],
) -> _T:
    """Run ``check`` against a connected in-memory MCP client.

    Args:
        workspace: Workspace root for the server under test.
        check: Async callback receiving an initialized client.

    Returns:
        Whatever ``check`` returns.
    """
    return run_in_memory_client(workspace=workspace, check=check)


def _payload(result: CallToolResult) -> dict[str, Any]:
    """Extract a tool result payload as a dict.

    Args:
        result: The ``CallToolResult`` returned by ``client.call_tool``.

    Returns:
        The payload the server sent.
    """
    return payload_from_result(result)


def _call(
    *,
    workspace: Path,
    arguments: dict[str, Any],
) -> tuple[CallToolResult, dict[str, Any]]:
    """Call ``lintro_review`` and return its raw result and decoded payload.

    Args:
        workspace: Workspace root for the server under test.
        arguments: Tool arguments.

    Returns:
        The ``CallToolResult`` and its payload.
    """

    async def _check(
        session: Client,
    ) -> tuple[CallToolResult, dict[str, Any]]:
        result = await session.call_tool(
            name="lintro_review",
            arguments=arguments,
        )
        return result, _payload(result)

    return _run_session(workspace=workspace, check=_check)


def _git(*args: str, cwd: Path) -> None:
    """Run one git command in ``cwd``, failing loudly.

    Args:
        *args: Git arguments.
        cwd: Directory to run in.
    """
    subprocess.run(  # nosec B603 B607 - fixed git argv against a temp repo
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


class _FakeProvider:
    """Stand-in provider that never issues a call.

    Attributes:
        name: Provider identifier used by the error taxonomy.
        model_name: Model identifier reported in run metadata.
    """

    name = "anthropic"
    model_name = "test-model"


def _metadata(
    *,
    partial: bool = False,
    stopped_reason: str = "",
    chunks_reviewed: int = 1,
) -> ReviewMetadata:
    """Build review metadata for a stubbed run.

    Args:
        partial: Whether the run stopped before every chunk was reviewed.
        stopped_reason: Why it stopped.
        chunks_reviewed: Chunks actually reviewed.

    Returns:
        ReviewMetadata: Metadata for the stubbed result.
    """
    return ReviewMetadata(
        model="test-model",
        provider="anthropic",
        context_window=200000,
        depth=1,
        chunks_total=2,
        chunks_current=chunks_reviewed,
        files_reviewed=1,
        files_total=1,
        checklist_items=3,
        token_usage={"prompt": 10, "completion": 5, "total": 15},
        cost_estimate_usd=0.25,
        base_ref="main",
        head_ref="HEAD",
        timestamp="2026-08-01T00:00:00+00:00",
        partial=partial,
        chunks_reviewed=chunks_reviewed,
        stopped_reason=stopped_reason,
        duration_seconds=12.5,
        phase_timings={
            "context_collection": 0.1,
            "provider": 12.0,
            "parse_merge": 0.4,
        },
    )


def _result(
    *,
    partial: bool = False,
    stopped_reason: str = "",
    chunks_reviewed: int = 1,
) -> ReviewResult:
    """Build a stubbed review result carrying one finding.

    Args:
        partial: Whether the run stopped early.
        stopped_reason: Why it stopped.
        chunks_reviewed: Chunks actually reviewed.

    Returns:
        ReviewResult: The stubbed result.
    """
    finding = ReviewFinding(
        severity=Severity.P1,
        category="correctness",
        file="app.py",
        line=3,
        title="Unbounded loop",
        description="The loop never terminates.",
        cause="The counter is never incremented.",
        fix="Increment the counter.",
        confidence="high",
        checklist_ids=(2,),
        suggested_code="i += 1",
    )
    return ReviewResult(
        metadata=_metadata(
            partial=partial,
            stopped_reason=stopped_reason,
            chunks_reviewed=chunks_reviewed,
        ),
        summary="One blocking issue.",
        findings=(finding,),
    )


def test_finding_dict_carries_suggestion_drop_state() -> None:
    """The MCP finding payload distinguishes dropped from validated patches.

    ``suggested_code`` is the only patch carrier MCP serializes, so a finding
    that survived validation must still show it, and a dropped one must show
    the reason with the patch cleared (#2101).
    """
    from lintro.ai.review.enums.suggestion_drop_reason import SuggestionDropReason
    from lintro.mcp.toolkits.review import _finding_to_dict

    kept = _result().findings[0]
    dropped = ReviewFinding(
        severity=Severity.P2,
        category="correctness",
        file="app.py",
        line=9,
        title="Stale patch",
        description="d",
        cause="c",
        fix="f",
        confidence="high",
        suggestion_dropped=SuggestionDropReason.STALE_ANCHOR,
    )

    kept_payload = _finding_to_dict(finding=kept)
    dropped_payload = _finding_to_dict(finding=dropped)

    assert_that(kept_payload["suggested_code"]).is_equal_to("i += 1")
    assert_that(kept_payload["suggestion_dropped"]).is_equal_to("")
    assert_that(dropped_payload["suggested_code"]).is_equal_to("")
    assert_that(dropped_payload["suggestion_dropped"]).is_equal_to("stale_anchor")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Create a git workspace with one committed change to review.

    Args:
        tmp_path: Pytest-provided temporary directory.

    Returns:
        Path: The resolved workspace root, on a branch ahead of ``main``.
    """
    workspace = tmp_path.resolve()
    (workspace / ".lintro-config.yaml").write_text(_CONFIG, encoding="utf-8")
    _git("init", "--initial-branch", "main", cwd=workspace)
    _git("config", "user.email", "test@example.com", cwd=workspace)
    _git("config", "user.name", "Test", cwd=workspace)
    (workspace / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git("add", "-A", cwd=workspace)
    _git("commit", "-m", "base", cwd=workspace)
    _git("checkout", "-b", "feature", cwd=workspace)
    (workspace / "app.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
    _git("add", "-A", cwd=workspace)
    _git("commit", "-m", "change", cwd=workspace)
    return workspace


@pytest.fixture
def stub_ai(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[Any]]:
    """Make AI look available and replace the provider and the orchestrator.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        Callable: Installs a stubbed ``run_review`` and returns the list the
        session options it was called with are recorded in, flattened field by
        field so a caller can assert on one setting at a time.
    """
    import lintro.ai.availability as availability
    import lintro.ai.providers as providers
    import lintro.ai.review.preparation as preparation

    monkeypatch.setattr(availability, "is_ai_available", lambda: True)
    monkeypatch.setattr(
        providers,
        "get_provider",
        lambda config, **_kwargs: _FakeProvider(),
    )

    def install(
        *,
        result: ReviewResult | None = None,
        error: Exception | None = None,
    ) -> list[Any]:
        calls: list[Any] = []

        def _run_review(
            context: Any,
            *,
            options: ReviewSessionOptions,
        ) -> ReviewResult:
            calls.append(
                {
                    "context": context,
                    **{
                        item.name: getattr(options, item.name)
                        for item in fields(ReviewSessionOptions)
                    },
                },
            )
            if error is not None:
                raise error
            return result if result is not None else _result()

        monkeypatch.setattr(preparation, "run_review", _run_review)
        return calls

    return install


def test_review_is_listed_as_read_only_and_not_idempotent(tmp_path: Path) -> None:
    """The tool advertises the hints its cost and side-effect profile implies."""

    async def _check(session: Client) -> dict[str, Tool]:
        listed = await session.list_tools()
        return {tool.name: tool for tool in listed.tools}

    tools = _run_session(workspace=tmp_path.resolve(), check=_check)

    assert_that(tools).contains_key("lintro_review")
    hints = tools["lintro_review"].annotations
    assert hints is not None
    assert_that(hints.read_only_hint).is_true()
    assert_that(hints.destructive_hint).is_false()
    assert_that(hints.idempotent_hint).is_false()


def test_review_spec_allows_more_time_than_the_default_budget(tmp_path: Path) -> None:
    """A depth-3 review runs for minutes, so the 300s default would abort it."""
    spec = build_review_toolkit(workspace=tmp_path.resolve())[0]

    assert_that(spec.name).is_equal_to("lintro_review")
    assert_that(spec.timeout_seconds).is_equal_to(REVIEW_TIMEOUT_SECONDS)
    assert_that(spec.timeout_seconds).is_greater_than(300.0)
    assert_that(spec.path_arguments).is_equal_to(("paths",))


def test_strictness_choices_match_the_review_enum() -> None:
    """The hand-written schema enum cannot drift from ReviewStrictness."""
    from lintro.ai.review.enums.review_strictness import ReviewStrictness

    assert_that(sorted(STRICTNESS_VALUES)).is_equal_to(
        sorted(level.value for level in ReviewStrictness),
    )


def test_context_error_mapping_uses_real_error_codes() -> None:
    """Every mapped context code is a real ReviewContextErrorCode value."""
    from lintro.ai.review.enums.review_context_error_code import (
        ReviewContextErrorCode,
    )
    from lintro.mcp.toolkits import review as review_toolkit

    known = {code.value for code in ReviewContextErrorCode}
    mapped = (
        review_toolkit._INVALID_INPUT_CONTEXT_CODES
        | review_toolkit._UNAVAILABLE_CONTEXT_CODES
        | {review_toolkit._NO_CHANGES_CODE}
    )

    assert_that(known).contains(*sorted(mapped))


def test_budget_detection_matches_the_engine_stop_reason() -> None:
    """The engine's cost-cap wording is what the budget detector looks for.

    The orchestrator reports a cost-cap stop only in prose, so this pins the
    one string both sides depend on; reword it there and this fails rather than
    the tool silently reporting a capped run as a complete one.
    """
    from lintro.ai.review.session import cost_cap_reason
    from lintro.mcp.toolkits.review import _stopped_on_budget

    metadata = _metadata(partial=True, stopped_reason=cost_cap_reason(cap=1.0))

    assert_that(_stopped_on_budget(metadata=metadata)).is_true()


def test_review_rejects_a_base_combined_with_uncommitted(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """Two mutually exclusive diff modes are an input error, not a crash."""
    stub_ai()

    result, payload = _call(
        workspace=repo,
        arguments={"base": "main", "uncommitted": True},
    )

    assert_that(result.is_error).is_true()
    assert_that(payload["error"]["code"]).is_equal_to(McpErrorCode.INVALID_INPUT.value)
    assert_that(payload["error"]["detail"]).contains_entry(
        kind="context_unavailable",
        code="invalid-review-mode",
    )
    assert_that(payload["error"]["detail"]["context_error"]).is_equal_to(
        "invalid-review-mode",
    )


@pytest.mark.parametrize(
    ("requested", "configured", "effective", "clamped"),
    [
        (None, 1.0, 1.0, False),
        (0.5, None, 0.5, False),
        (0.5, 1.0, 0.5, False),
        (2.0, 1.0, 1.0, True),
        (None, None, None, False),
    ],
)
def test_budget_policy_never_raises_the_configured_ceiling(
    requested: float | None,
    configured: float | None,
    effective: float | None,
    clamped: bool,
) -> None:
    """An argument can only lower the operator's ai.max_cost_usd ceiling."""
    policy = resolve_budget_policy(requested=requested, configured=configured)

    assert_that(policy.effective_usd).is_equal_to(effective)
    assert_that(policy.clamped).is_equal_to(clamped)


def test_review_returns_findings_and_run_metadata(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """A completed review is shaped as findings plus run and budget metadata."""
    stub_ai()

    result, payload = _call(workspace=repo, arguments={"base": "main"})

    assert_that(result.is_error).is_false()
    assert_that(payload["summary"]).is_equal_to("One blocking issue.")
    # #2003: a completed, uncapped review reports full findings coverage at
    # the top level and in the run block.
    assert_that(payload["findings_coverage_complete"]).is_true()
    assert_that(payload["run"]["findings_coverage_complete"]).is_true()
    finding = payload["findings"][0]
    assert_that(finding).contains_key(
        "file",
        "line",
        "severity",
        "category",
        "title",
        "body",
        "confidence",
    )
    assert_that(finding["file"]).is_equal_to("app.py")
    assert_that(finding["severity"]).is_equal_to("P1")
    assert_that(finding["body"]).contains("The loop never terminates.")
    assert_that(finding["body"]).contains("Cause:")
    assert_that(finding["body"]).contains("Fix: Increment the counter.")

    run = payload["run"]
    assert_that(run["model"]).is_equal_to("test-model")
    assert_that(run["cost_usd"]).is_equal_to(0.25)
    assert_that(run["duration_seconds"]).is_equal_to(12.5)
    assert_that(run["phase_timings"]).is_equal_to(
        {
            "context_collection": 0.1,
            "provider": 12.0,
            "parse_merge": 0.4,
        },
    )
    assert_that(run["chunks"]).is_equal_to({"total": 2, "reviewed": 1})
    assert_that(run["partial"]).is_false()
    assert_that(payload["budget"]["exceeded"]).is_false()


def test_review_labels_the_transcript_with_its_own_command(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The MCP call site names the verb the transcript file is written under.

    ``get_provider`` defaults ``transcript_command`` to ``None``, so dropping
    the kwarg here would silently rename every MCP transcript. Asserting the
    label inside :mod:`lintro.ai.transcript` cannot catch that; only the call
    site can.

    Args:
        repo: Temporary workspace with a reviewable diff.
        stub_ai: Installs the stubbed orchestrator.
        monkeypatch: Pytest monkeypatch fixture.
    """
    import lintro.ai.providers as providers

    stub_ai()
    provider_kwargs: list[dict[str, Any]] = []

    def _record(config: Any, **kwargs: Any) -> Any:
        """Record the provider construction kwargs and return the fake.

        Args:
            config: AI config the toolkit passes positionally.
            **kwargs: Keyword arguments under test.

        Returns:
            Any: The fake provider the stub would have returned.
        """
        provider_kwargs.append(kwargs)
        return _FakeProvider()

    monkeypatch.setattr(providers, "get_provider", _record)

    result, _payload_body = _call(workspace=repo, arguments={"base": "main"})

    assert_that(result.is_error).is_false()
    assert_that(provider_kwargs[0]).contains_entry({"transcript_command": "review"})


def test_review_passes_depth_and_strictness_through(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """Requested depth and strictness reach the orchestrator unchanged."""
    calls = stub_ai()

    result, _payload_body = _call(
        workspace=repo,
        arguments={"base": "main", "depth": 3, "strictness": "focused"},
    )

    assert_that(result.is_error).is_false()
    assert_that(calls[0]["depth"]).is_equal_to(3)
    assert_that(calls[0]["sensitivity"].strictness.value).is_equal_to("focused")


def test_review_applies_the_resolved_transport_profile(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """A CLI transport profile's timeout reaches the orchestrator config.

    ``_execute_review`` is the only MCP path that resolves transport
    profiles; if ``apply_resolved_transport`` is unwired, the orchestrator
    would run a CLI review on the API-sized 60s default (#1923).
    """
    (repo / ".lintro-config.yaml").write_text(
        _CONFIG + ("  transport: cli\n  transports:\n    cli:\n      timeout: 555.0\n"),
        encoding="utf-8",
    )
    calls = stub_ai()

    result, _payload_body = _call(workspace=repo, arguments={"base": "main"})

    assert_that(result.is_error).is_false()
    assert_that(calls[0]["ai_config"].api_timeout).is_equal_to(555.0)


def test_review_clamps_the_requested_budget_to_the_configured_ceiling(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """An agent asking for more money than the config allows gets the config."""
    calls = stub_ai()

    result, payload = _call(
        workspace=repo,
        arguments={"base": "main", "max_cost_usd": 50.0},
    )

    assert_that(result.is_error).is_false()
    assert_that(calls[0]["ai_config"].max_cost_usd).is_equal_to(1.0)
    assert_that(payload["budget"]["requested_usd"]).is_equal_to(50.0)
    assert_that(payload["budget"]["configured_usd"]).is_equal_to(1.0)
    assert_that(payload["budget"]["effective_usd"]).is_equal_to(1.0)
    assert_that(payload["budget"]["clamped"]).is_true()


def test_review_honors_a_lower_requested_budget(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """A tighter per-call ceiling is handed to the review engine."""
    calls = stub_ai()

    result, payload = _call(
        workspace=repo,
        arguments={"base": "main", "max_cost_usd": 0.05},
    )

    assert_that(result.is_error).is_false()
    assert_that(calls[0]["ai_config"].max_cost_usd).is_equal_to(0.05)
    assert_that(payload["budget"]["clamped"]).is_false()


def test_review_reports_a_partial_run_without_discarding_findings(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """A cap reached mid-run still returns what was reviewed, marked partial."""
    stub_ai(
        result=_result(
            partial=True,
            stopped_reason="cost cap ($1.00) reached",
            chunks_reviewed=1,
        ),
    )

    result, payload = _call(workspace=repo, arguments={"base": "main"})

    assert_that(result.is_error).is_false()
    assert_that(payload["findings"]).is_length(1)
    assert_that(payload["run"]["partial"]).is_true()
    assert_that(payload["run"]["stopped_reason"]).contains("cost cap")
    assert_that(payload["budget"]["exceeded"]).is_true()


def test_review_reports_budget_exceeded_when_nothing_was_reviewed(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """A cap that stops the run before any chunk is a structured failure."""
    stub_ai(
        result=ReviewResult(
            metadata=_metadata(
                partial=True,
                stopped_reason="cost cap ($0.01) reached",
                chunks_reviewed=0,
            ),
            summary="",
        ),
    )

    result, payload = _call(
        workspace=repo,
        arguments={"base": "main", "max_cost_usd": 0.01},
    )

    assert_that(result.is_error).is_true()
    assert_that(payload["error"]["code"]).is_equal_to(
        McpErrorCode.BUDGET_EXCEEDED.value,
    )
    assert_that(payload["error"]["detail"]["budget"]["exceeded"]).is_true()
    assert_that(payload["error"]["detail"]["budget"]["effective_usd"]).is_equal_to(0.01)


def test_review_reports_an_empty_diff_as_a_result_not_a_failure(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """Nothing to review is an answer with the same keys as a real review."""
    calls = stub_ai()

    result, payload = _call(workspace=repo, arguments={"base": "feature"})

    assert_that(result.is_error).is_false()
    assert_that(payload["findings"]).is_empty()
    assert_that(payload["run"]).contains_key("model", "cost_usd", "chunks")
    assert_that(payload["run"]["cost_usd"]).is_equal_to(0.0)
    assert_that(calls).is_empty()


def test_review_surfaces_a_provider_failure_with_its_taxonomy(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """A failed review carries the review error contract as error detail."""
    from lintro.ai.exceptions import AIError

    stub_ai(error=AIError("401 invalid x-api-key"))

    result, payload = _call(workspace=repo, arguments={"base": "main"})

    assert_that(result.is_error).is_true()
    assert_that(payload["error"]["code"]).is_in(
        McpErrorCode.EXECUTION_ERROR.value,
        McpErrorCode.TOOL_UNAVAILABLE.value,
    )
    assert_that(payload["error"]["detail"]["review_error"]).contains_key(
        "kind",
        "provider",
        "retryable",
    )


def test_review_maps_a_too_large_diff_to_invalid_input(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """A diff-size refusal raised inside ``run_review`` is invalid input.

    The CLI byte ceiling (#1967) raises ``ReviewContextError`` after context
    collection; without the dedicated handler it would be misreported as a
    provider/execution failure instead of a size refusal the caller can fix
    with ``paths`` or the api transport.
    """
    from lintro.ai.review.enums.review_context_error_code import (
        ReviewContextErrorCode,
    )
    from lintro.ai.review.exceptions import ReviewContextError

    stub_ai(
        error=ReviewContextError(
            "diff exceeds ai.cli_max_diff_bytes",
            code=ReviewContextErrorCode.DIFF_TOO_LARGE,
        ),
    )

    result, payload = _call(workspace=repo, arguments={"base": "main"})

    assert_that(result.is_error).is_true()
    assert_that(payload["error"]["code"]).is_equal_to(
        McpErrorCode.INVALID_INPUT.value,
    )
    assert_that(payload["error"]["detail"]["context_error"]).is_equal_to(
        "diff-too-large",
    )


def test_review_only_mode_without_agents_is_invalid_input(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """``review.custom_agents: only`` with no agent file reviews nothing.

    In ``only`` mode the built-in checklist is skipped, so an empty agents
    directory would otherwise report a clean review with nothing checked. The
    MCP surface answers with ``INVALID_INPUT`` and a ``no_reviewable_work``
    reason instead, and never calls the provider.
    """
    calls = stub_ai()
    (repo / ".lintro-config.yaml").write_text(
        _CONFIG + "review:\n  custom_agents: only\n",
        encoding="utf-8",
    )
    (repo / ".lintro" / "review-agents").mkdir(parents=True)

    result, payload = _call(workspace=repo, arguments={"base": "main"})

    assert_that(result.is_error).is_true()
    assert_that(payload["error"]["code"]).is_equal_to(
        McpErrorCode.INVALID_INPUT.value,
    )
    assert_that(payload["error"]["detail"]["reason"]).is_equal_to(
        "no_reviewable_work",
    )
    assert_that(calls).is_empty()


def test_review_is_unavailable_without_the_ai_extra(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tool stays listed and explains itself instead of vanishing."""
    import lintro.ai.availability as availability

    monkeypatch.setattr(availability, "is_ai_available", lambda: False)

    result, payload = _call(workspace=repo, arguments={"base": "main"})

    assert_that(result.is_error).is_true()
    assert_that(payload["error"]["code"]).is_equal_to(
        McpErrorCode.TOOL_UNAVAILABLE.value,
    )
    assert_that(payload["error"]["detail"]["reason"]).is_equal_to("ai_unavailable")


def test_review_is_unavailable_when_provider_is_unset(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An enabled review without ``ai.provider`` is unavailable, even on empty diffs."""
    import lintro.ai.availability as availability

    monkeypatch.setattr(availability, "is_ai_available", lambda: True)
    (repo / ".lintro-config.yaml").write_text(_CONFIG_NO_PROVIDER, encoding="utf-8")

    empty_result, empty_payload = _call(workspace=repo, arguments={"base": "feature"})
    changed_result, changed_payload = _call(workspace=repo, arguments={"base": "main"})

    for result, payload in (
        (empty_result, empty_payload),
        (changed_result, changed_payload),
    ):
        assert_that(result.is_error).is_true()
        assert_that(payload["error"]["code"]).is_equal_to(
            McpErrorCode.TOOL_UNAVAILABLE.value,
        )
        assert_that(payload["error"]["detail"]["reason"]).is_equal_to(
            "provider_unavailable",
        )
        assert_that(payload["error"]["message"]).contains("ai.provider")


def test_review_is_unavailable_when_the_workspace_disables_it(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``ai.review: false`` is reported as unavailability, not a crash."""
    import lintro.ai.availability as availability

    monkeypatch.setattr(availability, "is_ai_available", lambda: True)
    (repo / ".lintro-config.yaml").write_text(_CONFIG_REVIEW_OFF, encoding="utf-8")

    result, payload = _call(workspace=repo, arguments={"base": "main"})

    assert_that(result.is_error).is_true()
    assert_that(payload["error"]["code"]).is_equal_to(
        McpErrorCode.TOOL_UNAVAILABLE.value,
    )
    assert_that(payload["error"]["detail"]["reason"]).is_equal_to("review_disabled")
    assert_that(payload["error"]["message"]).contains("LINTRO_AI_ENABLED=1")
    assert_that(payload["error"]["message"]).contains("LINTRO_AI_REVIEW=1")


def test_review_rejects_a_depth_outside_the_supported_range(repo: Path) -> None:
    """Schema validation refuses depth 4 before any provider call is made."""
    result, payload = _call(workspace=repo, arguments={"base": "main", "depth": 4})

    assert_that(result.is_error).is_true()
    assert_that(payload["error"]["code"]).is_equal_to(McpErrorCode.INVALID_INPUT.value)


def test_review_rejects_an_unknown_argument(repo: Path) -> None:
    """``--post`` has no MCP equivalent, and no argument is silently ignored."""
    result, payload = _call(workspace=repo, arguments={"post": True})

    assert_that(result.is_error).is_true()
    assert_that(payload["error"]["code"]).is_equal_to(McpErrorCode.INVALID_INPUT.value)


def test_review_rejects_a_path_outside_the_workspace(repo: Path) -> None:
    """The server's path guard covers the review tool's paths argument."""
    result, payload = _call(
        workspace=repo,
        arguments={"base": "main", "paths": ["../secrets"]},
    )

    assert_that(result.is_error).is_true()
    assert_that(payload["error"]["code"]).is_equal_to(
        McpErrorCode.WORKSPACE_VIOLATION.value,
    )


def test_review_filters_the_diff_to_the_requested_paths(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """Absolute path arguments are mapped back to repo-relative prefixes."""
    calls = stub_ai()

    result, _payload_body = _call(
        workspace=repo,
        arguments={"base": "main", "paths": ["app.py"]},
    )

    assert_that(result.is_error).is_false()
    assert_that(calls).is_length(1)
    reviewed = [file.path for file in calls[0]["context"].changed_files]
    assert_that(reviewed).is_equal_to(["app.py"])


def test_review_includes_a_lint_digest_when_asked(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``with_lint`` feeds the deterministic linters' digest into the prompt."""
    import lintro.ai.review.preparation_resolvers as resolvers

    monkeypatch.setattr(
        resolvers,
        "run_lint_on_changed_files",
        lambda **_kwargs: [],
    )
    monkeypatch.setattr(
        resolvers,
        "format_lint_results_for_prompt",
        lambda **_kwargs: "ruff: 1 issue",
    )
    calls = stub_ai()

    result, _payload_body = _call(
        workspace=repo,
        arguments={"base": "main", "with_lint": True},
    )

    assert_that(result.is_error).is_false()
    assert_that(calls[0]["lint_results"]).is_equal_to("ruff: 1 issue")


def test_review_omits_the_lint_digest_by_default(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """Without ``with_lint`` no linters run and no digest is sent."""
    calls = stub_ai()

    result, _payload_body = _call(workspace=repo, arguments={"base": "main"})

    assert_that(result.is_error).is_false()
    assert_that(calls[0]["lint_results"]).is_none()


def test_review_reports_no_changes_for_a_path_matching_nothing(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """A path filter that excludes the whole diff yields an empty result."""
    (repo / "other.py").write_text("z = 3\n", encoding="utf-8")
    calls = stub_ai()

    result, payload = _call(
        workspace=repo,
        arguments={"base": "main", "paths": ["other.py"]},
    )

    assert_that(result.is_error).is_false()
    assert_that(payload["findings"]).is_empty()
    assert_that(payload).contains_entry(outcome="no_changes", review_ran=False)
    assert_that(payload["findings_coverage_complete"]).is_false()
    assert_that(set(payload)).is_equal_to(
        {
            "summary",
            "findings",
            "run",
            "budget",
            "findings_coverage_complete",
            "outcome",
            "review_ran",
            "skipped_files",
            "detail",
        },
    )
    assert_that(payload["run"]["findings_coverage_complete"]).is_false()
    assert_that(payload["skipped_files"]).is_not_empty()
    assert_that(calls).is_empty()


def _synthesis_result(
    *,
    findings_added: int = 1,
    truncated: bool = False,
    failed: bool = False,
) -> ReviewResult:
    """Build a stubbed result for a run whose synthesis pass ran.

    The chunk finding is always left untagged and a synthesis-origin finding
    is appended only when the pass actually contributed one, so a serializer
    that stamped ``origin`` on every finding whenever ``metadata.synthesis``
    was set could not pass.

    Args:
        findings_added: Findings the pass contributed. Zero leaves the result
            carrying only the untagged chunk finding.
        truncated: Whether the pass saw less than its whole prompt input.
        failed: Whether the pass produced no usable answer.

    Returns:
        ReviewResult: A result carrying the recorded synthesis outcome.
    """
    from dataclasses import replace as dataclass_replace

    from lintro.ai.review.enums.finding_origin import FindingOrigin
    from lintro.ai.review.models.synthesis_outcome import SynthesisOutcome

    base = _result()
    chunk_finding = base.findings[0]
    synthesized = tuple(
        dataclass_replace(
            chunk_finding,
            title=f"Cross-file mismatch {index}",
            origin=FindingOrigin.SYNTHESIS,
        )
        for index in range(findings_added)
    )
    return dataclass_replace(
        base,
        findings=(chunk_finding, *synthesized),
        metadata=dataclass_replace(
            base.metadata,
            synthesis=SynthesisOutcome(
                findings_added=findings_added,
                truncated=truncated,
                failed=failed,
            ),
        ),
    )


def test_review_payload_applies_the_posting_policy_and_keeps_every_finding(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """Gated findings stay in the payload, flagged rather than dropped (#2572).

    Driven through the public tool so the handler's own policy application is
    in the path: a serializer that stamped ``posted_inline: true`` on every
    finding would fail this, and so would one that filtered the list.

    Args:
        repo: Temporary git workspace.
        stub_ai: Fixture installing a stubbed ``run_review``.
    """
    from dataclasses import replace as dataclass_replace

    base = _result()
    high = dataclass_replace(base.findings[0], severity=Severity.P2)
    low = dataclass_replace(
        high,
        title="Possibly unreachable branch",
        severity=Severity.P1,
        confidence="low",
    )
    stub_ai(result=dataclass_replace(base, findings=(high, low)))

    _result_obj, payload = _call(workspace=repo, arguments={"base": "main"})

    assert_that(payload["findings"]).is_length(2)
    assert_that(payload["findings"][0]["posted_inline"]).is_true()
    assert_that(payload["findings"][1]["posted_inline"]).is_false()
    # The gated P1 is routed to notes, so only the inline P2 decides the verdict.
    assert_that(payload["readiness_verdict"]).is_equal_to("changes_requested")


def test_review_payload_omits_synthesis_keys_on_a_default_run(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """A run without the pass is byte-identical to one from before it existed.

    Args:
        repo: Temporary git workspace.
        stub_ai: Fixture installing a stubbed ``run_review``.
    """
    stub_ai(result=_result())

    _result_obj, payload = _call(workspace=repo, arguments={"base": "main"})

    assert_that(payload).does_not_contain_key("synthesis")
    assert_that(payload["findings"][0]).does_not_contain_key("origin")


def test_review_payload_carries_synthesis_origin_and_block(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """Provenance and the pass outcome survive the whole handler (#2269).

    Driven through the public tool rather than the serializers so the patch
    validation the handler runs first is in the path too: a rewrite there that
    rebuilt findings without ``origin`` would fail this.

    Args:
        repo: Temporary git workspace.
        stub_ai: Fixture installing a stubbed ``run_review``.
    """
    stub_ai(result=_synthesis_result(truncated=True))

    _result_obj, payload = _call(workspace=repo, arguments={"base": "main"})

    # A mixed list: the chunk finding keeps no origin, only the synthesized
    # one carries it, so a blanket stamp cannot pass.
    assert_that(payload["findings"][0]).does_not_contain_key("origin")
    assert_that(payload["findings"][1]["origin"]).is_equal_to("synthesis")
    assert_that(payload["synthesis"]).contains_entry(
        {"enabled": True},
        {"findings_added": 1},
        {"truncated": True},
        {"failed": False},
        {"duplicates_merged": 0},
        {"narrative_missing": False},
    )
    # #2702: the record names what the prompt was fitted to and how big it was.
    assert_that(payload["synthesis"]).contains_key(
        "input_tokens",
        "output_tokens",
        "output_limit_tokens",
        "input_budget_tokens",
        "prompt_tokens_estimated",
        "diff_files_included",
        "diff_files_total",
    )


def test_review_payload_reports_a_failed_synthesis_pass(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """A failed pass is distinguishable from one that found nothing.

    Args:
        repo: Temporary git workspace.
        stub_ai: Fixture installing a stubbed ``run_review``.
    """
    stub_ai(result=_synthesis_result(findings_added=0, failed=True))

    _result_obj, payload = _call(workspace=repo, arguments={"base": "main"})

    assert_that(payload["synthesis"]["failed"]).is_true()
    assert_that(payload["synthesis"]["findings_added"]).is_equal_to(0)
    assert_that(payload["synthesis"]["truncated"]).is_false()
    # A pass that contributed nothing leaves every surviving finding untagged.
    for finding in payload["findings"]:
        assert_that(finding).does_not_contain_key("origin")


def test_review_payload_reports_an_empty_successful_synthesis_pass(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """A pass that found nothing is a success and tags no finding.

    The twin of the failed case: both report ``findings_added: 0``, and
    ``failed`` is the only thing that tells them apart.

    Args:
        repo: Temporary git workspace.
        stub_ai: Fixture installing a stubbed ``run_review``.
    """
    stub_ai(result=_synthesis_result(findings_added=0, failed=False))

    _result_obj, payload = _call(workspace=repo, arguments={"base": "main"})

    assert_that(payload["synthesis"]["failed"]).is_false()
    assert_that(payload["synthesis"]["findings_added"]).is_equal_to(0)
    for finding in payload["findings"]:
        assert_that(finding).does_not_contain_key("origin")


def test_a_provider_that_fails_to_build_releases_the_prepared_tree(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The PR head tree (#2733) does not outlive a provider construction error."""
    import lintro.ai.availability as availability
    import lintro.ai.providers as providers
    import lintro.ai.review.preparation as preparation
    from lintro.ai.review.pr_head import PrHeadWorktree

    monkeypatch.setattr(availability, "is_ai_available", lambda: True)
    tree = tmp_path / "head-tree"
    tree.mkdir()
    real_prepare = preparation.prepare_review

    def _prepare_with_tree(request: Any, *, resolved: Any) -> Any:
        prepared = real_prepare(request, resolved=resolved)
        return replace(
            prepared,
            context=replace(
                prepared.context,
                head_worktree=PrHeadWorktree(
                    path=str(tree),
                    repo_root="",
                    head_oid="",
                ),
            ),
        )

    monkeypatch.setattr(preparation, "prepare_review", _prepare_with_tree)

    def _boom(config: Any, **_kwargs: Any) -> Any:
        raise ValueError("no provider")

    monkeypatch.setattr(providers, "get_provider", _boom)

    result, _payload_body = _call(workspace=repo, arguments={"base": "main"})

    assert_that(result.is_error).is_true()
    assert_that(tree.exists()).is_false()


def test_review_payload_findings_carry_a_stable_finding_id(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """Every MCP finding carries ``finding_id`` = ``<fingerprint>#<ordinal>`` (#2627)."""
    result = _result()
    stub_ai(result=result)

    _result_obj, payload = _call(workspace=repo, arguments={"base": "main"})

    ids = [item["finding_id"] for item in payload["findings"]]
    assert_that(ids).is_length(len(result.findings))
    for finding_id in ids:
        fingerprint, _, ordinal = finding_id.partition("#")
        assert_that(fingerprint).is_length(16)
        assert_that(int(ordinal)).is_greater_than_or_equal_to(1)


def test_review_payload_narrows_a_too_wide_suggestion_to_its_block(
    repo: Path,
    stub_ai: Callable[..., list[Any]],
) -> None:
    """A same-start, too-wide change reaches the payload narrowed (#2921).

    ``app.py`` at head is ``x = 1`` / ``y = 2``. The model names lines 1-2 but
    its ``before`` block is ``x = 1`` alone, so validation against the real
    file at head narrows the change to line 1 and serializes its replacement
    as ``suggested_code``. Before the fix the wide range was kept untouched and
    the payload carried no patch at all.
    """
    finding = ReviewFinding(
        severity=Severity.P2,
        category="correctness",
        file="app.py",
        line=1,
        title="Wrong initial value",
        description="x starts too low.",
        cause="Off by nine.",
        fix="Start x at 10.",
        confidence="high",
        suggested_change=SuggestedChange(
            start_line=1,
            end_line=2,
            replacement="x = 10",
            before="x = 1",
        ),
    )
    stub_ai(result=replace(_result(), findings=(finding,)))

    _result_obj, payload = _call(workspace=repo, arguments={"base": "main"})

    emitted = payload["findings"][0]
    assert_that(emitted["line"]).is_equal_to(1)
    assert_that(emitted["suggested_code"]).is_equal_to("x = 10")
    assert_that(emitted["suggestion_dropped"]).is_equal_to("")
