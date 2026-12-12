"""Guards that every committed matrix cell names a model its provider accepts.

A cell whose model belongs to another provider would either be rejected at run
time or silently priced through the unknown-model fallback, so the whole point
of a cost projection would be lost.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from assertpy import assert_that
from review_matrix.models.matrix import MatrixConfig
from review_matrix.spec_loader import load_matrix

from lintro.ai.enums import AITransport
from lintro.ai.provider_enum import AIProvider
from lintro.ai.registry import metadata_for, retired_model_error

HARNESS_ROOT = Path(__file__).resolve().parents[2] / "evals" / "review-efficacy"
MATRIX = load_matrix(HARNESS_ROOT / "matrix.yaml")

#: Model ids the Cursor CLI exposes but the plugin metadata does not price. Cursor's
#: registered models are all priced at zero (the subscription is billed
#: elsewhere), so pricing is not what this allowlist gives up; it only lets the
#: matrix name a model the CLI actually accepts. See docs/ai-features.md.
CURSOR_CLI_MODEL_ALLOWLIST = frozenset({"cursor-grok-4.6-high"})


@pytest.mark.parametrize(
    "config",
    MATRIX.configs,
    ids=[config.config_id for config in MATRIX.configs],
)
def test_matrix_cell_names_a_registered_provider(config: MatrixConfig) -> None:
    """Every cell's provider is one the registry knows.

    Args:
        config: Matrix cell under test.
    """
    assert_that([provider.value for provider in AIProvider]).contains(config.provider)


@pytest.mark.parametrize(
    "config",
    MATRIX.configs,
    ids=[config.config_id for config in MATRIX.configs],
)
def test_matrix_cell_model_is_not_retired(config: MatrixConfig) -> None:
    """No cell names a model its vendor retired, which would fail at the API.

    Checked apart from registration so the failure names the replacement
    rather than only reporting an unregistered id (#2277).

    Args:
        config: Matrix cell under test.
    """
    retired = retired_model_error(config.model, provider=config.provider)
    assert_that(retired).described_as(
        f"matrix cell {config.config_id!r}",
    ).is_none()


def test_the_matrix_retirement_check_names_the_replacement() -> None:
    """The check above fails with the replacement for a retired cell model."""
    assert_that(
        retired_model_error("claude-opus-4-20250514", provider="anthropic"),
    ).is_not_none().contains("use 'claude-opus-4-8' instead")


@pytest.mark.parametrize(
    "config",
    MATRIX.configs,
    ids=[config.config_id for config in MATRIX.configs],
)
def test_matrix_cell_model_belongs_to_its_provider(config: MatrixConfig) -> None:
    """A cell's model is registered under that cell's own provider.

    Args:
        config: Matrix cell under test.
    """
    provider = AIProvider(config.provider)
    known = set(metadata_for(provider).pricing)
    if provider is AIProvider.CURSOR:
        known |= set(CURSOR_CLI_MODEL_ALLOWLIST)

    assert_that(sorted(known)).contains(config.model)


@pytest.mark.parametrize(
    "config",
    MATRIX.configs,
    ids=[config.config_id for config in MATRIX.configs],
)
def test_matrix_cell_transport_is_supported(config: MatrixConfig) -> None:
    """A cell's transport is one its provider actually supports.

    Args:
        config: Matrix cell under test.
    """
    provider = AIProvider(config.provider)
    transport = AITransport(config.transport)

    assert_that(metadata_for(provider).supported_transports).contains(transport)
