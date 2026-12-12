"""``commitlint:message_from=stdin`` at the plugin level (#3620).

These tests run a stand-in ``commitlint`` executable (see
:mod:`tests.unit.tools.commitlint.stub_commitlint`) through the real plugin,
version gate and subprocess layer; only ``PATH`` is controlled.
"""

from __future__ import annotations

import stat
from pathlib import Path
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.enums.commitlint_message_source import STDIN_MESSAGE_OPTION
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.commitlint.commitlint_issue import CommitlintIssue
from lintro.plugins.subprocess_executor import SubprocessResult
from lintro.tools.commitlint.definition import CommitlintPlugin, _offline_bun_env
from lintro.tools.commitlint.stdin_report import StdinReport
from lintro.utils.execution.exit_codes import has_no_verdict
from lintro.utils.result_reason import incomplete_reason
from tests.unit.tools.commitlint.stub_commitlint import (
    STDIN_ARGS,
    STUB_VERSION,
    StubCommitlint,
    install_stub_commitlint,
    path_with,
)


def _lint(project: Path, message: bytes | None) -> ToolResult:
    """Lint ``message`` in stdin mode, as ``lintro chk`` hands it over.

    Args:
        project: Project directory to run in.
        message: The bytes lintro read from stdin, or None for none.

    Returns:
        The plugin's result.
    """
    plugin = CommitlintPlugin()
    plugin.set_options(message_from="stdin")
    if message is not None:
        # Where ``lintro chk`` puts the bytes it read (``with_stdin_message``).
        plugin.options[STDIN_MESSAGE_OPTION] = message
    return plugin.check([str(project)], {})


@pytest.mark.parametrize(
    "message",
    [
        b"feat: add x\n\nfirst body line\nsecond body line\n",
        b"feat: add x\r\n\r\nbody\r\n",
        b"feat: add x\n\n# a line starting with a hash\n",
        b"feat!: drop y\n\nBREAKING CHANGE: y is gone\n",
        b"fix: no trailing newline",
    ],
    ids=["multiline", "crlf", "hash-line", "breaking-footer", "no-newline"],
)
def test_message_reaches_commitlint_unchanged(
    project: Path,
    stub: StubCommitlint,
    message: bytes,
) -> None:
    """Commitlint reads exactly the piped bytes, with no ``--last``.

    Args:
        project: Project with a config.
        stub: The stand-in commitlint.
        message: What was piped to lintro.
    """
    result = _lint(project, message)

    assert_that(stub.calls).is_equal_to([{"args": STDIN_ARGS, "stdin": message}])
    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_zero()
    assert_that(result.execution_failed).is_false()


def test_rule_violation_is_a_finding(project: Path, stub: StubCommitlint) -> None:
    """A message that breaks the rules fails with findings, not a gap.

    Args:
        project: Project with a config.
        stub: The stand-in commitlint.
    """
    result = _lint(project, b"updated stuff\n")

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(2)
    assert_that(has_no_verdict(result)).is_false()


def test_runs_outside_a_git_repository(project: Path, stub: StubCommitlint) -> None:
    """No repository and no ``git`` on ``PATH`` are needed.

    Args:
        project: Project with a config.
        stub: The stand-in commitlint.
    """
    assert_that(list(project.parents) + [project]).extracting(
        "name",
    ).does_not_contain(".git")

    result = _lint(project, b"feat: add x\n")

    assert_that(result.success).is_true()
    assert_that(result.skipped).is_false()


