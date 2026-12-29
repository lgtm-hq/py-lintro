"""A run in which no tool could run must not pass (#3859)."""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml
from assertpy import assert_that
from click.testing import CliRunner, Result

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
from lintro.models.core.tool_snapshot import ToolSnapshot
from lintro.tools import tool_manager
from lintro.utils import tool_snapshots
from lintro.utils.execution.exit_codes import determine_exit_code
from lintro.utils.meaningful_run import (
    ANY_FILE_TOOLS,
    tools_that_left_run_unchecked,
)
from lintro.utils.tool_snapshots import below_minimum_result

_MISSING = Unavailable("not found in PATH")
_OUTDATED = Skipped("below minimum", could_not_start=True)
_DISABLED = Skipped("disabled in config")
_RAN = Checked(success=True, inspected_files=True)
_RAN_UNKNOWN = Checked(success=True)
_DECLINED = Checked(success=True, inspected_files=False)
_REPO_HOOKS = Path(__file__).resolve().parents[4] / ".pre-commit-hooks.yaml"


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


@pytest.mark.parametrize(
    ("named", "blocked"),
    [
        ((("ruff", NoFiles()), ("gitleaks", _MISSING)), []),
        (
            (("ruff", NoFiles()), ("gitleaks", _MISSING), ("typos", _OUTDATED)),
            [],
        ),
        ((("gitleaks", _MISSING),), ["gitleaks"]),
        ((("osv_scanner", NoFiles()), ("gitleaks", _MISSING)), ["gitleaks"]),
        (
            (("ruff", NoFiles()), ("gitleaks", _MISSING), ("shellcheck", _MISSING)),
            ["gitleaks", "shellcheck"],
        ),
    ],
    ids=[
        "no-file-type-work",
        "no-file-type-work-two-scanners",
        "scanner-is-the-whole-run",
        "only-any-file-tools-selected",
        "file-type-tool-blocked-too",
    ],
)
def test_any_file_tools_do_not_give_a_run_work(
    named: tuple[tuple[str, object], ...],
    blocked: list[str],
) -> None:
    """A blocked any-file tool counts unless the file-type tools found nothing.

    Args:
        named: Tool names and their execution outcomes.
        blocked: Names expected to be reported as unable to start.
    """
    results = [
        ToolResult.from_outcome(
            ToolOutcome(execution=execution),  # type: ignore[arg-type]
            name=name,
        )
        for name, execution in named
    ]

    assert_that(tools_that_left_run_unchecked(results)).is_equal_to(blocked)


def test_any_file_tools_match_the_registry() -> None:
    """The any-file list is every tool that takes any file or the whole tree."""
    registered = {
        name
        for name in tool_manager.get_tool_names()
        if tool_manager.get_tool(name).definition.file_patterns in ([], ["*"])
    }

    assert_that(registered).is_equal_to(set(ANY_FILE_TOOLS))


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


def _run_hook(hook_id: str, *files: str) -> Result:
    """Run a shipped hook's command, as pre-commit would, in the working directory.

    Args:
        hook_id: Hook whose manifest command runs.
        *files: Staged filenames pre-commit appends.

    Returns:
        The Click result.
    """
    hooks = yaml.safe_load(_REPO_HOOKS.read_text(encoding="utf-8"))
    hook = next(item for item in hooks if item["id"] == hook_id)
    argv = [*shlex.split(hook["entry"]), *hook["args"], *files]
    return CliRunner().invoke(cli, argv[1:])


