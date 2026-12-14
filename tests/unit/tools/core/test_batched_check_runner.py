"""Tests for the batched check runner (issue #3689).

The runner hands many files to one invocation. These tests pin the two
guarantees that make that safe: every batch fits the argv limit, and a batch
that crashes or times out is re-run one file at a time, so a batch failure
never hides another file's findings or reads as clean.
"""

from __future__ import annotations

import subprocess  # nosec B404 - only TimeoutExpired is constructed here
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import cast
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.models.core.subprocess_result import SubprocessResult
from lintro.parsers.pydoclint.pydoclint_parser import parse_pydoclint_output
from lintro.plugins.base import PreparedExecution
from lintro.tools.core.argv_batching import argv_cost
from lintro.tools.core.check_runner import (
    LINE_SEPARATORS,
    has_line_separator,
    plan_batches,
    run_batched_check,
)
from lintro.tools.pydoclint.definition import (
    PYDOCLINT_CHECK_POLICY,
    PydoclintPlugin,
    pydoclint_crashed,
)

#: Command prefix the pydoclint plugin builds with its default options.
PREFIX: list[str] = ["pydoclint", "--quiet"]

#: Total argv budget large enough that no test's files are split by it.
GENEROUS_BUDGET: int = 1_000_000

#: Paths exercising multi-byte encodings and embedded spaces.
AWKWARD_PATHS: list[str] = [
    "src/plain.py",
    "src/with space/module.py",
    "src/ünïcödé/模块.py",
    "src/emoji 🐍/x.py",
    "a" * 40 + "/b.py",
]


@pytest.fixture(autouse=True)
def _stub_version_check() -> Iterator[None]:
    """Stub the version precheck for the whole test.

    Yields:
        None: While ``verify_tool_version`` is patched out.
    """
    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        yield


@pytest.fixture
def modules(tmp_path: Path) -> list[Path]:
    """Write three Python modules for the runner to check.

    Args:
        tmp_path: Temporary directory for the files.

    Returns:
        The created module paths.
    """
    paths = [tmp_path / "a.py", tmp_path / "with space.py", tmp_path / "ü.py"]
    for path in paths:
        path.write_text('"""Module."""\n')
    return paths


def _finding(file_path: str) -> str:
    """Render one pydoclint finding for a file.

    Args:
        file_path: File the finding belongs to.

    Returns:
        pydoclint's text report for that file.
    """
    return f"{file_path}\n    3: DOC201: Missing return section\n"


def _fake_pydoclint(
    *,
    batch: SubprocessResult | None,
) -> Callable[..., SubprocessResult]:
    """Build a fake subprocess that fails batches and answers single files.

    Args:
        batch: Result returned for any invocation handed more than one file,
            or ``None`` to time such an invocation out.

    Returns:
        A ``_run_subprocess_result`` replacement.
    """

    def run(*, cmd: list[str], **kwargs: object) -> SubprocessResult:
        """Answer one invocation.

        Args:
            cmd: Command line the runner built.
            **kwargs: Remaining subprocess options, unused.

        Returns:
            The canned result for this invocation.

        Raises:
            subprocess.TimeoutExpired: For a batch when ``batch`` is ``None``.
        """
        files = cmd[len(PREFIX) :]
        if len(files) > 1:
            if batch is None:
                raise subprocess.TimeoutExpired(cmd, 1)
            return batch
        report = _finding(files[0])
        return SubprocessResult(1, report, "", report)

    return run


def _prepare(plugin: PydoclintPlugin, paths: list[Path]) -> PreparedExecution:
    """Prepare a pydoclint run over the given files.

    Args:
        plugin: Plugin to prepare.
        paths: Files to check.

    Returns:
        The prepared execution context.
    """
    ctx = plugin.prepare(paths=[str(path) for path in paths], options={})
    assert_that(ctx).is_instance_of(PreparedExecution)
    return cast(PreparedExecution, ctx)