def test_project_node_modules_binary_is_used(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A project-local commitlint runs with nothing on ``PATH``.

    Args:
        project: Project with a config.
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    (project / "package.json").write_text("{}", encoding="utf-8")
    local = install_stub_commitlint(project / "node_modules" / ".bin")
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", path_with(empty))

    result = _lint(project, b"feat: add x\n")

    assert_that(result.success).is_true()
    assert_that(local.calls).is_length(1)


def _failure_reason(result: ToolResult) -> str:
    """Return the reason a result carries no usable verdict.

    Args:
        result: The plugin's result.

    Returns:
        The reason the summary table and JSON report.
    """
    assert_that(has_no_verdict(result)).is_true()
    assert_that(result.execution_failed).is_true()
    return incomplete_reason(result) or ""


def test_missing_config_is_an_execution_failure(
    project: Path,
    stub: StubCommitlint,
) -> None:
    """Without a config nothing is linted, so it is no verdict, not a skip.

    Args:
        project: Project whose config is removed.
        stub: The stand-in commitlint.
    """
    (project / "commitlint.config.mjs").unlink()

    result = _lint(project, b"feat: add x\n")

    assert_that(result.skipped).is_false()
    assert_that(_failure_reason(result)).starts_with(
        "commitlint config missing: add one, e.g. commitlint.config.mjs "
        "extending @commitlint/config-conventional (none found for ",
    )
    assert_that(result.output).ends_with(f"(none found for {project})")


@pytest.mark.parametrize(
    ("config", "error"),
    [
        ("BROKEN", "SyntaxError: Unexpected token '{'"),
        (
            "MISSING_PRESET",
            'Error: Cannot find module "@commitlint/does-not-exist" from "/x"',
        ),
    ],
    ids=["broken-config", "missing-preset"],
)
def test_config_that_fails_to_load_names_the_error(
    project: Path,
    stub: StubCommitlint,
    config: str,
    error: str,
) -> None:
    """The reason quotes Node's error line, not the stack frame above it.

    Args:
        project: Project whose config is replaced.
        stub: The stand-in commitlint.
        config: Marker making the stub fail to load its config.
        error: The error line the reason must quote.
    """
    (project / "commitlint.config.mjs").write_text(config, encoding="utf-8")

    result = _lint(project, b"feat: add x\n")

    assert_that(_failure_reason(result)).is_equal_to(
        "commitlint config failed to load, or commitlint crashed before "
        f"linting the message: {error}",
    )


def _runner_recorder(directory: Path, name: str) -> Path:
    """Write a fake package runner that records being called.

    Args:
        directory: Directory to write it in.
        name: Runner name, ``bunx`` or ``npx``.

    Returns:
        The file the runner touches when it runs.
    """
    marker = directory / f"{name}.called"
    runner = directory / name
    runner.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 0\n", encoding="utf-8")
    runner.chmod(runner.stat().st_mode | stat.S_IXUSR)
    return marker


def test_missing_binary_fails_with_install_hint_and_no_registry_runner(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    no_local_node_install: None,
) -> None:
    """With only ``bunx``/``npx`` available, nothing runs and nothing passes.

    Args:
        project: Project with a config.
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
        no_local_node_install: Keeps a checkout's node_modules out of reach.
    """
    runners = tmp_path / "runners"
    runners.mkdir()
    markers = [_runner_recorder(runners, name) for name in ("bunx", "npx")]
    monkeypatch.setenv("PATH", path_with(runners))

    result = _lint(project, b"feat: add x\n")

    reason = _failure_reason(result)
    assert_that(reason).starts_with(
        "commitlint is not installed in the project's node_modules or on PATH",
    )
    assert_that(result.output).contains("bun add -g @commitlint/cli@")
    assert_that([marker.exists() for marker in markers]).is_equal_to([False, False])


def test_binary_below_minimum_is_an_execution_failure(
    project: Path,
    stub: StubCommitlint,
) -> None:
    """A binary the version gate refuses is no verdict, not a quiet skip.

    Args:
        project: Project with a config.
        stub: The stand-in commitlint.
    """
    script = stub.bin_dir / "commitlint"
    script.write_text(
        script.read_text(encoding="utf-8").replace(STUB_VERSION, "1.0.0"),
        encoding="utf-8",
    )

    result = _lint(project, b"feat: add x\n")

    assert_that(_failure_reason(result)).starts_with("commitlint cannot run: ")
    assert_that(stub.calls).is_empty()


def test_plugin_without_a_message_fails(project: Path, stub: StubCommitlint) -> None:
    """Stdin mode outside ``lintro chk`` has no message to lint.

    Args:
        project: Project with a config.
        stub: The stand-in commitlint.
    """
    result = _lint(project, None)

    assert_that(_failure_reason(result)).contains("received no commit message")
    assert_that(stub.calls).is_empty()


def test_unknown_message_source_is_rejected() -> None:
    """``message_from`` accepts only ``last`` and ``stdin``."""
    plugin = CommitlintPlugin()

    assert_that(plugin.set_options).raises(ValueError).when_called_with(
        message_from="file",
    ).contains("last, stdin")


@pytest.mark.parametrize("message_from", [None, "last", "LAST"])
def test_last_mode_is_unchanged(
    commitlint_plugin: CommitlintPlugin,
    tmp_path: Path,
    message_from: str | None,
) -> None:
    """``--last`` stays the default, pipes nothing and skips without config.

    Args:
        commitlint_plugin: Plugin with the version gate bypassed.
        tmp_path: Pytest temporary directory.
        message_from: The configured source, or None for the default.
    """
    if message_from is not None:
        commitlint_plugin.set_options(message_from=message_from)
    (tmp_path / "placeholder.txt").write_text("x\n", encoding="utf-8")
    missing = SubprocessResult(
        returncode=9,
        stdout="✖   Please add rules to your `commitlint.config.js`\n",
        stderr="",
        output="✖   Please add rules to your `commitlint.config.js`\n",
    )
    with patch.object(
        commitlint_plugin,
        "_run_subprocess_result",
        return_value=missing,
    ) as run:
        result = commitlint_plugin.check([str(tmp_path)], {})

    assert_that(run.call_args.kwargs["cmd"][-1]).is_equal_to("--last")
    assert_that(run.call_args.kwargs).does_not_contain_key("input_bytes")
    assert_that(result.skipped).is_true()
    assert_that(result.success).is_true()


def test_warnings_alone_pass_and_are_reported(
    project: Path,
    stub: StubCommitlint,
) -> None:
    """A warning-level finding is reported but, as in commitlint, passes.

    Args:
        project: Project with a config.
        stub: The stand-in commitlint.
    """
    result = _lint(project, b"feat: x\nbody line no blank\n")

    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_zero()
    issues = [i for i in result.issues or [] if isinstance(i, CommitlintIssue)]
    assert_that(
        [(issue.rule, issue.get_severity().value) for issue in issues],
    ).is_equal_to([("body-leading-blank", "WARNING")])
    assert_that(has_no_verdict(result)).is_false()


def test_exit_status_that_disagrees_with_the_report_is_no_verdict(
    project: Path,
    stub: StubCommitlint,
) -> None:
    """A clean report with a failing exit status proves nothing either way.

    Args:
        project: Project with a config.
        stub: The stand-in commitlint.
    """
    (project / "commitlint.config.mjs").write_text("WRONG_EXIT", encoding="utf-8")

    result = _lint(project, b"feat: add x\n")

    assert_that(_failure_reason(result)).is_equal_to(
        "commitlint exited 1, which does not match its report "
        "(0 error(s), 0 warning(s))",
    )


def test_plugin_rule_named_empty_rules_is_an_ordinary_violation() -> None:
    """Only commitlint's no-rules exit status makes ``empty-rules`` a config gap.

    A local plugin may name its own rule ``empty-rules``. commitlint then
    exits 1 as for any violation, which is a verdict, not a missing config.
    """
    report = StdinReport(
        errors=[
            CommitlintIssue(
                file="feat: x",
                line=0,
                column=0,
                message="our plugin rule failed",
                rule="empty-rules",
                level="error",
            ),
        ],
        rules_missing=True,
    )

    result = CommitlintPlugin()._stdin_verdict(
        result=SubprocessResult(returncode=1, stdout="", stderr="", output=""),
        report=report,
        cwd="/project",
    )

    assert_that(has_no_verdict(result)).is_false()
    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(1)


@pytest.mark.parametrize(
    ("existing", "expected"),
    [
        (None, "--no-install"),
        ("", "--no-install"),
        ("--smol", "--smol --no-install"),
        ("--no-install --smol", "--no-install --smol"),
    ],
    ids=["unset", "empty", "appended", "already-set"],
)
def test_stdin_child_never_lets_bun_fetch_packages(
    monkeypatch: pytest.MonkeyPatch,
    existing: str | None,
    expected: str,
) -> None:
    """The commitlint child gets ``--no-install`` beside existing Bun options.

    Args:
        monkeypatch: Environment control.
        existing: ``BUN_OPTIONS`` already set by the caller, if any.
        expected: The value the child must receive.
    """
    if existing is None:
        monkeypatch.delenv("BUN_OPTIONS", raising=False)
    else:
        monkeypatch.setenv("BUN_OPTIONS", existing)

    assert_that(_offline_bun_env()).is_equal_to({"BUN_OPTIONS": expected})
