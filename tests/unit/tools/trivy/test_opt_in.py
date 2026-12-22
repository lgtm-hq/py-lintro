"""Trivy is opt-in: default runs skip it until the config names it."""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.config.config_loader import _parse_tools_config, clear_config_cache
from lintro.config.execution_config import ExecutionConfig
from lintro.config.lintro_config import LintroConfig
from lintro.utils.execution.tool_configuration import get_tools_to_run

_ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture(autouse=True)
def _fresh_config() -> None:
    """Clear the cached config so each test sees only its own."""
    clear_config_cache()


def _run(config: LintroConfig, tools: str | None) -> Any:
    """Select tools for ``lintro chk`` under a fixed config.

    Args:
        config: Config returned by the patched loader.
        tools: ``--tools`` value.

    Returns:
        The ``ToolsToRunResult``.
    """
    with patch(
        "lintro.utils.execution.tool_configuration.get_config",
        return_value=config,
    ):
        return get_tools_to_run(tools=tools, action="check")


def _skip_reason(result: Any, name: str) -> str | None:
    """Return the skip reason of one tool, or None when it was not skipped.

    Args:
        result: A ``ToolsToRunResult``.
        name: Tool name.

    Returns:
        The reason, or None.
    """
    return next((s.reason for s in result.skipped if s.name == name), None)


def test_all_run_skips_trivy_with_opt_in_reason() -> None:
    """``--tools all`` lists trivy as an opt-in skip, not a silent drop."""
    result = _run(LintroConfig(tools=_parse_tools_config({"ruff": True})), "all")

    assert_that(result.to_run).does_not_contain("trivy")
    reason = _skip_reason(result, "trivy")
    assert_that(reason).contains("disabled by default (opt-in)", "tools.trivy")


@pytest.mark.parametrize(
    "raw",
    [{"trivy": True}, {"trivy": {"enabled": True}}],
    ids=["bool", "mapping"],
)
def test_explicit_enable_opts_in(raw: dict[str, object]) -> None:
    """``tools.trivy: true`` or ``enabled: true`` makes default runs include it.

    Args:
        raw: The ``tools`` section of the config.
    """
    result = _run(LintroConfig(tools=_parse_tools_config(raw)), "all")

    assert_that(result.to_run).contains("trivy")


def test_configured_without_enable_is_not_opted_in() -> None:
    """Setting only an option such as ``timeout`` does not opt in."""
    config = LintroConfig(tools=_parse_tools_config({"trivy": {"timeout": 600}}))

    result = _run(config, "all")

    assert_that(result.to_run).does_not_contain("trivy")


def test_enabled_tools_allowlist_opts_in() -> None:
    """Naming trivy in ``execution.enabled_tools`` opts in."""
    config = LintroConfig(
        execution=ExecutionConfig(enabled_tools=["trivy", "ruff"]),
    )

    result = _run(config, None)

    assert_that(result.to_run).contains("trivy")


def test_explicit_tools_flag_runs_trivy() -> None:
    """``--tools trivy`` runs it without any config."""
    result = _run(LintroConfig(), "trivy")

    assert_that(result.to_run).is_equal_to(["trivy"])


def test_explicit_disable_still_wins() -> None:
    """``tools.trivy: false`` keeps it off even with ``--tools trivy``."""
    config = LintroConfig(tools=_parse_tools_config({"trivy": False}))

    result = _run(config, "trivy")

    assert_that(result.to_run).is_empty()
    assert_that(_skip_reason(result, "trivy")).is_equal_to("disabled in config")


def test_default_enabled_tools_are_unaffected() -> None:
    """Tools without ``default_enabled=False`` still run by default."""
    result = _run(LintroConfig(tools=_parse_tools_config({"ruff": True})), "all")

    assert_that(result.to_run).contains("ruff", "osv_scanner")