def _scripted(
    answers: dict[str, list[SubprocessResult | None]],
    calls: list[list[str]],
) -> Callable[..., SubprocessResult]:
    """Build a fake subprocess that answers each file from a script.

    A multi-file invocation is answered clean. A single file pops its next
    scripted answer, where ``None`` means the run times out.

    Args:
        answers: Answers per file, consumed in order.
        calls: Receives the file arguments of every invocation.

    Returns:
        A ``_run_subprocess_result`` replacement.
    """

    def run(*, cmd: list[str], **kwargs: object) -> SubprocessResult:
        """Answer one invocation.

        Args:
            cmd: Command line the runner built.
            **kwargs: Remaining subprocess options, unused.

        Returns:
            The scripted result for this invocation.

        Raises:
            subprocess.TimeoutExpired: When the scripted answer is ``None``.
        """
        files = cmd[len(PREFIX) :]
        calls.append(files)
        if len(files) > 1:
            return SubprocessResult(0, "", "", "")
        answer = answers[files[0]].pop(0)
        if answer is None:
            raise subprocess.TimeoutExpired(cmd, 1)
        return answer

    return run


CLEAN_RUN = SubprocessResult(0, "", "", "")
CRASH = "Traceback (most recent call last):\nRuntimeError: boom\n"
CRASHED_RUN = SubprocessResult(2, CRASH, "", CRASH)


@pytest.mark.parametrize(
    ("first", "timed_out"),
    [(None, True), (CRASHED_RUN, False)],
    ids=["timeout", "crash"],
)
def test_a_lone_file_runs_once_and_its_failure_stands(
    modules: list[Path],
    first: SubprocessResult | None,
    timed_out: bool,
) -> None:
    """A one-file run is never retried, so a failure cannot turn into a pass.

    Args:
        modules: Modules the runner is pointed at.
        first: The file's only expected answer; ``None`` times out.
        timed_out: Expected ``timed_out`` verdict.
    """
    plugin = PydoclintPlugin()
    lone = str(modules[0])
    calls: list[list[str]] = []
    fake = _scripted({lone: [first, CLEAN_RUN]}, calls)

    with patch.object(plugin, "_run_subprocess_result", side_effect=fake):
        result = plugin.check([lone], {})

    assert_that(calls).is_equal_to([[lone]])
    assert_that(result.success).is_false()
    assert_that(result.timed_out).is_equal_to(timed_out)
    assert_that(result.execution_failed).is_true()


def test_a_one_file_tail_runs_once_and_keeps_its_timeout(
    modules: list[Path],
) -> None:
    """The last batch holding one file is not retried after timing out.

    Args:
        modules: Modules the runner is pointed at.
    """
    plugin = PydoclintPlugin()
    ctx = _prepare(plugin, modules)
    tail = ctx.files[-1]
    calls: list[list[str]] = []
    fake = _scripted({tail: [None, CLEAN_RUN]}, calls)

    with patch.object(plugin, "_run_subprocess_result", side_effect=fake):
        result = run_batched_check(
            ctx,
            plugin=plugin,
            command_prefix=PREFIX,
            parse=lambda output: parse_pydoclint_output(output=output),
            policy=PYDOCLINT_CHECK_POLICY,
            max_files=2,
            budget=GENEROUS_BUDGET,
        )

    assert_that(calls).is_equal_to([ctx.files[:2], [tail]])
    assert_that(result.success).is_false()
    assert_that(result.timed_out).is_true()


def test_a_collapsed_argv_budget_runs_each_file_once(
    modules: list[Path],
) -> None:
    """A budget too small for two paths gives every file one invocation.

    Args:
        modules: Modules the runner is pointed at.
    """
    plugin = PydoclintPlugin()
    ctx = _prepare(plugin, modules)
    first, *rest = ctx.files
    calls: list[list[str]] = []
    answers: dict[str, list[SubprocessResult | None]] = {
        first: [None, CLEAN_RUN],
        **{path: [CLEAN_RUN] for path in rest},
    }

    with patch.object(
        plugin,
        "_run_subprocess_result",
        side_effect=_scripted(answers, calls),
    ):
        result = run_batched_check(
            ctx,
            plugin=plugin,
            command_prefix=PREFIX,
            parse=lambda output: parse_pydoclint_output(output=output),
            policy=PYDOCLINT_CHECK_POLICY,
            budget=1,
        )

    assert_that(calls).is_equal_to([[path] for path in ctx.files])
    assert_that(result.success).is_false()
    assert_that(result.timed_out).is_true()