@pytest.fixture
def bin_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Enter an empty project whose ``PATH`` holds only the returned directory.

    Args:
        tmp_path: Project directory, also the working directory.
        monkeypatch: Restores the working directory and ``PATH``.

    Returns:
        The only directory on ``PATH``, initially empty.
    """
    monkeypatch.chdir(tmp_path)
    directory = tmp_path / "empty-bin"
    directory.mkdir()
    monkeypatch.setenv("PATH", str(directory))
    return directory


@pytest.mark.parametrize(
    ("hook_id", "verb"),
    [("lintro-check", "checked"), ("lintro-format", "formatted")],
)
def test_hook_fails_when_no_tool_can_run(
    hook_id: str,
    verb: str,
    bin_dir: Path,
) -> None:
    """The hook command fails, and says why, with no tool on ``PATH``.

    Args:
        hook_id: Hook whose manifest command runs.
        verb: What the message says did not happen.
        bin_dir: Empty ``PATH`` directory inside the project.
    """
    Path(".lintro-config.yaml").write_text(
        "execution:\n  enabled_tools: [shellcheck, shfmt]\n",
    )
    Path("script.sh").write_text("#!/bin/sh\necho $1\n")

    result = _run_hook(hook_id, "script.sh")

    assert_that(result.exit_code).described_as(result.output).is_equal_to(1)
    assert_that(result.output).contains(f"Nothing was {verb}", "shfmt")


def test_unchecked_failure_reaches_the_run_reports(bin_dir: Path) -> None:
    """``report.md``, ``console.log`` and JSON say why the run failed.

    Args:
        bin_dir: Empty ``PATH`` directory inside the project.
    """
    Path(".lintro-config.yaml").write_text("execution:\n  enabled_tools: [shfmt]\n")
    Path("script.sh").write_text("#!/bin/sh\necho 1\n")

    _run_hook("lintro-check", "script.sh")
    reports = sorted(Path(".lintro").rglob("report.md"))
    json_run = CliRunner().invoke(
        cli,
        [
            "check",
            "--fail-if-no-tool-could-run",
            "--output-format",
            "json",
            "--",
            "script.sh",
        ],
    )

    assert_that(reports).is_length(1)
    for name in ("report.md", "console.log"):
        assert_that((reports[0].parent / name).read_text()).contains(
            "Nothing was checked",
        )
    summary = json.loads(json_run.stdout)["summary"]
    assert_that(summary).contains_entry({"unchecked_run_tools": ["shfmt"]})


@pytest.mark.parametrize("hook_id", ["lintro-check", "lintro-format"])
@pytest.mark.parametrize(
    "black",
    [
        ToolSnapshot(name="black", available=False, probe_error="not found"),
        ToolSnapshot(
            name="black",
            available=True,
            version="1.0.0",
            version_check_passed=False,
            min_version="26.0.0",
            probe_error="black 1.0.0 is below minimum 26.0.0",
        ),
    ],
    ids=["missing", "outdated"],
)
@pytest.mark.parametrize(
    ("staged", "statuses"),
    [("notes.txt", {"not_run"}), ("app.py", {"unavailable", "skipped"})],
    ids=["no-python-staged", "python-staged"],
)
def test_blocked_black_counts_only_with_python_files(
    hook_id: str,
    black: ToolSnapshot,
    staged: str,
    statuses: set[str],
    bin_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Black that cannot start must not fail a commit without Python (#3859).

    Args:
        hook_id: Hook whose manifest command runs.
        black: Probe evidence for a Black that cannot start.
        staged: Staged filename.
        statuses: Accepted statuses of Black's row.
        bin_dir: Empty ``PATH`` directory inside the project.
        monkeypatch: Replaces Black's capability probe.
    """
    real_probe = tool_snapshots.get_tool_snapshot

    def probe(name: str, **kwargs: Any) -> ToolSnapshot:
        """Replace Black's evidence and probe every other tool as shipped.

        Args:
            name: Tool under inspection.
            **kwargs: Probe options.

        Returns:
            The capability evidence.
        """
        return black if name == "black" else real_probe(name, **kwargs)

    monkeypatch.setattr(tool_snapshots, "get_tool_snapshot", probe)
    Path("app.py").write_text("VALUE = 1\n")
    Path("notes.txt").write_text("hello\n")
    Path(".lintro-config.yaml").write_text(
        "execution:\n  enabled_tools: [ruff, black]\n",
    )

    hooks = yaml.safe_load(_REPO_HOOKS.read_text(encoding="utf-8"))
    hook = next(item for item in hooks if item["id"] == hook_id)
    argv = [*shlex.split(hook["entry"]), "--output-format", "json", "--", staged]
    result = CliRunner().invoke(cli, argv[1:])

    assert_that(result.exit_code).described_as(result.output).is_equal_to(0)
    rows = json.loads(result.stdout)["results"]
    row = next(item for item in rows if item["tool"] == "black")
    assert_that(statuses).contains(row["status"])


@pytest.mark.parametrize(
    "hook_id",
    ["lintro-check", "lintro-check-strict"],
)
def test_hook_fails_when_tsc_lacks_node_modules(
    hook_id: str,
    bin_dir: Path,
) -> None:
    """A TypeScript commit with no ``node_modules`` must not pass (#3859).

    Args:
        hook_id: Hook whose manifest command runs.
        bin_dir: ``PATH`` directory, given a ``tsc`` that answers its version.
    """
    tsc = bin_dir / "tsc"
    tsc.write_text("#!/bin/sh\necho 'Version 99.0.0'\n")
    tsc.chmod(0o755)
    Path(".lintro-config.yaml").write_text("execution:\n  enabled_tools: [tsc]\n")
    Path("package.json").write_text('{"name": "p"}\n')
    Path("tsconfig.json").write_text('{"compilerOptions": {}}\n')
    Path("a.ts").write_text("export const x: number = 1;\n")

    result = _run_hook(hook_id, "a.ts")

    assert_that(result.exit_code).described_as(result.output).is_equal_to(1)
    assert_that(result.output).contains("node_modules not found", "Nothing was checked")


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
