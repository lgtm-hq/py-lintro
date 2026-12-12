"""Path-taking commands reject ambiguous options before Click consumes them."""

from pathlib import Path

import click
import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli import _guard_path_arguments, cli


@pytest.mark.parametrize(
    ("tokens", "collision"),
    [
        (["--", "-x"], "--"),
        (["--tools", "real.py"], "--tools"),
        (["--tools=hadolint"], "--tools=hadolint"),
        (["-vv"], "-vv"),
        (["-l"], "-l"),
        (["--output", "-out.json"], "-out.json"),
    ],
)
def test_ambiguous_raw_token_is_rejected(
    tokens: list[str],
    collision: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Option names and values collide with any kind of directory entry.

    Args:
        tokens: Arguments supplied after the command.
        collision: Entry that makes the command ambiguous.
        tmp_path: Working directory.
        monkeypatch: Restores the working directory.
    """
    monkeypatch.chdir(tmp_path)
    Path("real.py").touch()
    Path("-x").touch()
    entry = Path(collision)
    if collision == "-vv":
        entry.mkdir()
    elif collision == "-l":
        entry.symlink_to("missing")
    else:
        entry.touch()
    with pytest.raises(click.UsageError) as error:
        _guard_path_arguments(["check", *tokens])
    assert_that(str(error.value)).contains(
        repr(collision),
        "option or a path",
        "Put -- before filenames",
        'args with "--"',
        f"./{collision}",
    )


@pytest.mark.parametrize(
    "tokens",
    [
        ["--", "--", "-x"],
        ["sub/-x.py", "./-x"],
        ["-"],
        ["--tools", "ruff", "-vv", "ok.py"],
        ["--output", "./-x"],
    ],
)
def test_unambiguous_arguments_remain_unchanged(
    tokens: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second separator allows a real file named like the separator.

    Args:
        tokens: Raw options and paths.
        tmp_path: Working directory.
        monkeypatch: Restores the working directory.
    """
    monkeypatch.chdir(tmp_path)
    Path("sub").mkdir()
    for name in ("--", "-x", "-", "sub/-x.py"):
        Path(name).touch()
    args = ["check", *tokens]
    _guard_path_arguments(args)
    assert_that(args).is_equal_to(["check", *tokens])


@pytest.mark.parametrize(
    "command",
    [
        "check",
        "chk",
        "lint",
        "format",
        "fmt",
        "fix",
        "test",
        "tst",
        "watch",
        "w",
        "badge",
        "baseline create",
        "baseline update",
        "baseline prune",
    ],
)
def test_path_commands_refuse_an_option_before_it_swallows_a_file(
    command: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """All path commands and aliases guard raw tokens before parsing.

    Args:
        command: Command or alias, including any baseline mode.
        tmp_path: Working directory.
        monkeypatch: Restores the working directory.
    """
    monkeypatch.chdir(tmp_path)
    Path("--tools").touch()
    Path("real.py").touch()
    result = CliRunner().invoke(cli, [*command.split(), "--tools", "real.py"])
    assert_that(result.exit_code).is_equal_to(2)
    assert_that(result.output).contains("named '--tools' exists", "./--tools")


def test_chain_is_preflighted_before_any_command(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A later collision prevents even the first command from printing help.

    Args:
        tmp_path: Working directory.
        monkeypatch: Restores the working directory.
    """
    monkeypatch.chdir(tmp_path)
    Path("--tools=hadolint").touch()
    result = CliRunner().invoke(
        cli,
        ["fmt", "--help", ",", "chk", "--tools=hadolint"],
    )
    assert_that(result.exit_code).is_equal_to(2)
    assert_that(result.output).contains("./--tools=hadolint").does_not_contain(
        "Usage: lintro fmt",
    )


def test_chain_after_separator_has_actionable_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A command after a path list cannot execute as a second command.

    Args:
        tmp_path: Working directory.
        monkeypatch: Restores the working directory.
    """
    monkeypatch.chdir(tmp_path)
    Path("a.py").touch()
    result = CliRunner().invoke(
        cli,
        ["check", "--tools", "ruff", "--", "a.py", ",", "format", "--", "a.py"],
    )
    assert_that(result.exit_code).is_equal_to(2)
    assert_that(result.output).contains("Cannot chain", "Run them separately")