@pytest.mark.parametrize("separator", sorted(LINE_SEPARATORS))
def test_a_path_with_a_line_separator_gets_its_own_batch(separator: str) -> None:
    """Such a path is split out without reordering the files around it.

    Args:
        separator: Line separator embedded in one path.
    """
    odd = f"src/b{separator} bad.py"
    files = ["src/a.py", "src/c.py", odd, "src/d.py", "src/e.py"]

    batches = plan_batches(files, command_prefix=PREFIX, budget=GENEROUS_BUDGET)

    assert_that(batches).is_equal_to(
        [["src/a.py", "src/c.py"], [odd], ["src/d.py", "src/e.py"]],
    )


def test_line_separators_are_exactly_what_splitlines_splits_on() -> None:
    """The isolation set matches ``str.splitlines()`` for every BMP character."""
    splitting = {
        chr(code)
        for code in range(0x10000)
        if not 0xD800 <= code <= 0xDFFF and len(f"a{chr(code)}b".splitlines()) > 1
    }

    assert_that(splitting).is_equal_to(set(LINE_SEPARATORS))
    assert_that(has_line_separator("src/plain name.py")).is_false()


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows file names cannot contain a newline",
)
def test_a_newline_file_name_runs_alone_and_fails_explicitly(
    modules: list[Path],
    tmp_path: Path,
) -> None:
    """A file name split by a newline cannot hand its findings to a neighbour.

    The odd file's report splits its own header, so its finding cannot be
    attributed. It must surface as an execution error, while the ordinary
    files are still checked together.

    Args:
        modules: Modules the runner is pointed at.
        tmp_path: Directory holding the modules.
    """
    odd = tmp_path / "b\n bad.py"
    odd.write_text('"""Module."""\n')
    plugin = PydoclintPlugin()
    calls: list[list[str]] = []

    def run(*, cmd: list[str], **kwargs: object) -> SubprocessResult:
        """Report one finding for every file handed over.

        Args:
            cmd: Command line the runner built.
            **kwargs: Remaining subprocess options, unused.

        Returns:
            pydoclint's report for those files.
        """
        files = cmd[len(PREFIX) :]
        calls.append(files)
        report = "".join(_finding(path) for path in files)
        return SubprocessResult(1, report, "", report)

    with (
        patch(
            "lintro.tools.core.argv_batching.argv_byte_budget",
            return_value=GENEROUS_BUDGET,
        ),
        patch.object(plugin, "_run_subprocess_result", side_effect=run),
    ):
        result = plugin.check([str(path) for path in [*modules, odd]], {})

    # Discovery sorts the files: a.py, the odd name, then the other two.
    assert_that(calls).is_equal_to(
        [[str(modules[0])], [str(odd)], [str(modules[1]), str(modules[2])]],
    )
    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.output).is_not_none().contains(str(odd))
    assert_that(sorted(issue.file for issue in result.issues)).is_equal_to(
        sorted(str(path) for path in modules),
    )


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows file names cannot contain a newline",
)
@pytest.mark.parametrize(
    "odd_name",
    ["a.py\n bad.py", "b\na.py"],
    ids=["path-prefix-fragment", "bare-name-fragment"],
)
def test_a_split_header_cannot_hand_findings_to_a_real_neighbour(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    odd_name: str,
) -> None:
    """A header fragment that reads as a path never names the real ``a.py``.

    The odd file's header splits into fragments, and one fragment matches the
    header pattern: ``<dir>/a.py`` for the first name, ``a.py`` for the
    second. Run from the files' directory, either fragment names the real
    neighbour ``a.py``. The odd file's findings must be dropped and the file
    reported as an execution error, while the neighbour keeps exactly its own
    finding. Only the neighbour is recorded as checked.

    Args:
        tmp_path: Directory holding both files.
        monkeypatch: Changes into ``tmp_path`` so ``a.py`` is the neighbour.
        odd_name: File name holding a line separator.
    """
    monkeypatch.chdir(tmp_path)
    neighbour = tmp_path / "a.py"
    odd = tmp_path / odd_name
    for path in (neighbour, odd):
        path.write_text('"""Module."""\n')
    plugin = PydoclintPlugin()
    calls: list[list[str]] = []

    def run(*, cmd: list[str], **kwargs: object) -> SubprocessResult:
        """Report one finding per file, on line 3 for the odd file, else 7.

        Args:
            cmd: Command line the runner built.
            **kwargs: Remaining subprocess options, unused.

        Returns:
            pydoclint's report for those files.
        """
        files = cmd[len(PREFIX) :]
        calls.append(files)
        report = "".join(
            f"{path}\n    {3 if path == str(odd) else 7}: DOC201: Missing return\n"
            for path in files
        )
        return SubprocessResult(1, report, "", report)

    # The odd report on its own really does yield a finding on a fragment.
    stray = parse_pydoclint_output(f"{odd}\n    3: DOC201: Missing return\n")
    assert_that([issue.file for issue in stray]).is_length(1).does_not_contain(
        str(odd),
    )

    with (
        patch(
            "lintro.tools.core.argv_batching.argv_byte_budget",
            return_value=GENEROUS_BUDGET,
        ),
        patch.object(plugin, "_run_subprocess_result", side_effect=run),
    ):
        result = plugin.check([str(neighbour), str(odd)], {})

    assert_that(sorted(calls)).is_equal_to(sorted([[str(neighbour)], [str(odd)]]))
    assert_that([(issue.file, issue.line) for issue in result.issues]).is_equal_to(
        [(str(neighbour), 7)],
    )
    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.output).is_not_none().contains(
        f"Error processing {odd}: Findings cannot be attributed",
    )
    assert_that(plugin.incremental_checked).is_equal_to({str(neighbour)})


