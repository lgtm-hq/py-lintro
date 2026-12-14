"""Tests for the ``execution.profile`` / ``LINTRO_PROFILE`` switch (#3691)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from assertpy import assert_that
from loguru import logger
from pydantic import ValidationError

from lintro.config import profile_setting
from lintro.config.config_loader import _parse_execution_config, clear_config_cache
from lintro.config.execution_config import ExecutionConfig
from lintro.config.profile_setting import (
    PROFILE_ENV_VAR,
    profile_from_env,
    resolve_profile,
)
from lintro.utils.tool_executor import build_run_context


@pytest.fixture(autouse=True)
def _isolated_profile_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Iterator[None]:
    """Start every test with no ``LINTRO_PROFILE`` and a private run directory.

    Args:
        monkeypatch: Pytest fixture for patching modules and attributes.
        tmp_path: Temporary directory for run logs.

    Yields:
        None: Control to the test.
    """
    monkeypatch.delenv(PROFILE_ENV_VAR, raising=False)
    monkeypatch.setenv("LINTRO_LOG_DIR", str(tmp_path / "runs"))
    monkeypatch.setattr(profile_setting, "_warned_values", set())
    clear_config_cache()
    yield None
    clear_config_cache()


def _use_config(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    execution_lines: str,
) -> None:
    """Make *project* the working directory with an execution section.

    Args:
        project: Directory to run from.
        monkeypatch: Pytest fixture for patching modules and attributes.
        execution_lines: Indented lines placed under ``execution:``.
    """
    (project / ".lintro-config.yaml").write_text(
        f"execution:\n  fail_fast: false\n{execution_lines}",
        encoding="utf-8",
    )
    monkeypatch.chdir(project)
    clear_config_cache()


def test_execution_config_profile_defaults_to_off() -> None:
    """The profile is off unless something turns it on."""
    assert_that(ExecutionConfig().profile).is_false()


def test_parse_execution_config_forwards_profile() -> None:
    """The execution section parser keeps a configured ``profile``."""
    assert_that(_parse_execution_config({"profile": True}).profile).is_true()
    assert_that(_parse_execution_config({}).profile).is_false()


def test_parse_execution_config_rejects_non_boolean_profile() -> None:
    """A value that is not a boolean fails instead of half-enabling profiling."""
    with pytest.raises(ValidationError, match="profile"):
        _parse_execution_config({"profile": "sometimes"})


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1", True),
        ("true", True),
        (" YES ", True),
        ("On", True),
        ("0", False),
        ("false", False),
        (" No ", False),
        ("OFF", False),
        ("", None),
        ("   ", None),
        ("maybe", None),
        ("2", None),
    ],
)
def test_profile_from_env_parses_values(
    monkeypatch: pytest.MonkeyPatch,
    raw: str,
    expected: bool | None,
) -> None:
    """Recognised spellings map to a bool; anything else is ignored.

    Args:
        monkeypatch: Pytest fixture for patching modules and attributes.
        raw: Value assigned to ``LINTRO_PROFILE``.
        expected: Parsed value.
    """
    monkeypatch.setenv(PROFILE_ENV_VAR, raw)

    assert_that(profile_from_env()).is_equal_to(expected)


def test_profile_from_env_unset_is_none() -> None:
    """An unset variable defers to the config."""
    assert_that(profile_from_env()).is_none()


def test_profile_from_env_warns_once_for_invalid_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unrecognised value is reported once per process, then ignored.

    Args:
        monkeypatch: Pytest fixture for patching modules and attributes.
    """
    messages: list[str] = []
    sink_id = logger.add(lambda message: messages.append(str(message)), level="WARNING")
    monkeypatch.setenv(PROFILE_ENV_VAR, "maybe")
    try:
        profile_from_env()
        profile_from_env()
    finally:
        logger.remove(sink_id)

    assert_that(messages).is_length(1)
    assert_that(messages[0]).contains("Invalid LINTRO_PROFILE 'maybe'")


