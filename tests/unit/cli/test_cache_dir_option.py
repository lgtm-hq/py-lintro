"""``--cache-dir`` / ``LINTRO_CACHE_DIR`` through the ``chk`` and ``fmt`` CLI (#3830).

Only the run itself is replaced, so option parsing, validation and the
per-run override all run as shipped.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli import cli
from lintro.utils.native_cache import CACHE_DIR_ENV

_COMMANDS = pytest.mark.parametrize("command", ["chk", "fmt"])


@pytest.fixture
def root_during_run(
    mock_run_lint_with_ai: tuple[MagicMock, MagicMock],
) -> list[str | None]:
    """Record ``LINTRO_CACHE_DIR`` as each replaced run sees it.

    Args:
        mock_run_lint_with_ai: The check and format run mocks.

    Returns:
        One entry per run: the variable's value while the run executed.
    """
    seen: list[str | None] = []

    def record(**kwargs: object) -> int:
        seen.append(os.environ.get(CACHE_DIR_ENV))
        return 0

    for mock in mock_run_lint_with_ai:
        mock.side_effect = record
    return seen


@_COMMANDS
def test_flag_sets_the_root_for_the_run_only(
    cli_runner: CliRunner,
    root_during_run: list[str | None],
    tmp_path: Path,
    command: str,
) -> None:
    """``--cache-dir`` reaches the run and is gone afterwards.

    Args:
        cli_runner: Click test runner.
        root_during_run: Values the runs saw.
        tmp_path: Temporary directory.
        command: Command under test.
    """
    result = cli_runner.invoke(cli, [command, "--cache-dir", str(tmp_path / "c"), "."])

    assert_that(result.exit_code).is_equal_to(0)
    assert_that(root_during_run).is_equal_to([str(tmp_path.resolve() / "c")])
    assert_that(os.environ.get(CACHE_DIR_ENV)).is_none()


@_COMMANDS
def test_flag_wins_over_the_environment_variable(
    cli_runner: CliRunner,
    root_during_run: list[str | None],
    tmp_path: Path,
    command: str,
) -> None:
    """With both set, the run uses ``--cache-dir``.

    Args:
        cli_runner: Click test runner.
        root_during_run: Values the runs saw.
        tmp_path: Temporary directory.
        command: Command under test.
    """
    result = cli_runner.invoke(
        cli,
        [command, "--cache-dir", str(tmp_path / "flag"), "."],
        env={CACHE_DIR_ENV: str(tmp_path / "env")},
    )

    assert_that(result.exit_code).is_equal_to(0)
    assert_that(root_during_run).is_equal_to([str(tmp_path.resolve() / "flag")])


@_COMMANDS
def test_environment_variable_alone_is_validated_and_made_absolute(
    cli_runner: CliRunner,
    root_during_run: list[str | None],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    """``LINTRO_CACHE_DIR`` is expanded once, where lintro was started.

    Args:
        cli_runner: Click test runner.
        root_during_run: Values the runs saw.
        tmp_path: Temporary home directory.
        monkeypatch: Pytest monkeypatch fixture.
        command: Command under test.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    result = cli_runner.invoke(cli, [command, "."], env={CACHE_DIR_ENV: "~/c"})

    assert_that(result.exit_code).is_equal_to(0)
    assert_that(root_during_run).is_equal_to([str(tmp_path.resolve() / "c")])


@_COMMANDS
def test_no_flag_and_no_variable_routes_nothing(
    cli_runner: CliRunner,
    root_during_run: list[str | None],
    command: str,
) -> None:
    """Without either source the run sees no cache root.

    Args:
        cli_runner: Click test runner.
        root_during_run: Values the runs saw.
        command: Command under test.
    """
    result = cli_runner.invoke(cli, [command, "."])

    assert_that(result.exit_code).is_equal_to(0)
    assert_that(root_during_run).is_equal_to([None])


