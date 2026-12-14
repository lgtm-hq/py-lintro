"""Tests for the batched check runner (issue #3689).

The runner hands many files to one invocation. These tests pin the two
guarantees that make that safe: every batch fits the argv limit, and a batch
that crashes or times out is re-run one file at a time, so a batch failure
never hides another file's findings or reads as clean.
"""

from __future__ import annotations

import subprocess  # nosec B404 - only TimeoutExpired is constructed here
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.models.core.subprocess_result import SubprocessResult
from lintro.tools.core.argv_batching import argv_cost
from lintro.tools.core.check_runner import plan_batches
from lintro.tools.pydoclint.definition import PydoclintPlugin, pydoclint_crashed

#: Command prefix the pydoclint plugin builds with its default options.
PREFIX: list[str] = ["pydoclint", "--quiet"]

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

    def run(*, cmd: list[str], **_: object) -> SubprocessResult:
        """Answer one invocation.

        Args:
            cmd: Command line the runner built.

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

    def run(*, cmd: list[str], **_: object) -> SubprocessResult:
        """Record the command and answer clean.

        Args:
            cmd: Command line the runner built.

        Returns:
            A clean result.
        """
        commands.append(cmd)
        return SubprocessResult(0, "", "", "")

    with patch.object(plugin, "_run_subprocess_result", side_effect=run):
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

    def run(*, cmd: list[str], **_: object) -> SubprocessResult:
        """Refuse batches, answer single files.

        Args:
            cmd: Command line the runner built.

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
