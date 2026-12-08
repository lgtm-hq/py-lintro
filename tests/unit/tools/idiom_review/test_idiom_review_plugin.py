"""Tests for the idiom-review tool plugin.

The AI provider is always mocked; no test requires live API access.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

import lintro.ai.availability as availability_module
import lintro.ai.providers as providers_module
import lintro.tools.idiom_review.engine as engine_module
from lintro.ai.config import AIConfig
from lintro.ai.exceptions import AIAuthenticationError
from lintro.ai.provider_enum import AIProvider
from lintro.config.lintro_config import LintroConfig
from lintro.parsers.idiom_review.idiom_review_issue import IdiomReviewIssue
from lintro.plugins.registry import ToolRegistry
from lintro.tools.idiom_review.definition import IdiomReviewPlugin


def _write_py(tmp_path: Path) -> str:
    src = tmp_path / "sample.py"
    src.write_text("found = False\nfor x in items:\n    found = True\n")
    return str(tmp_path)


def test_plugin_is_registered() -> None:
    """The plugin registers under its hyphenated name."""
    tool = ToolRegistry.get("idiom-review")

    assert_that(tool).is_instance_of(IdiomReviewPlugin)


def test_definition_metadata() -> None:
    """Definition matches the documented contract."""
    definition = IdiomReviewPlugin().definition

    assert_that(definition.name).is_equal_to("idiom-review")
    assert_that(definition.can_fix).is_false()
    assert_that(definition.version_command).is_none()
    assert_that(definition.file_patterns).contains("*.py")
    assert_that(definition.default_options["enabled"]).is_false()
    # Advisory: runs under 'lintro review', never under 'chk' (#1308).
    assert_that(definition.is_advisory).is_true()


def test_disabled_by_default_skips(tmp_path: Path) -> None:
    """With no opt-in, check() is a no-op skip."""
    result = IdiomReviewPlugin().check([_write_py(tmp_path)], {})

    assert_that(result.skipped).is_true()
    assert_that(result.success).is_true()
    assert_that(result.skip_reason).is_not_none().contains("disabled by default")


def test_no_ai_provider_degrades_gracefully(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When no provider is available, the tool skips rather than fails."""
    monkeypatch.setattr(availability_module, "is_ai_available", lambda: False)

    result = IdiomReviewPlugin().check([_write_py(tmp_path)], {"enabled": True})

    assert_that(result.skipped).is_true()
    assert_that(result.skip_reason).is_not_none().contains("No AI provider")


class _FakeEngine:
    """Engine stub returning canned findings without any AI call."""

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        pass

    async def review_file(
        self,
        *,
        file_path: str,
        source: str,
        language: str = "python",
    ) -> list[IdiomReviewIssue]:
        """Return canned per-file findings.

        Args:
            file_path: Path recorded on each finding.
            source: Ignored source text.
            language: Ignored target language.

        Returns:
            Two canned findings of differing confidence.
        """
        return [
            IdiomReviewIssue(
                file=file_path,
                line=1,
                message="Prefer any()",
                code="idiom/python/prefer-any",
                severity="WARNING",
                confidence="high",
            ),
            IdiomReviewIssue(
                file=file_path,
                line=2,
                message="Minor idiom",
                code="idiom/python/minor",
                severity="HINT",
                confidence="low",
            ),
        ]

    async def review_duplication(
        self,
        _signatures: object,
    ) -> list[IdiomReviewIssue]:
        """Return no duplication findings.

        Args:
            _signatures: Ignored signature list.

        Returns:
            An empty list.
        """
        return []


def _patch_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(availability_module, "is_ai_available", lambda: True)
    monkeypatch.setattr(
        providers_module,
        "get_provider",
        lambda _cfg, **_kwargs: object(),
    )
    monkeypatch.setattr(engine_module, "IdiomReviewEngine", _FakeEngine)


