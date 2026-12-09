"""Tests for AI configuration."""

from __future__ import annotations

import pytest
from assertpy import assert_that
from pydantic import ValidationError

from lintro.ai.config import AIConfig
from lintro.ai.effective_config import resolve_effective_ai_config
from lintro.ai.enums import AITransport, CliBareMode
from lintro.ai.providers.anthropic.config import anthropic_settings
from lintro.ai.providers.cursor.config import cursor_settings
from lintro.ai.registry import AIProvider

# -- Defaults --------------------------------------------------------------


def test_default_config_booleans_and_provider() -> None:
    """All boolean defaults and provider are correct out of the box."""
    config = AIConfig()
    assert_that(config.enabled).is_false()
    assert_that(config.provider).is_none()
    assert_that(config.default_fix).is_false()
    assert_that(config.auto_apply).is_false()
    assert_that(config.auto_apply_safe_fixes).is_true()
    assert_that(config.validate_after_group).is_false()
    assert_that(config.show_cost_estimate).is_true()


def test_default_config_optional_fields() -> None:
    """Optional fields default to None."""
    config = AIConfig()
    assert_that(config.model).is_none()
    assert_that(config.api_key_env).is_none()


def test_cursor_trust_workspace_defaults_true() -> None:
    """Cursor workspace trust is granted by default."""
    config = AIConfig(provider=AIProvider.CURSOR)
    assert_that(cursor_settings(config).trust_workspace).is_true()


def test_cursor_trust_workspace_opt_out() -> None:
    """Cursor workspace trust can be explicitly disabled via config."""
    config = resolve_effective_ai_config(
        {"providers": {"cursor": {"trust_workspace": False}}},
    ).config
    assert_that(cursor_settings(config).trust_workspace).is_false()


def test_cli_bare_defaults_to_auto() -> None:
    """The Claude CLI bare-mode policy auto-detects by default."""
    config = AIConfig(provider=AIProvider.ANTHROPIC)
    assert_that(anthropic_settings(config).cli_bare).is_equal_to(CliBareMode.AUTO)


def test_cli_bare_accepts_explicit_override() -> None:
    """The bare-mode policy is settable from a plain config string."""
    config = resolve_effective_ai_config(
        {"providers": {"anthropic": {"cli_bare": "never"}}},
    ).config
    assert_that(anthropic_settings(config).cli_bare).is_equal_to(CliBareMode.NEVER)


def test_cli_bare_rejects_unknown_value() -> None:
    """An unrecognised bare-mode value is a config error, not a guess."""
    with pytest.raises(ValidationError):
        AIConfig(
            providers={"anthropic": {"cli_bare": "sometimes"}},  # type: ignore[dict-item]
        )


def test_default_config_numeric_fields() -> None:
    """All numeric fields have correct defaults."""
    config = AIConfig()
    assert_that(config.max_tokens).is_equal_to(4096)
    assert_that(config.max_fix_attempts).is_equal_to(20)
    assert_that(config.max_parallel_calls).is_equal_to(5)
    assert_that(config.max_retries).is_equal_to(2)
    assert_that(config.api_timeout).is_equal_to(60.0)
    assert_that(config.context_lines).is_equal_to(15)
    assert_that(config.fix_search_radius).is_equal_to(5)
    assert_that(config.retry_base_delay).is_equal_to(1.0)
    assert_that(config.retry_max_delay).is_equal_to(30.0)
    assert_that(config.retry_backoff_factor).is_equal_to(2.0)


# -- Provider constraint ---------------------------------------------------


def test_provider_anthropic() -> None:
    """Provider 'anthropic' is accepted (Pydantic coerces str to AIProvider)."""
    config = AIConfig.model_validate({"provider": "anthropic"})
    assert_that(config.provider).is_equal_to(AIProvider.ANTHROPIC)


def test_provider_openai() -> None:
    """Provider 'openai' is accepted (Pydantic coerces str to AIProvider)."""
    config = AIConfig.model_validate({"provider": "openai"})
    assert_that(config.provider).is_equal_to(AIProvider.OPENAI)


def test_provider_invalid_rejected() -> None:
    """An invalid provider string is rejected by validation."""
    with pytest.raises(ValidationError):
        AIConfig.model_validate({"provider": "gemini"})


def test_provider_optional_when_ai_disabled() -> None:
    """Disabled AI config does not require a provider."""
    config = AIConfig(enabled=False)
    assert_that(config.provider).is_none()


def test_provider_deferred_when_ai_enabled() -> None:
    """Enabled AI config may omit provider until doctor or get_provider."""
    config = AIConfig(enabled=True)
    assert_that(config.provider).is_none()