def _load_dogfood_checker() -> ModuleType:
    """Import ``scripts/ci/check-dogfood-skips.py``.

    Returns:
        The module.
    """
    path = _ROOT / "scripts" / "ci" / "check-dogfood-skips.py"
    spec = importlib.util.spec_from_file_location("check_dogfood_skips_trivy", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_dogfood_gate_classifies_the_skip_as_opt_in() -> None:
    """The dogfood gate reads the skip reason as an allowlistable opt-in."""
    checker = _load_dogfood_checker()
    result = _run(LintroConfig(tools=_parse_tools_config({"ruff": True})), "all")

    reason = _skip_reason(result, "trivy")

    assert_that(checker.classify_skip_reason(reason)).is_equal_to(
        checker.SkipClass.OPT_IN_DISABLED,
    )


@pytest.fixture
def _no_project_config() -> Iterator[None]:
    """Make watch selection read an empty lintro config.

    Yields:
        None: The empty config is active.
    """
    with patch(
        "lintro.config.config_loader.get_config",
        return_value=LintroConfig(),
    ):
        yield


@pytest.mark.usefixtures("_no_project_config")
def test_default_watch_skips_trivy() -> None:
    """Without ``--tools trivy`` a watch run never adds the opt-in scanner."""
    from lintro.watch.tool_selection import select_tools_for_files

    selected = select_tools_for_files(["pyproject.toml", "src/app.py"])

    assert_that(selected).does_not_contain("trivy")


def test_watch_runs_explicitly_named_trivy() -> None:
    """``--tools trivy`` in watch mode runs it on any change."""
    from lintro.watch.tool_selection import select_tools_for_files

    selected = select_tools_for_files(["src/app.py"], restrict_to=["trivy"])

    assert_that(selected).is_equal_to(["trivy"])


def test_watch_trivy_needs_a_change() -> None:
    """An empty batch of changes selects nothing, even when named."""
    from lintro.watch.tool_selection import select_tools_for_files

    assert_that(select_tools_for_files([], restrict_to=["trivy"])).is_empty()


def test_watch_fix_drops_trivy() -> None:
    """``auto_fix`` keeps only fixers, so the check-only trivy is dropped."""
    from lintro.watch.tool_selection import select_tools_for_files

    selected = select_tools_for_files(
        ["src/app.py"],
        restrict_to=["trivy"],
        auto_fix=True,
    )

    assert_that(selected).is_empty()


@pytest.fixture
def _trivy_enabled_in_config() -> Iterator[None]:
    """Make watch selection read ``tools: {trivy: true}``.

    Yields:
        None: The config is active.
    """
    config = LintroConfig(tools=_parse_tools_config({"trivy": True}))
    with patch("lintro.config.config_loader.get_config", return_value=config):
        yield


@pytest.mark.usefixtures("_trivy_enabled_in_config")
def test_watch_runs_config_enabled_trivy_once_per_batch(tmp_path: Path) -> None:
    """``tools.trivy: true`` without ``--tools``: one Trivy run per batch.

    Args:
        tmp_path: Project holding the changed files.
    """
    from lintro.tools.trivy.workspace import resolve_scan_roots
    from lintro.watch.runner import WatchRunner

    (tmp_path / ".git").mkdir()
    changed = [tmp_path / "a.py", tmp_path / "b.py"]
    for path in changed:
        path.write_text("x = 1\n")
    calls: list[dict[str, Any]] = []

    def _record(**kwargs: Any) -> int:
        calls.append(kwargs)
        return 0

    runner = WatchRunner(emit=lambda _line: None, run_tools=_record)
    runner.run_batch({str(p) for p in changed})

    assert_that(calls).is_length(1)
    tools = calls[0]["tools"].split(",")
    assert_that(tools.count("trivy")).is_equal_to(1)
    assert_that(resolve_scan_roots(calls[0]["paths"])).is_equal_to(
        [tmp_path.resolve()],
    )


@pytest.mark.usefixtures("_trivy_enabled_in_config")
def test_watch_config_enabled_trivy_still_dropped_in_fix_mode() -> None:
    """A config opt-in never puts the check-only Trivy in a fix batch."""
    from lintro.watch.tool_selection import select_tools_for_files

    selected = select_tools_for_files(["src/app.py"], auto_fix=True)

    assert_that(selected).does_not_contain("trivy")


@pytest.mark.usefixtures("_trivy_enabled_in_config")
def test_watch_config_enabled_trivy_needs_a_change() -> None:
    """An empty batch selects nothing, even with the config opt-in."""
    from lintro.watch.tool_selection import select_tools_for_files

    assert_that(select_tools_for_files([])).is_empty()


@pytest.mark.usefixtures("_no_project_config")
def test_default_watch_fix_skips_trivy() -> None:
    """Neither enabled nor fixable: a default fix batch never has Trivy."""
    from lintro.watch.tool_selection import select_tools_for_files

    selected = select_tools_for_files(["src/app.py"], auto_fix=True)

    assert_that(selected).does_not_contain("trivy")
