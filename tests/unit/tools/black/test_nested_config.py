"""Black and its E501 supplement follow the config Black discovers (#3079)."""

from __future__ import annotations

import subprocess  # nosec B404 - only its exception type is used
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.config.enforce_config import EnforceConfig
from lintro.config.lintro_config import LintroConfig
from lintro.models.core.subprocess_result import SubprocessResult
from lintro.models.core.tool_outcome import Checked, FixMeasured, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.black.black_issue import BlackIssue
from lintro.tools.black.definition import BlackPlugin
from lintro.tools.core.line_length_checker import (
    LineLengthCheckUnavailableError,
    LineLengthViolation,
    RuffNotFoundError,
)
from lintro.tools.core.verify_pass import (
    VerifyOutcome,
    VerifyScope,
    VerifyStatus,
    fold_verify_results,
    run_verify_pass,
)
from lintro.utils.config_priority import mark_inherited_line_length
from tests.unit.tools.subprocess_helpers import subprocess_result


@dataclass
class _Run:
    """What one plugin call handed to Black and to the E501 supplement."""

    result: ToolResult
    black: list[list[str]]
    supplement: list[tuple[list[str], int | None]]
    outcome: VerifyOutcome | None = None

    def black_files(self) -> list[list[str]]:
        """Return the file names each Black invocation was given.

        Returns:
            One sorted list of base names per invocation, in call order.
        """
        return [
            sorted(Path(arg).name for arg in cmd if arg.endswith(".py"))
            for cmd in self.black
        ]

    def supplement_lengths(self) -> dict[str, int | None]:
        """Return the length each file's E501 pass used.

        Returns:
            Line length by file base name, across every supplement pass.
        """
        return {
            Path(name).name: length
            for names, length in self.supplement
            for name in names
        }


@pytest.fixture(autouse=True)
def _no_user_config(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[None, None, None]:
    """Keep Black's user-level configuration out of these projects.

    Args:
        tmp_path_factory: Factory for an empty directory.
        monkeypatch: Environment isolation.

    Yields:
        None: While the user-level configuration is absent.
    """
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path_factory.mktemp("xdg")))
    yield


def _tree(root: Path, projects: dict[str, int | None]) -> None:
    """Create a repository whose subdirectories are Black projects.

    Args:
        root: Repository root; gets a ``.git`` and a Black table with no length.
        projects: Subdirectory to its ``[tool.black] line-length``; None
            leaves the subdirectory without its own configuration.
    """
    (root / ".git").mkdir(parents=True)
    (root / "pyproject.toml").write_text("[tool.black]\n")
    for name, length in projects.items():
        (root / name).mkdir()
        (root / name / f"{name}_mod.py").write_text("x = 1\n")
        if length is not None:
            (root / name / "pyproject.toml").write_text(
                f"[tool.black]\nline-length = {length}\n",
            )


@dataclass
class _Recording:
    """Every Black argv and E501 pass a patched plugin made."""

    black: list[list[str]]
    supplement: list[tuple[list[str], int | None]]


@contextmanager
def _recording(
    plugin: BlackPlugin,
    *,
    enforce: int | None,
    findings: Callable[[list[str]], list[LineLengthViolation]] | None,
    black_result: Callable[[list[str]], SubprocessResult] | None,
) -> Iterator[_Recording]:
    """Patch Black and the E501 pass, recording what the plugin hands them.

    Args:
        plugin: Black plugin under test.
        enforce: ``enforce.line_length``, or None.
        findings: Violations for a supplement pass, given its files.
        black_result: Black's native result for a command, or None for clean.

    Yields:
        _Recording: The recording, filled as the plugin runs.
    """
    recording = _Recording([], [])

    def fake_black(*, cmd: list[str], **_kwargs: object) -> SubprocessResult:
        recording.black.append(list(cmd))
        return black_result(cmd) if black_result else subprocess_result(True, "")

    def fake_supplement(**kwargs: Any) -> list[LineLengthViolation]:
        files = list(kwargs["files"])
        recording.supplement.append((files, kwargs["line_length"]))
        return findings(files) if findings else []

    config = LintroConfig(enforce=EnforceConfig(line_length=enforce))
    with (
        patch.object(plugin, "_get_lintro_config", return_value=config),
        patch.object(plugin, "_run_subprocess_result", side_effect=fake_black),
        patch(
            "lintro.tools.black.definition.check_line_length_violations",
            side_effect=fake_supplement,
        ),
    ):
        yield recording