def test_a_line_separator_path_that_runs_clean_is_checked(
    tmp_path: Path,
) -> None:
    """A clean run needs no attribution, so the odd file is still checked.

    Args:
        tmp_path: Directory holding the file.
    """
    odd = tmp_path / "b\u2028a.py"
    odd.write_text('"""Module."""\n')
    plugin = PydoclintPlugin()

    with patch.object(plugin, "_run_subprocess_result", return_value=CLEAN_RUN):
        result = plugin.check([str(odd)], {})

    assert_that(result.success).is_true()
    assert_that(result.execution_failed).is_false()
    assert_that(result.issues).is_empty()
    assert_that(plugin.incremental_checked).is_equal_to({str(odd)})


@pytest.mark.parametrize("budget", [60, 120, 400, 10_000])
def test_batches_never_exceed_the_argv_budget(budget: int) -> None:
    """Every multi-file batch fits the budget, measured in encoded bytes.

    Args:
        budget: Total argv-byte budget for one command line.
    """
    files = AWKWARD_PATHS * 7

    batches = plan_batches(files, command_prefix=PREFIX, budget=budget)

    for batch in batches:
        if len(batch) > 1:
            assert_that(argv_cost([*PREFIX, *batch])).is_less_than_or_equal_to(budget)
    assert_that([path for batch in batches for path in batch]).is_equal_to(files)


def test_batches_respect_the_file_cap_and_keep_order() -> None:
    """A generous argv budget still splits at the per-invocation file cap."""
    files = [f"pkg/m{i}.py" for i in range(10)]

    batches = plan_batches(files, command_prefix=PREFIX, max_files=4)

    assert_that([len(batch) for batch in batches]).is_equal_to([4, 4, 2])
    assert_that([path for batch in batches for path in batch]).is_equal_to(files)


def test_a_file_cap_below_one_is_rejected() -> None:
    """A zero file cap could never make progress, so it is refused."""
    assert_that(plan_batches).raises(ValueError).when_called_with(
        ["a.py"],
        command_prefix=PREFIX,
        max_files=0,
    ).contains("at least 1")


