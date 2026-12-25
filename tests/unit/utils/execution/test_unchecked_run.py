"""A run in which no tool could run must not pass (#3859)."""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest
import yaml
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli import cli
from lintro.enums.action import Action
from lintro.models.core.tool_outcome import (
    Checked,
    NoFiles,
    Skipped,
    ToolOutcome,
    Unavailable,
)
from lintro.models.core.tool_result import ToolResult
from lintro.utils.execution.exit_codes import determine_exit_code
from lintro.utils.meaningful_run import tools_that_left_run_unchecked
from lintro.utils.tool_snapshots import below_minimum_result

_MISSING = Unavailable("not found in PATH")
_OUTDATED = Skipped("below minimum", could_not_start=True)
_DISABLED = Skipped("disabled in config")
_RAN = Checked(success=True, inspected_files=True)
_RAN_UNKNOWN = Checked(success=True)
_DECLINED = Checked(success=True, inspected_files=False)


def _results(*executions: object) -> list[ToolResult]:
    """Build one clean result per execution outcome.

    Args:
        *executions: Execution outcome variants.

    Returns:
        list[ToolResult]: Results named ``tool0``, ``tool1`` and so on.
    """
    return [
        ToolResult.from_outcome(
            ToolOutcome(execution=execution),  # type: ignore[arg-type]
            name=f"tool{index}",
        )
        for index, execution in enumerate(executions)
    ]


@pytest.mark.parametrize(
    ("executions", "blocked"),
    [
        ((_MISSING,), ["tool0"]),
        ((_OUTDATED,), ["tool0"]),
        ((NoFiles(), _MISSING, _DISABLED), ["tool1"]),
        ((_DECLINED, _MISSING), ["tool1"]),
        ((_MISSING, _RAN), []),
        ((_MISSING, _RAN_UNKNOWN), []),
        ((NoFiles(), _DISABLED), []),
        ((), []),
    ],
    ids=[
        "missing",
        "outdated",
        "missing-beside-non-events",
        "missing-beside-decline",
        "another-tool-ran",
        "another-tool-may-have-run",
        "nothing-to-do",
        "no-tools",
    ],
)
@pytest.mark.parametrize("action", [Action.CHECK, Action.FIX])
def test_run_fails_only_when_no_tool_could_run(
    executions: tuple[object, ...],
    blocked: list[str],
    action: Action,
) -> None:
    """The exit code fails exactly when tools were blocked and none ran.

    Args:
        executions: Execution outcomes of the run's tools.
        blocked: Names expected to be reported as unable to start.
        action: Run action.
    """
    results = _results(*executions)

    assert_that(tools_that_left_run_unchecked(results)).is_equal_to(blocked)
    assert_that(
        determine_exit_code(action, results, 0, 0, fail_unchecked=True),
    ).is_equal_to(1 if blocked else 0)
    assert_that(determine_exit_code(action, results, 0, 0)).is_equal_to(0)


def test_unchecked_run_is_no_verdict_under_detailed_contract() -> None:
    """The detailed contract reports an unchecked run as 3, not as findings."""
    exit_code = determine_exit_code(
        Action.CHECK,
        _results(_MISSING),
        0,
        0,
        detail=True,
        fail_unchecked=True,
    )

    assert_that(exit_code).is_equal_to(3)


def test_outdated_tool_keeps_its_skip_and_records_why() -> None:
    """A non-strict outdated tool stays a skip that counts as unable to start."""
    result = below_minimum_result(
        name="ruff",
        reason="too old",
        detail="upgrade",
        strict=False,
    )

    assert_that(result.skipped).is_true()
    assert_that(tools_that_left_run_unchecked([result])).is_equal_to(["ruff"])


def test_could_not_start_requires_a_skip() -> None:
    """The flag cannot contradict a result that ran."""
    with pytest.raises(ValueError, match="could_not_start requires"):
        ToolResult(name="ruff", success=True, could_not_start=True)


@pytest.mark.parametrize("hook_id", ["lintro-check", "lintro-format"])
def test_hook_fails_when_no_tool_can_run(
    hook_id: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The hook command fails, and says why, with no tool on ``PATH``.

    Args:
        hook_id: Hook whose manifest command runs.
        tmp_path: Project directory.
        monkeypatch: Restores the working directory and ``PATH``.
    """
    manifest = Path(__file__).resolve().parents[4] / ".pre-commit-hooks.yaml"
    hooks = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    hook = next(item for item in hooks if item["id"] == hook_id)
    monkeypatch.chdir(tmp_path)
    Path(".lintro-config.yaml").write_text(
        "execution:\n  enabled_tools: [shellcheck, shfmt]\n",
    )
    Path("script.sh").write_text("#!/bin/sh\necho $1\n")
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))

    argv = [*shlex.split(hook["entry"]), *hook["args"], "script.sh"]
    result = CliRunner().invoke(cli, argv[1:])

    assert_that(result.exit_code).described_as(result.output).is_equal_to(1)
    assert_that(result.output).contains("Nothing was checked", "shfmt")


@pytest.mark.parametrize(
    ("flags", "exit_code"),
    [([], 1), (["--no-fail-if-no-tool-could-run"], 0)],
    ids=["config", "flag-overrides-config"],
)
def test_config_key_and_flag_override(
    flags: list[str],
    exit_code: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The config key turns the rule on and the negated flag turns it off.

    Args:
        flags: Extra CLI arguments.
        exit_code: Expected process exit code.
        tmp_path: Project directory.
        monkeypatch: Restores the working directory and ``PATH``.
    """
    monkeypatch.chdir(tmp_path)
    Path(".lintro-config.yaml").write_text(
        "execution:\n  enabled_tools: [shfmt]\n  fail_if_no_tool_could_run: true\n",
    )
    Path("script.sh").write_text("#!/bin/sh\necho 1\n")
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))

    result = CliRunner().invoke(cli, ["check", *flags, "--", "script.sh"])

    assert_that(result.exit_code).described_as(result.output).is_equal_to(exit_code)