def test_enabled_with_mocked_engine_reports_issues(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Opted-in with a mocked engine, findings surface in the result."""
    _patch_engine(monkeypatch)

    result = IdiomReviewPlugin().check(
        [_write_py(tmp_path)],
        {"enabled": True, "min_confidence": "low"},
    )

    assert_that(result.skipped).is_false()
    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(2)
    assert_that(result.inspected_files).is_true()


@pytest.mark.parametrize("readable", [False, True])
@pytest.mark.parametrize("mode", ["per-file", "duplication"])
def test_unreadable_sources_do_not_claim_review_coverage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    readable: bool,
    mode: str,
) -> None:
    """Unreadable files are not reviewed, even when discovery selected them.

    Args:
        tmp_path: Isolated directory with invalid UTF-8 input.
        monkeypatch: Installs the local AI engine double.
        readable: Whether another source can actually be reviewed.
        mode: Per-file or cross-file signature review.
    """
    _patch_engine(monkeypatch)
    (tmp_path / "broken.py").write_bytes(b"\xff")
    if readable:
        (tmp_path / "readable.py").write_text("value = 1\n")
    result = IdiomReviewPlugin().check([str(tmp_path)], {"enabled": True, "mode": mode})
    assert_that(result.inspected_files).is_equal_to(readable)
    assert_that(result.issues_count).is_equal_to(
        1 if readable and mode == "per-file" else 0,
    )


def test_engine_is_built_from_the_raw_ai_mapping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tool resolves ``LintroConfig.ai`` (a raw mapping) into an AIConfig.

    Issue #724 PR 3 turned ``LintroConfig.ai`` into a plain dict, so the tool
    must go through the AI facade before reading provider and budget settings.

    Args:
        tmp_path: Temporary directory holding the sample module.
        monkeypatch: pytest monkeypatch fixture.
    """
    recorded: dict[str, Any] = {}

    class _RecordingEngine(_FakeEngine):
        def __init__(self, *args: object, **kwargs: object) -> None:
            recorded.update(kwargs)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(availability_module, "is_ai_available", lambda: True)
    monkeypatch.setattr(providers_module, "get_provider", lambda cfg, **_kwargs: cfg)
    monkeypatch.setattr(engine_module, "IdiomReviewEngine", _RecordingEngine)
    monkeypatch.setattr(
        IdiomReviewPlugin,
        "_get_lintro_config",
        lambda _self: LintroConfig(
            ai={"enabled": True, "lint": True, "max_cost_usd": 2.5, "cache_ttl": 99},
        ),
    )

    IdiomReviewPlugin().check(
        [_write_py(tmp_path)],
        {"enabled": True, "min_confidence": "low"},
    )

    assert_that(recorded["ai_config"]).is_instance_of(AIConfig)
    assert_that(recorded["ai_config"].max_cost_usd).is_equal_to(2.5)
    assert_that(recorded["budget"].max_cost_usd).is_equal_to(2.5)
    assert_that(recorded["cache_ttl"]).is_equal_to(99)


def test_unset_provider_fails_before_the_engine(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An enabled run with no provider fails closed at construction."""
    monkeypatch.setattr(availability_module, "is_ai_available", lambda: True)
    monkeypatch.setattr(
        IdiomReviewPlugin,
        "_get_lintro_config",
        lambda _self: LintroConfig(
            ai={"enabled": True, "lint": True},
        ),
    )

    result = IdiomReviewPlugin().check(
        [_write_py(tmp_path)],
        {"enabled": True, "min_confidence": "low"},
    )

    assert_that(result.success).is_false()
    assert_that(result.skipped).is_false()
    assert_that(result.output).is_not_none().contains("ai.provider is required")
    assert_that(result.output).is_not_none().contains("`ai.provider` in config")
    assert_that(result.output).is_not_none().contains("LINTRO_AI_PROVIDER")
    assert_that(result.output).is_not_none().contains("--provider")
    assert_that(result.metadata).is_equal_to(
        {"advisory_error": "provider_required"},
    )

    from lintro.utils.execution.advisory import advisory_tools_errored

    assert_that(advisory_tools_errored([result])).is_true()


def test_check_uses_injected_ai_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A CLI-resolved AIConfig in options wins over LintroConfig.ai."""
    recorded: dict[str, Any] = {}

    class _RecordingEngine(_FakeEngine):
        def __init__(self, *args: object, **kwargs: object) -> None:
            recorded.update(kwargs)
            super().__init__(*args, **kwargs)

    injected = AIConfig(provider=AIProvider.OPENAI, max_cost_usd=7.5)
    monkeypatch.setattr(availability_module, "is_ai_available", lambda: True)
    monkeypatch.setattr(providers_module, "get_provider", lambda cfg, **_kwargs: cfg)
    monkeypatch.setattr(engine_module, "IdiomReviewEngine", _RecordingEngine)
    monkeypatch.setattr(
        IdiomReviewPlugin,
        "_get_lintro_config",
        lambda _self: LintroConfig(ai={"enabled": True, "lint": True}),
    )

    IdiomReviewPlugin().check(
        [_write_py(tmp_path)],
        {"enabled": True, "ai_config": injected},
    )

    assert_that(recorded["ai_config"]).is_equal_to(injected)
    assert_that(recorded["ai_config"].provider).is_equal_to(AIProvider.OPENAI)


def test_min_confidence_filters_low_findings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A high min_confidence drops lower-confidence findings."""
    _patch_engine(monkeypatch)

    result = IdiomReviewPlugin().check(
        [_write_py(tmp_path)],
        {"enabled": True, "min_confidence": "high"},
    )

    assert_that(result.issues_count).is_equal_to(1)
    issues = [i for i in (result.issues or []) if isinstance(i, IdiomReviewIssue)]
    assert_that([i.confidence for i in issues]).is_equal_to(["high"])


def test_ai_error_degrades_gracefully(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Provider errors (e.g. depleted credits) skip instead of crashing."""
    monkeypatch.setattr(availability_module, "is_ai_available", lambda: True)
    monkeypatch.setattr(
        providers_module,
        "get_provider",
        lambda _cfg, **_kwargs: object(),
    )

    class _RaisingEngine(_FakeEngine):
        async def review_file(self, **_kwargs: object) -> list[IdiomReviewIssue]:
            """Fail as a provider with depleted credits would.

            Args:
                **_kwargs: Ignored keyword arguments.

            Returns:
                Never returns.

            Raises:
                AIAuthenticationError: Always.
            """
            raise AIAuthenticationError("no credits")

    monkeypatch.setattr(engine_module, "IdiomReviewEngine", _RaisingEngine)

    result = IdiomReviewPlugin().check(
        [_write_py(tmp_path)],
        {"enabled": True},
    )

    assert_that(result.skipped).is_true()
    assert_that(result.skip_reason).is_not_none().contains("AI provider error")


def test_fix_raises_not_implemented() -> None:
    """idiom-review is a reporter and cannot fix."""
    assert_that(IdiomReviewPlugin().fix).raises(NotImplementedError).when_called_with(
        [],
        {},
    )


def test_invalid_mode_fails_loudly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A typo'd mode fails with a clear message instead of silent success."""
    _patch_engine(monkeypatch)

    result = IdiomReviewPlugin().check(
        [_write_py(tmp_path)],
        {"enabled": True, "mode": "bothh"},
    )

    assert_that(result.success).is_false()
    assert_that(result.skipped).is_false()
    assert_that(result.output).is_not_none().contains("invalid mode")
    assert_that(result.output).is_not_none().contains("bothh")


def test_invalid_max_files_string_fails_loudly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-numeric max_files fails cleanly instead of crashing the run."""
    _patch_engine(monkeypatch)

    result = IdiomReviewPlugin().check(
        [_write_py(tmp_path)],
        {"enabled": True, "max_files": "abc"},
    )

    assert_that(result.success).is_false()
    assert_that(result.output).is_not_none().contains("invalid max_files")


def test_zero_max_files_rejected_not_unlimited(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """max_files=0 is a config error, not a request to review every file."""
    _patch_engine(monkeypatch)

    result = IdiomReviewPlugin().check(
        [_write_py(tmp_path)],
        {"enabled": True, "max_files": 0},
    )

    assert_that(result.success).is_false()
    assert_that(result.output).is_not_none().contains("invalid max_files")