def test_a_clean_batch_is_one_invocation_with_every_file(
    modules: list[Path],
) -> None:
    """Clean files are checked together and the run passes.

    Args:
        modules: Modules the runner is pointed at.
    """
    plugin = PydoclintPlugin()
    commands: list[list[str]] = []

    def run(*, cmd: list[str], **kwargs: object) -> SubprocessResult:
        """Record the command and answer clean.

        Args:
            cmd: Command line the runner built.
            **kwargs: Remaining subprocess options, unused.

        Returns:
            A clean result.
        """
        commands.append(cmd)
        return SubprocessResult(0, "", "", "")

    with (
        patch(
            "lintro.tools.core.argv_batching.argv_byte_budget",
            return_value=GENEROUS_BUDGET,
        ),
        patch.object(plugin, "_run_subprocess_result", side_effect=run),
    ):
        result = plugin.check([str(path) for path in modules], {})

    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)
    assert_that(commands).is_length(1)
    assert_that(sorted(commands[0][len(PREFIX) :])).is_equal_to(
        sorted(str(path) for path in modules),
    )


def test_a_crashing_batch_falls_back_and_reports_every_file(
    modules: list[Path],
) -> None:
    """A batch that dies without a report is re-run file by file.

    Args:
        modules: Modules the runner is pointed at.
    """
    plugin = PydoclintPlugin()
    traceback = "Traceback (most recent call last):\nRuntimeError: boom\n"
    fake = _fake_pydoclint(batch=SubprocessResult(1, traceback, "", traceback))

    with patch.object(plugin, "_run_subprocess_result", side_effect=fake):
        result = plugin.check([str(path) for path in modules], {})

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_false()
    assert_that(sorted(issue.file for issue in result.issues)).is_equal_to(
        sorted(str(path) for path in modules),
    )


def test_a_file_that_crashes_alone_still_fails_the_run(
    modules: list[Path],
) -> None:
    """The fallback keeps a file that crashes by itself as an execution error.

    Args:
        modules: Modules the runner is pointed at.
    """
    plugin = PydoclintPlugin()
    crasher = str(modules[1])
    traceback = "Traceback (most recent call last):\nRuntimeError: boom\n"
    fallback = _fake_pydoclint(batch=SubprocessResult(2, traceback, "", traceback))

    def run(*, cmd: list[str], **kwargs: object) -> SubprocessResult:
        """Crash on the crasher, delegate everything else.

        Args:
            cmd: Command line the runner built.
            **kwargs: Remaining subprocess options.

        Returns:
            The canned result for this invocation.
        """
        if cmd[len(PREFIX) :] == [crasher]:
            return SubprocessResult(2, traceback, "", traceback)
        return fallback(cmd=cmd, **kwargs)

    with patch.object(plugin, "_run_subprocess_result", side_effect=run):
        result = plugin.check([str(path) for path in modules], {})

    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.output).is_not_none().contains(crasher)
    assert_that(sorted(issue.file for issue in result.issues)).is_equal_to(
        sorted(str(path) for path in modules if str(path) != crasher),
    )


def test_a_timed_out_batch_falls_back_to_per_file_deadlines(
    modules: list[Path],
) -> None:
    """A slow batch is re-run per file instead of reading as clean.

    Args:
        modules: Modules the runner is pointed at.
    """
    plugin = PydoclintPlugin()
    fake = _fake_pydoclint(batch=None)

    with patch.object(plugin, "_run_subprocess_result", side_effect=fake):
        result = plugin.check([str(path) for path in modules], {})

    assert_that(result.timed_out).is_false()
    assert_that(result.issues_count).is_equal_to(len(modules))


def test_a_file_that_times_out_alone_reports_a_timeout(
    modules: list[Path],
) -> None:
    """When the fallback run times out too, the run is reported as timed out.

    Args:
        modules: Modules the runner is pointed at.
    """
    plugin = PydoclintPlugin()

    with patch.object(
        plugin,
        "_run_subprocess_result",
        side_effect=subprocess.TimeoutExpired(cmd=["pydoclint"], timeout=1),
    ):
        result = plugin.check([str(path) for path in modules], {})

    assert_that(result.success).is_false()
    assert_that(result.timed_out).is_true()
    assert_that(result.issues_count).is_equal_to(0)