def test_provider_field_description_lists_accepted_values() -> None:
    """Schema help lists providers alphabetically from the shared helper."""
    description = AIConfig.model_fields["provider"].description
    assert_that(description).is_not_none().contains("`ai.provider` in config")
    assert_that(description).is_not_none().contains("LINTRO_AI_PROVIDER")
    assert_that(description).is_not_none().contains("--provider")
    assert_that(description).is_not_none().contains("anthropic, cursor, openai")


# -- Boolean overrides -----------------------------------------------------


def test_enabled_override() -> None:
    """Enabled can be set to True with required transport."""
    config = AIConfig(enabled=True, transport=AITransport.API)
    assert_that(config.enabled).is_true()


def test_auto_apply_override() -> None:
    """auto_apply can be toggled."""
    config = AIConfig(auto_apply=True)
    assert_that(config.auto_apply).is_true()


def test_auto_apply_safe_fixes_override() -> None:
    """auto_apply_safe_fixes can be disabled."""
    config = AIConfig(auto_apply_safe_fixes=False)
    assert_that(config.auto_apply_safe_fixes).is_false()


def test_default_fix_override() -> None:
    """default_fix can be enabled."""
    config = AIConfig(default_fix=True)
    assert_that(config.default_fix).is_true()


def test_validate_after_group_override() -> None:
    """validate_after_group can be enabled."""
    config = AIConfig(validate_after_group=True)
    assert_that(config.validate_after_group).is_true()


# -- String fields ---------------------------------------------------------


def test_custom_model() -> None:
    """Custom model string is stored correctly."""
    config = AIConfig(model="gpt-4-turbo")
    assert_that(config.model).is_equal_to("gpt-4-turbo")


def test_custom_api_key_env() -> None:
    """Custom api_key_env is stored correctly."""
    config = AIConfig(api_key_env="MY_API_KEY")
    assert_that(config.api_key_env).is_equal_to("MY_API_KEY")


# -- Numeric field boundary values (parametrized) --------------------------


@pytest.mark.parametrize(
    ("field_name", "valid_value", "expected"),
    [
        ("max_tokens", 1, 1),
        ("max_tokens", 128000, 128000),
        ("max_parallel_calls", 1, 1),
        ("max_parallel_calls", 20, 20),
        ("max_retries", 0, 0),
        ("max_retries", 10, 10),
        ("api_timeout", 1.0, 1.0),
        ("api_timeout", 300.0, 300.0),
        ("context_lines", 1, 1),
        ("context_lines", 100, 100),
        ("fix_search_radius", 1, 1),
        ("fix_search_radius", 50, 50),
        ("retry_base_delay", 0.1, 0.1),
        ("retry_max_delay", 1.0, 1.0),
        ("retry_backoff_factor", 1.0, 1.0),
    ],
    ids=[
        "max_tokens=1",
        "max_tokens=128000",
        "max_parallel_calls=1",
        "max_parallel_calls=20",
        "max_retries=0",
        "max_retries=10",
        "api_timeout=1.0",
        "api_timeout=300.0",
        "context_lines=1",
        "context_lines=100",
        "fix_search_radius=1",
        "fix_search_radius=50",
        "retry_base_delay=0.1",
        "retry_max_delay=1.0",
        "retry_backoff_factor=1.0",
    ],
)
def test_numeric_field_accepts_valid_value(
    field_name: str,
    valid_value: int | float,
    expected: int | float,
) -> None:
    """Numeric field {field_name} accepts value {valid_value}."""
    config = AIConfig.model_validate({field_name: valid_value})
    assert_that(getattr(config, field_name)).is_equal_to(expected)


@pytest.mark.parametrize(
    ("field_name", "invalid_value"),
    [
        ("max_tokens", 0),
        ("max_parallel_calls", 0),
        ("max_parallel_calls", 21),
        ("max_retries", -1),
        ("max_retries", 11),
        ("api_timeout", 0.5),
        ("context_lines", 0),
        ("context_lines", 101),
        ("fix_search_radius", 0),
        ("fix_search_radius", 51),
        ("retry_base_delay", 0.05),
        ("retry_max_delay", 0.5),
        ("retry_backoff_factor", 0.5),
    ],
    ids=[
        "max_tokens=0",
        "max_parallel_calls=0",
        "max_parallel_calls=21",
        "max_retries=-1",
        "max_retries=11",
        "api_timeout=0.5",
        "context_lines=0",
        "context_lines=101",
        "fix_search_radius=0",
        "fix_search_radius=51",
        "retry_base_delay=0.05",
        "retry_max_delay=0.5",
        "retry_backoff_factor=0.5",
    ],
)
def test_numeric_field_rejects_invalid_value(
    field_name: str,
    invalid_value: int | float,
) -> None:
    """Numeric field {field_name} rejects invalid value {invalid_value}."""
    with pytest.raises(ValidationError):
        AIConfig.model_validate({field_name: invalid_value})