def _run(
    plugin: BlackPlugin,
    action: str,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    enforce: int | None = None,
    findings: Callable[[list[str]], list[LineLengthViolation]] | None = None,
    black_result: Callable[[list[str]], SubprocessResult] | None = None,
    cwd: Path | None = None,
) -> _Run:
    """Run the plugin on a tree with Black and the E501 pass recorded.

    Args:
        plugin: Black plugin under test.
        action: ``check`` or ``fix``.
        root: Directory handed to lintro.
        monkeypatch: Moves the working directory to ``root``.
        enforce: ``enforce.line_length``, or None.
        findings: Violations for a supplement pass, given its files.
        black_result: Black's native result for a command, or None for clean.
        cwd: Working directory of the run, ``root`` by default.

    Returns:
        The result with every Black argv and supplement call.
    """
    monkeypatch.chdir(cwd or root)
    with _recording(
        plugin,
        enforce=enforce,
        findings=findings,
        black_result=black_result,
    ) as recording:
        result = getattr(plugin, action)([str(root)], {})
    return _Run(result, recording.black, recording.supplement)


def _run_verify(
    plugin: BlackPlugin,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    scope: VerifyScope,
    *,
    findings: Callable[[list[str]], list[LineLengthViolation]],
) -> _Run:
    """Run the plugin's check through ``run_verify_pass`` over a scope.

    Args:
        plugin: Black plugin under test.
        root: Working directory of the run.
        monkeypatch: Moves the working directory to ``root``.
        scope: The files the verify pass covers.
        findings: Violations for a supplement pass, given its files.

    Returns:
        The verify result and outcome, with every Black and supplement call.
    """
    monkeypatch.chdir(root)
    with _recording(
        plugin,
        enforce=None,
        findings=findings,
        black_result=None,
    ) as recording:
        outcome = run_verify_pass(
            tools_to_run=["black"],
            scope=scope,
            configure=lambda tool_name: plugin,
        )[0]
    return _Run(
        cast(ToolResult, outcome.result),
        recording.black,
        recording.supplement,
        outcome,
    )