def test_a_launch_error_on_a_batch_falls_back(modules: list[Path]) -> None:
    """An argv the OS refuses (``E2BIG``) is retried one file at a time.

    Args:
        modules: Modules the runner is pointed at.
    """
    plugin = PydoclintPlugin()

    def run(*, cmd: list[str], **kwargs: object) -> SubprocessResult:
        """Refuse batches, answer single files.

        Args:
            cmd: Command line the runner built.
            **kwargs: Remaining subprocess options, unused.

        Returns:
            A finding for the single file.

        Raises:
            OSError: For any multi-file argv.
        """
        files = cmd[len(PREFIX) :]
        if len(files) > 1:
            raise OSError(7, "Argument list too long")
        report = _finding(files[0])
        return SubprocessResult(1, report, "", report)

    with patch.object(plugin, "_run_subprocess_result", side_effect=run):
        result = plugin.check([str(path) for path in modules], {})

    assert_that(result.execution_failed).is_false()
    assert_that(result.issues_count).is_equal_to(len(modules))


def test_a_batch_that_crashed_after_reporting_findings_falls_back(
    modules: list[Path],
) -> None:
    """Partial findings followed by a traceback are not taken as a verdict.

    Args:
        modules: Modules the runner is pointed at.
    """
    plugin = PydoclintPlugin()
    partial = (
        _finding(str(modules[0]))
        + "Traceback (most recent call last):\nBrokenPipeError: [Errno 32]\n"
    )
    fake = _fake_pydoclint(batch=SubprocessResult(1, partial, "", partial))

    with patch.object(plugin, "_run_subprocess_result", side_effect=fake):
        result = plugin.check([str(path) for path in modules], {})

    assert_that(result.execution_failed).is_false()
    assert_that(sorted(issue.file for issue in result.issues)).is_equal_to(
        sorted(str(path) for path in modules),
    )


def test_pydoclint_crash_detection_ignores_ordinary_findings() -> None:
    """Only a real traceback line marks a run as crashed."""
    findings = _finding("pkg/traceback.py")

    assert_that(pydoclint_crashed(findings)).is_false()
    assert_that(
        pydoclint_crashed(findings + "Traceback (most recent call last):\n"),
    ).is_true()


def test_a_fallback_run_that_crashed_after_reporting_is_an_execution_error(
    modules: list[Path],
) -> None:
    """A lone file's findings followed by a traceback do not read as a verdict.

    The batch crashes after printing findings, so it falls back. One file then
    does the same on its own: its findings are kept, but the run is an
    execution error rather than a complete check.

    Args:
        modules: Modules the runner is pointed at.
    """
    plugin = PydoclintPlugin()
    crasher = str(modules[1])
    traceback = "Traceback (most recent call last):\nBrokenPipeError: [Errno 32]\n"
    calls: list[list[str]] = []

    def run(*, cmd: list[str], **kwargs: object) -> SubprocessResult:
        """Crash after the findings for batches and for the crasher.

        Args:
            cmd: Command line the runner built.
            **kwargs: Remaining subprocess options, unused.

        Returns:
            pydoclint's report for those files.
        """
        files = cmd[len(PREFIX) :]
        calls.append(files)
        report = "".join(_finding(path) for path in files)
        if len(files) > 1 or files == [crasher]:
            report += traceback
        return SubprocessResult(1, report, "", report)

    with (
        patch(
            "lintro.tools.core.argv_batching.argv_byte_budget",
            return_value=GENEROUS_BUDGET,
        ),
        patch.object(plugin, "_run_subprocess_result", side_effect=run),
    ):
        result = plugin.check([str(path) for path in modules], {})

    assert_that(calls.count([crasher])).is_equal_to(1)
    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.output).is_not_none().contains(crasher)
    assert_that(sorted(issue.file for issue in result.issues)).is_equal_to(
        sorted(str(path) for path in modules),
    )