# -- Cross-field validators ------------------------------------------------


def test_retry_max_delay_less_than_base_raises() -> None:
    """retry_max_delay < retry_base_delay raises ValidationError."""
    with pytest.raises(ValidationError, match="retry_max_delay"):
        AIConfig(retry_base_delay=5.0, retry_max_delay=1.0)


# -- Extra fields forbidden ------------------------------------------------


def test_extra_fields_forbidden() -> None:
    """Unknown fields are rejected by the model."""
    with pytest.raises(ValidationError):
        AIConfig(unknown_field="value")  # type: ignore[call-arg]  # intentionally invalid


# -- Feature toggles (ai.lint / ai.review) ---------------------------------


def test_feature_toggles_default_off() -> None:
    """Both sub-toggles and effective states default to off."""
    config = AIConfig()
    assert_that(config.lint).is_false()
    assert_that(config.review).is_false()
    assert_that(config.lint_enabled).is_false()
    assert_that(config.review_enabled).is_false()
    assert_that(config.any_feature_enabled).is_false()


def test_review_enabled_without_lint() -> None:
    """Review can be enabled independently of lint summarization."""
    config = AIConfig(enabled=True, lint=False, review=True)
    assert_that(config.review_enabled).is_true()
    assert_that(config.lint_enabled).is_false()
    assert_that(config.any_feature_enabled).is_true()


def test_lint_enabled_without_review() -> None:
    """Lint can be enabled independently of review."""
    config = AIConfig(enabled=True, lint=True, review=False)
    assert_that(config.lint_enabled).is_true()
    assert_that(config.review_enabled).is_false()
    assert_that(config.any_feature_enabled).is_true()


def test_master_switch_ands_with_sub_toggles() -> None:
    """Sub-toggles are inert while the master switch is off."""
    config = AIConfig(enabled=False, lint=True, review=True)
    assert_that(config.lint_enabled).is_false()
    assert_that(config.review_enabled).is_false()
    assert_that(config.any_feature_enabled).is_false()


def test_legacy_enabled_enables_both_with_deprecation_warning() -> None:
    """Legacy ai.enabled-only config turns on both features and warns."""
    with pytest.warns(DeprecationWarning, match="ai.lint/ai.review"):
        config = AIConfig(enabled=True)
    assert_that(config.lint).is_true()
    assert_that(config.review).is_true()
    assert_that(config.lint_enabled).is_true()
    assert_that(config.review_enabled).is_true()


def test_legacy_enabled_also_logs_deprecation_via_logger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Library DeprecationWarnings are easy to miss; also emit via loguru."""
    logged: list[str] = []

    def _capture(message: str, *args: object, **kwargs: object) -> None:
        del args, kwargs
        logged.append(str(message))

    monkeypatch.setattr("lintro.ai.config.logger.warning", _capture)
    with pytest.warns(DeprecationWarning, match="ai.lint/ai.review"):
        AIConfig(enabled=True)
    assert_that(logged).is_length(1)
    assert_that(logged[0]).contains("ai.lint/ai.review")


def test_explicit_sub_toggle_suppresses_legacy_default(
    recwarn: pytest.WarningsRecorder,
) -> None:
    """Setting any sub-toggle opts out of the legacy fallback (no warning)."""
    config = AIConfig(enabled=True, review=True)
    assert_that(config.lint).is_false()
    assert_that(config.review).is_true()
    deprecations = [w for w in recwarn if issubclass(w.category, DeprecationWarning)]
    assert_that(deprecations).is_empty()


def test_checkpoint_defaults() -> None:
    """Git checkpoint retention defaults to 10; fmt checkpointing is off."""
    config = AIConfig()
    assert_that(config.checkpoint_retention).is_equal_to(10)
    assert_that(config.checkpoint_fmt).is_false()


def test_checkpoint_overrides() -> None:
    """Checkpoint config keys can be overridden."""
    config = AIConfig(checkpoint_retention=3, checkpoint_fmt=True)
    assert_that(config.checkpoint_retention).is_equal_to(3)
    assert_that(config.checkpoint_fmt).is_true()


def test_checkpoint_retention_accepts_zero() -> None:
    """Zero retention is valid and means "keep only the current run"."""
    assert_that(AIConfig(checkpoint_retention=0).checkpoint_retention).is_equal_to(0)


def test_checkpoint_retention_rejects_negative() -> None:
    """Negative retention is rejected by the ge=0 bound."""
    assert_that(AIConfig).raises(ValidationError).when_called_with(
        checkpoint_retention=-1,
    )