@pytest.mark.parametrize(
    ("flag", "env", "configured", "expected"),
    [
        (True, None, False, True),
        (True, "0", False, True),
        (True, "0", True, True),
        (False, "1", False, True),
        (False, "0", True, False),
        (False, None, True, True),
        (False, None, False, False),
        (False, "maybe", True, True),
        (False, "maybe", False, False),
    ],
    ids=[
        "flag_alone",
        "flag_over_env_off",
        "flag_over_env_off_and_config_on",
        "env_on_over_config_off",
        "env_off_over_config_on",
        "config_on",
        "default_off",
        "invalid_env_falls_to_config_on",
        "invalid_env_falls_to_config_off",
    ],
)
def test_resolve_profile_precedence(
    monkeypatch: pytest.MonkeyPatch,
    flag: bool,
    env: str | None,
    configured: bool,
    expected: bool,
) -> None:
    """Resolve flag > env > config > off.

    Args:
        monkeypatch: Pytest fixture for patching modules and attributes.
        flag: Whether ``--profile`` was passed.
        env: ``LINTRO_PROFILE`` value, or None to leave it unset.
        configured: ``execution.profile`` value.
        expected: Effective setting.
    """
    if env is not None:
        monkeypatch.setenv(PROFILE_ENV_VAR, env)

    assert_that(resolve_profile(flag=flag, configured=configured)).is_equal_to(
        expected,
    )


def test_run_context_profile_off_by_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A config without the key leaves the profile off.

    Args:
        tmp_path: Temporary project directory.
        monkeypatch: Pytest fixture for patching modules and attributes.
    """
    _use_config(tmp_path, monkeypatch, "")

    ctx = build_run_context(action="check", output_format="grid", no_art=True)

    assert_that(ctx.profile).is_false()


def test_run_context_profile_from_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``execution.profile: true`` turns the profile on without the flag.

    Args:
        tmp_path: Temporary project directory.
        monkeypatch: Pytest fixture for patching modules and attributes.
    """
    _use_config(tmp_path, monkeypatch, "  profile: true\n")

    ctx = build_run_context(action="check", output_format="grid", no_art=True)

    assert_that(ctx.profile).is_true()


def test_run_context_profile_from_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``LINTRO_PROFILE=1`` turns the profile on with no config key.

    Args:
        tmp_path: Temporary project directory.
        monkeypatch: Pytest fixture for patching modules and attributes.
    """
    _use_config(tmp_path, monkeypatch, "")
    monkeypatch.setenv(PROFILE_ENV_VAR, "1")

    ctx = build_run_context(action="check", output_format="grid", no_art=True)

    assert_that(ctx.profile).is_true()


def test_run_context_env_off_overrides_config_on(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``LINTRO_PROFILE=0`` beats ``execution.profile: true``.

    Args:
        tmp_path: Temporary project directory.
        monkeypatch: Pytest fixture for patching modules and attributes.
    """
    _use_config(tmp_path, monkeypatch, "  profile: true\n")
    monkeypatch.setenv(PROFILE_ENV_VAR, "0")

    ctx = build_run_context(action="check", output_format="grid", no_art=True)

    assert_that(ctx.profile).is_false()


def test_run_context_flag_beats_env_off(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ``--profile`` flag keeps working when the env var says off.

    Args:
        tmp_path: Temporary project directory.
        monkeypatch: Pytest fixture for patching modules and attributes.
    """
    _use_config(tmp_path, monkeypatch, "")
    monkeypatch.setenv(PROFILE_ENV_VAR, "0")

    ctx = build_run_context(
        action="check",
        output_format="grid",
        no_art=True,
        profile=True,
    )

    assert_that(ctx.profile).is_true()


def test_repository_dogfood_config_enables_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """py-lintro's own ``.lintro-config.yaml`` records per-tool timings (#3691).

    Args:
        monkeypatch: Pytest fixture for patching modules and attributes.
    """
    repo_root = Path(__file__).resolve().parents[3]
    monkeypatch.chdir(repo_root)
    clear_config_cache()

    ctx = build_run_context(action="check", output_format="grid", no_art=True)

    assert_that(ctx.profile).is_true()