@pytest.mark.parametrize("action", ["check", "fix"])
def test_nested_project_supplement_uses_the_length_black_discovers(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    """The reproduction: a nested ``[tool.black]`` sets the E501 length.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
        action: ``check`` or ``fix``.
    """
    _tree(tmp_path, {"pkg": 120})

    run = _run(black_plugin, action, tmp_path / "pkg", monkeypatch, cwd=tmp_path)

    assert_that(run.result.success).is_true()
    assert_that(run.supplement_lengths()).is_equal_to({"pkg_mod.py": 120})
    for command in run.black:
        assert_that(command).does_not_contain("--line-length")


@pytest.mark.parametrize("action", ["check", "fix"])
def test_sibling_projects_run_black_and_supplement_per_project(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    """Two projects with different lengths never share an invocation.

    Black would read one config for both files, so each project gets its own
    Black run and E501 pass at its own length.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
        action: ``check`` or ``fix``.
    """
    _tree(tmp_path, {"a": 100, "b": 120})

    run = _run(black_plugin, action, tmp_path, monkeypatch)

    assert_that(run.result.success).is_true()
    assert_that(run.supplement_lengths()).is_equal_to(
        {"a_mod.py": 100, "b_mod.py": 120},
    )
    for names in run.black_files():
        assert_that(names).is_length(1)
    assert_that(
        {name for names in run.black_files() for name in names},
    ).is_equal_to({"a_mod.py", "b_mod.py"})


def test_files_sharing_a_config_stay_one_batch(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Efficient batching: one config means one Black run and one E501 pass.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
    """
    _tree(tmp_path, {"a": None, "b": None})

    run = _run(black_plugin, "check", tmp_path, monkeypatch)

    assert_that(run.black_files()).is_equal_to([["a_mod.py", "b_mod.py"]])
    assert_that(run.supplement).is_length(1)
    assert_that(run.supplement[0][1]).is_none()


@pytest.mark.parametrize("action", ["check", "fix"])
def test_explicit_length_overrides_nested_projects(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    """``enforce.line_length`` wins over every nested table and keeps one batch.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
        action: ``check`` or ``fix``.
    """
    _tree(tmp_path, {"a": 100, "b": 120})

    run = _run(black_plugin, action, tmp_path, monkeypatch, enforce=90)

    assert_that(run.supplement_lengths()).is_equal_to(
        {"a_mod.py": 90, "b_mod.py": 90},
    )
    for names in run.black_files():
        assert_that(names).is_equal_to(["a_mod.py", "b_mod.py"])
    for command in run.black:
        assert_that(command).contains("--line-length", "90")


def test_option_overrides_nested_projects(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ``line_length`` option is an explicit length too.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
    """
    _tree(tmp_path, {"a": 100, "b": 120})
    black_plugin.set_options(line_length=95)

    run = _run(black_plugin, "check", tmp_path, monkeypatch)

    assert_that(set(run.supplement_lengths().values())).is_equal_to({95})
    assert_that(run.black_files()).is_equal_to([["a_mod.py", "b_mod.py"]])


@pytest.mark.parametrize("action", ["check", "fix"])
def test_root_only_config_keeps_the_supplement_on_ruffs_own_config(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    """Control: the loaded root ``[tool.black]`` length is not fed to E501.

    That is what main does, and #3079 requires single-root behaviour to stay
    as it was: with no option set, the supplement reads Ruff's own config.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
        action: ``check`` or ``fix``.
    """
    _tree(tmp_path, {"a": None, "b": None})
    (tmp_path / "pyproject.toml").write_text("[tool.black]\nline-length = 110\n")

    run = _run(black_plugin, action, tmp_path, monkeypatch)

    assert_that(run.supplement_lengths()).is_equal_to(
        {"a_mod.py": None, "b_mod.py": None},
    )
    for names in run.black_files():
        assert_that(names).is_equal_to(["a_mod.py", "b_mod.py"])
    for command in run.black:
        assert_that(command).does_not_contain("--line-length")


@pytest.mark.parametrize("action", ["check", "fix"])
def test_unparseable_config_fails_before_anything_runs(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    """A config Black cannot read fails visibly instead of using a default.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
        action: ``check`` or ``fix``.
    """
    _tree(tmp_path, {"pkg": None})
    broken = tmp_path / "pkg" / "pyproject.toml"
    broken.write_text("[tool.black]\nline-length = \n")

    run = _run(black_plugin, action, tmp_path, monkeypatch)

    assert_that(run.result.success).is_false()
    assert_that(run.result.execution_failed).is_true()
    assert_that(run.result.output).contains(str(broken), "pkg_mod.py")
    assert_that(run.black).is_empty()
    assert_that(run.supplement).is_empty()
    assert_that(black_plugin.incremental_checked).is_empty()
    if action == "fix":
        assert_that(run.result.residual_unknown).is_true()


def test_findings_from_every_group_are_reported_and_recorded(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Findings of each group add up, and all files count as checked.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
    """
    _tree(tmp_path, {"a": 100, "b": 120})

    def findings(files: list[str]) -> list[LineLengthViolation]:
        return [
            LineLengthViolation(
                file=str(tmp_path / name),
                line=1,
                column=9,
                message="Line too long",
            )
            for name in files
            if name.endswith("b_mod.py")
        ]

    run = _run(black_plugin, "check", tmp_path, monkeypatch, findings=findings)

    assert_that(run.result.success).is_false()
    assert_that(run.result.issues_count).is_equal_to(1)
    assert_that(run.result.findings_complete).is_true()
    assert_that(
        sorted(Path(f).name for f in black_plugin.incremental_checked),
    ).is_equal_to(
        ["a_mod.py", "b_mod.py"],
    )


def test_one_group_failing_leaves_nothing_recorded_as_checked(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A supplement that did not run in one group proves nothing for any file.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
    """
    _tree(tmp_path, {"a": 100, "b": 120})

    def fail_second(files: list[str]) -> list[LineLengthViolation]:
        if any(name.endswith("b_mod.py") for name in files):
            raise LineLengthCheckUnavailableError("ruff crashed")
        return []

    run = _run(black_plugin, "check", tmp_path, monkeypatch, findings=fail_second)

    assert_that(run.result.success).is_false()
    assert_that(run.result.execution_failed).is_true()
    assert_that(run.result.findings_complete).is_false()
    assert_that(black_plugin.incremental_checked).is_empty()
    assert_that(run.result.output).contains("ruff crashed")


def test_fix_counts_findings_across_groups(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fix accounting sums every group's unwrappable lines.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
    """
    _tree(tmp_path, {"a": 100, "b": 120})

    def findings(files: list[str]) -> list[LineLengthViolation]:
        return [
            LineLengthViolation(str(tmp_path / n), 1, 9, "Line too long") for n in files
        ]

    run = _run(black_plugin, "fix", tmp_path, monkeypatch, findings=findings)

    assert_that(run.result.success).is_false()
    assert_that(run.result.remaining_issues_count).is_equal_to(2)
    assert_that(run.result.initial_issues_count).is_equal_to(2)
    assert_that(run.result.fixed_issues_count).is_equal_to(0)


def _e501(path: Path) -> BlackIssue:
    """Build an unwrappable-line finding.

    Args:
        path: File the finding names.

    Returns:
        The E501 finding.
    """
    return BlackIssue(
        file=str(path),
        line=1,
        column=9,
        code="E501",
        message="Line 1 exceeds line length limit (Line too long (110 > 105))",
        severity="error",
        fixable=False,
    )


@pytest.mark.parametrize("ruff_present", [False, True], ids=["skipped", "measured"])
def test_verify_fold_keeps_unmeasured_e501_as_remaining(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ruff_present: bool,
) -> None:
    """A verify group whose E501 pass did not run never counts E501 as fixed.

    The check answers for Black's own findings, so the fold would otherwise
    supersede every pre-fix finding on the scope, including the E501 that no
    pass re-examined. Control: when the pass ran and found nothing, it is fixed.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
        ruff_present: Whether Ruff ran for the second group.
    """
    _tree(tmp_path, {"a": 100, "b": 120})
    second = tmp_path / "b" / "b_mod.py"

    def second_group_without_ruff(files: list[str]) -> list[LineLengthViolation]:
        if not ruff_present and any(name.endswith("b_mod.py") for name in files):
            raise RuffNotFoundError("Ruff not found in PATH")
        return []

    verify = _run(
        black_plugin,
        "check",
        tmp_path,
        monkeypatch,
        findings=second_group_without_ruff,
    ).result
    before = _e501(second)
    mutation = ToolResult.from_outcome(
        ToolOutcome(
            execution=Checked(success=False, inspected_files=True),
            accounting=FixMeasured(initial=1, fixed=0, remaining=1),
            issues_count=1,
        ),
        name="black",
        issues=[before],
        initial_issues=[before],
        cwd=str(tmp_path),
    )
    results = [mutation]

    fold_verify_results(
        mutation_results=results,
        verify_results=[
            VerifyOutcome(tool="black", result=verify, status=VerifyStatus.VERIFIED),
        ],
        scope=VerifyScope(
            files=(str(tmp_path / "a" / "a_mod.py"), str(second)),
            narrowed=True,
        ),
    )

    folded = results[0]
    assert_that(folded.remaining_issues_count).is_equal_to(0 if ruff_present else 1)
    assert_that(folded.fixed_issues_count).is_equal_to(1 if ruff_present else 0)
    assert_that(
        [i.code for i in folded.issues if isinstance(i, BlackIssue)],
    ).is_equal_to(
        [] if ruff_present else ["E501"],
    )
    if not ruff_present:
        assert_that(folded.success).is_false()


def test_fix_keeps_earlier_groups_findings_when_a_later_group_cannot_parse(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A syntax error in a later group aborts before writes but loses nothing.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
    """
    _tree(tmp_path, {"a": 100, "b": 120})
    (tmp_path / "b" / "b_mod.py").write_text("def f(:\n")
    message = "error: cannot format b/b_mod.py: Cannot parse: 1:6: def f(:"

    def first_group_has_e501(files: list[str]) -> list[LineLengthViolation]:
        return [
            LineLengthViolation(str(tmp_path / "a" / "a_mod.py"), 1, 9, "Line too long")
            for name in files
            if name.endswith("a_mod.py")
        ]

    def black_syntax_error(cmd: list[str]) -> SubprocessResult:
        if any(arg.endswith("b_mod.py") for arg in cmd):
            return SubprocessResult(123, "", message, message)
        return subprocess_result(True, "")

    run = _run(
        black_plugin,
        "fix",
        tmp_path,
        monkeypatch,
        findings=first_group_has_e501,
        black_result=black_syntax_error,
    )

    assert_that(run.result.execution_failed).is_true()
    assert_that([Path(i.file).name for i in run.result.issues]).contains("a_mod.py")
    assert_that([Path(i.file).name for i in run.result.initial_issues]).is_equal_to(
        ["a_mod.py"],
    )
    for command in run.black:
        assert_that(command).contains("--check")


def test_sibling_git_roots_without_config_do_not_share_an_invocation(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two repositories under a parent with a Black length run separately.

    Together Black would read the parent's table; alone it reads none, so the
    E501 pass must not be told a length for either.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Parent directory.
        monkeypatch: Working-directory isolation.
    """
    (tmp_path / "pyproject.toml").write_text("[tool.black]\nline-length = 110\n")
    for name in ("first", "second"):
        (tmp_path / name / ".git").mkdir(parents=True)
        (tmp_path / name / f"{name}_mod.py").write_text("x = 1\n")

    run = _run(black_plugin, "check", tmp_path, monkeypatch)

    assert_that(run.black_files()).is_equal_to([["first_mod.py"], ["second_mod.py"]])
    assert_that(run.supplement_lengths()).is_equal_to(
        {"first_mod.py": None, "second_mod.py": None},
    )


def _flags(run: _Run, file: str) -> list[list[str]]:
    """Return every ``--line-length`` flag pair Black was given for a file.

    Args:
        run: The recorded plugin call.
        file: Base name of a file in the Black invocation.

    Returns:
        One list of flag values per Black command that named the file.
    """
    return [
        [cmd[i + 1] for i, arg in enumerate(cmd[:-1]) if arg == "--line-length"]
        for cmd in run.black
        if any(Path(arg).name == file for arg in cmd)
    ]


def test_check_timeout_in_a_later_group_keeps_earlier_findings(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A timeout is incomplete, but the findings already measured are kept.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
    """
    _tree(tmp_path, {"a": 100, "b": 120})

    def first_group_has_e501(files: list[str]) -> list[LineLengthViolation]:
        return [
            LineLengthViolation(str(tmp_path / "a" / "a_mod.py"), 1, 9, "Line too long")
            for name in files
            if name.endswith("a_mod.py")
        ]

    def second_group_hangs(cmd: list[str]) -> SubprocessResult:
        if any(arg.endswith("b_mod.py") for arg in cmd):
            raise subprocess.TimeoutExpired(cmd, 30)
        return subprocess_result(True, "")

    run = _run(
        black_plugin,
        "check",
        tmp_path,
        monkeypatch,
        findings=first_group_has_e501,
        black_result=second_group_hangs,
    )

    assert_that(run.result.timed_out).is_true()
    assert_that(run.result.success).is_false()
    assert_that([Path(i.file).name for i in run.result.issues]).is_equal_to(
        ["a_mod.py"],
    )
    assert_that(run.result.issues_count).is_equal_to(1)


def test_failing_diff_pass_keeps_earlier_groups_previews(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A later ``--diff`` pass that fails does not drop completed previews.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
    """
    _tree(tmp_path, {"a": 100, "b": 120})
    black_plugin.set_options(diff=True)
    message = "error: cannot format b/b_mod.py: Cannot parse: 1:6: def f(:"

    def second_group_fails(cmd: list[str]) -> SubprocessResult:
        if any(arg.endswith("b_mod.py") for arg in cmd):
            return SubprocessResult(123, "", message, message)
        return subprocess_result(True, f"would reformat {tmp_path / 'a' / 'a_mod.py'}")

    run = _run(
        black_plugin,
        "fix",
        tmp_path,
        monkeypatch,
        black_result=second_group_fails,
    )

    assert_that(run.result.execution_failed).is_true()
    assert_that([Path(i.file).name for i in run.result.issues]).contains("a_mod.py")
    for command in run.black:
        assert_that(command).contains("--diff")


def _inherit(plugin: BlackPlugin, root: Path, length: int) -> None:
    """Give the plugin a ``line_length`` that only the root config supplied.

    Args:
        plugin: Black plugin under test.
        root: Repository root; its ``[tool.black]`` gets ``length``.
        length: The root's ``line-length``.
    """
    (root / "pyproject.toml").write_text(f"[tool.black]\nline-length = {length}\n")
    plugin.set_options(line_length=length)
    mark_inherited_line_length(plugin)


def test_inherited_root_length_gives_way_to_a_nested_project(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Config loading fills ``line_length`` from the root ``[tool.black]``.

    That is not a request made to lintro, so it must not override a nested
    project's own length, in Black's argv or in the E501 pass.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
    """
    _tree(tmp_path, {"pkg": 120, "other": None})
    _inherit(black_plugin, tmp_path, 88)

    run = _run(black_plugin, "check", tmp_path, monkeypatch)

    assert_that(run.supplement_lengths()).is_equal_to(
        {"pkg_mod.py": 120, "other_mod.py": 88},
    )
    assert_that(_flags(run, "pkg_mod.py")).is_equal_to([[]])
    assert_that(_flags(run, "other_mod.py")).is_equal_to([["88"]])


def test_inherited_length_alone_keeps_main_behaviour(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Control: with no nested project, an inherited length acts as before.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
    """
    _tree(tmp_path, {"a": None, "b": None})
    _inherit(black_plugin, tmp_path, 110)

    run = _run(black_plugin, "check", tmp_path, monkeypatch)

    assert_that(run.black_files()).is_equal_to([["a_mod.py", "b_mod.py"]])
    assert_that(run.supplement_lengths()).is_equal_to(
        {"a_mod.py": 110, "b_mod.py": 110},
    )
    assert_that(_flags(run, "a_mod.py")).is_equal_to([["110"]])


def test_requested_length_still_overrides_a_nested_project(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A length someone gave lintro or the tool, not the root file, wins.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
    """
    _tree(tmp_path, {"pkg": 120, "other": None})
    (tmp_path / "pyproject.toml").write_text("[tool.black]\nline-length = 88\n")
    black_plugin.set_options(line_length=88)

    run = _run(black_plugin, "check", tmp_path, monkeypatch)

    assert_that(run.black_files()).is_equal_to([["other_mod.py", "pkg_mod.py"]])
    assert_that(set(run.supplement_lengths().values())).is_equal_to({88})


def test_verify_pass_and_fold_keep_one_finding_per_file_when_one_group_skips(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A measured group replaces its own finding; a skipped one keeps its own.

    Each group starts with one unchanged E501. Group A's E501 pass runs and
    reports it again, group B's has no Ruff. Marking E501 unmeasured for the
    whole run would keep A's original beside A's new finding (three from two).

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
    """
    _tree(tmp_path, {"a": 100, "b": 120})
    first = tmp_path / "a" / "a_mod.py"
    second = tmp_path / "b" / "b_mod.py"

    def a_measured_b_skipped(files: list[str]) -> list[LineLengthViolation]:
        if any(name.endswith("b_mod.py") for name in files):
            raise RuffNotFoundError("Ruff not found in PATH")
        return [LineLengthViolation(str(first), 1, 9, "Line too long (110 > 100)")]

    scope = VerifyScope(files=(str(first), str(second)), narrowed=True)
    run = _run_verify(
        black_plugin,
        tmp_path,
        monkeypatch,
        scope,
        findings=a_measured_b_skipped,
    )
    before = [_e501(first), _e501(second)]
    mutation = ToolResult.from_outcome(
        ToolOutcome(
            execution=Checked(success=False, inspected_files=True),
            accounting=FixMeasured(initial=2, fixed=0, remaining=2),
            issues_count=2,
        ),
        name="black",
        issues=before,
        initial_issues=before,
        cwd=str(tmp_path),
    )
    results = [mutation]

    assert_that(run.outcome).is_not_none()
    assert_that(cast(VerifyOutcome, run.outcome).status).is_equal_to(
        VerifyStatus.VERIFIED,
    )
    fold_verify_results(
        mutation_results=results,
        verify_results=[cast(VerifyOutcome, run.outcome)],
        scope=scope,
    )

    folded = results[0]
    assert_that(sorted(Path(i.file).name for i in folded.issues)).is_equal_to(
        ["a_mod.py", "b_mod.py"],
    )
    assert_that(folded.initial_issues_count).is_equal_to(2)
    assert_that(folded.fixed_issues_count).is_equal_to(0)
    assert_that(folded.remaining_issues_count).is_equal_to(2)


@pytest.mark.parametrize("explicit", [95, 88], ids=["different", "equal-to-inherited"])
def test_explicit_length_set_after_an_inherited_one_wins(
    black_plugin: BlackPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    explicit: int,
) -> None:
    """A later explicit ``line_length`` on the same plugin is not inherited.

    Config loading inherits the root's 88 first. A later
    ``set_options(line_length=...)``, as ``--tool-options`` does, replaces it,
    and must override the nested project's 120 in Black's argv and the E501
    pass, even when it happens to equal the inherited value.

    Args:
        black_plugin: Black plugin under test.
        tmp_path: Repository.
        monkeypatch: Working-directory isolation.
        explicit: The length set after the inherited one.
    """
    _tree(tmp_path, {"pkg": 120, "other": None})
    _inherit(black_plugin, tmp_path, 88)
    black_plugin.set_options(line_length=explicit)

    run = _run(black_plugin, "check", tmp_path, monkeypatch)

    assert_that(run.black_files()).is_equal_to([["other_mod.py", "pkg_mod.py"]])
    assert_that(set(run.supplement_lengths().values())).is_equal_to({explicit})
    assert_that(_flags(run, "pkg_mod.py")).is_equal_to([[str(explicit)]])