@_COMMANDS
@pytest.mark.parametrize(
    ("args", "env", "message"),
    [
        (["--cache-dir", ""], {}, "Invalid value for --cache-dir: it is empty"),
        (["--cache-dir", "  "], {}, "Invalid value for --cache-dir: it is empty"),
        (
            ["--cache-dir", os.path.abspath(os.sep)],
            {},
            "is the filesystem root",
        ),
        ([], {CACHE_DIR_ENV: ""}, f"Invalid value for {CACHE_DIR_ENV}: it is empty"),
        (
            [],
            {CACHE_DIR_ENV: "~lintro-no-such-user-3830/c"},
            f"Invalid value for {CACHE_DIR_ENV}: cannot expand the home directory",
        ),
    ],
    ids=["empty-flag", "blank-flag", "root-flag", "empty-env", "unknown-user-env"],
)
def test_unusable_root_is_a_usage_error_naming_its_source(
    cli_runner: CliRunner,
    root_during_run: list[str | None],
    command: str,
    args: list[str],
    env: dict[str, str],
    message: str,
) -> None:
    """An empty or unsafe root stops the command before any tool runs.

    Args:
        cli_runner: Click test runner.
        root_during_run: Values the runs saw.
        command: Command under test.
        args: Extra command-line arguments.
        env: Environment of the invocation.
        message: Text the error must carry.
    """
    result = cli_runner.invoke(cli, [command, *args, "."], env=env)

    assert_that(result.exit_code).is_equal_to(2)
    assert_that(result.output).contains(message)
    assert_that(root_during_run).is_empty()


def test_root_that_is_a_file_is_a_usage_error(
    cli_runner: CliRunner,
    root_during_run: list[str | None],
    tmp_path: Path,
) -> None:
    """A root naming an existing file is refused.

    Args:
        cli_runner: Click test runner.
        root_during_run: Values the runs saw.
        tmp_path: Temporary directory.
    """
    target = tmp_path / "cache"
    target.write_text("not a directory", encoding="utf-8")

    result = cli_runner.invoke(cli, ["chk", "--cache-dir", str(target), "."])

    assert_that(result.exit_code).is_equal_to(2)
    assert_that(result.output).contains("exists and is not a directory")
    assert_that(root_during_run).is_empty()


@_COMMANDS
@pytest.mark.parametrize("source", ["flag", "environment"])
@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs a directory the current user may not search",
)
def test_root_that_cannot_be_looked_up_is_a_usage_error(
    cli_runner: CliRunner,
    root_during_run: list[str | None],
    tmp_path: Path,
    command: str,
    source: str,
) -> None:
    """A root below a directory the user may not search exits 2, no traceback.

    Args:
        cli_runner: Click test runner.
        root_during_run: Values the runs saw.
        tmp_path: Temporary directory.
        command: Command under test.
        source: Whether the flag or the variable names the root.
    """
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0)
    root = str(locked / "cache")
    try:
        if source == "flag":
            result = cli_runner.invoke(cli, [command, "--cache-dir", root, "."])
        else:
            result = cli_runner.invoke(cli, [command, "."], env={CACHE_DIR_ENV: root})
    finally:
        locked.chmod(0o700)

    hint = "--cache-dir" if source == "flag" else CACHE_DIR_ENV
    assert_that(result.exit_code).is_equal_to(2)
    assert_that(result.exception).is_instance_of(SystemExit)
    assert_that(result.output).contains(f"Invalid value for {hint}: cannot look up")
    assert_that(root_during_run).is_empty()


def test_dry_run_help_says_the_tools_may_write_their_caches(
    cli_runner: CliRunner,
) -> None:
    """``fmt --dry-run`` promises untouched sources, not an untouched cache root.

    Args:
        cli_runner: Click test runner.
    """
    result = cli_runner.invoke(cli, ["fmt", "--help"], terminal_width=200)

    text = " ".join(result.output.split())
    assert_that(result.exit_code).is_equal_to(0)
    assert_that(text).contains(
        "without modifying any of the files being formatted",
        "with --cache-dir or LINTRO_CACHE_DIR, Ruff can fill its directory under "
        "that root",
    )
