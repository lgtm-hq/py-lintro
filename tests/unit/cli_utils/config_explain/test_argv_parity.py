"""``lintro config explain`` shows the argv a real run executes (#3677).

Each test explains a tool, then runs ``lintro check`` for real with only the
tool's subprocess replaced, and compares the two. The run's argv is recorded
where the plugin spawns it, so it comes from the same builder the run uses.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from tests.unit.cli_utils.config_explain._helpers import (
    Spawned,
    explain,
    explained_argv,
    run_check,
)

FIXTURE_FILES = {
    ".lintro-config.yaml": (
        "execution:\n"
        "  enabled_tools: [ruff, semgrep, prettier]\n"
        "tools:\n"
        "  ruff:\n"
        "    timeout: 45\n"
        "  semgrep:\n"
        "    jobs: 2\n"
        "    rule_timeout: 7\n"
    ),
    "pyproject.toml": "[tool.ruff]\nline-length = 100\n",
    ".prettierrc": "{}\n",
    ".semgrep.yml": "rules: []\n",
    "src/app.py": "VALUE = 1\n",
    "src/util.py": "OTHER = 2\n",
    "docs/guide.md": "# Guide\n",
}


@pytest.mark.parametrize(
    ("tool", "target", "tool_options"),
    [
        pytest.param("ruff", "src", (), id="ruff"),
        pytest.param("semgrep", "src", (), id="semgrep"),
        pytest.param("prettier", "docs", (), id="prettier"),
        pytest.param(
            "semgrep",
            "src",
            ("--tool-options", "semgrep:jobs=4"),
            id="semgrep-cli-override",
        ),
    ],
)
@pytest.mark.usefixtures("no_version_gate")
def test_fixture_project_explained_argv_is_the_run_argv(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    spawned: Spawned,
    tool: str,
    target: str,
    tool_options: tuple[str, ...],
) -> None:
    """The commands explain shows are the commands the run spawns.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        spawned: Records spawned commands.
        tool: Tool to explain and run.
        target: Scan target inside the project.
        tool_options: ``--tool-options`` given to both commands.
    """
    project(FIXTURE_FILES)
    document = explain(cli_runner, tool, "--path", target, *tool_options)
    spawned.calls.clear()

    run_check(cli_runner, target, tool, *tool_options)

    assert_that(document["command"]["status"]).is_equal_to("resolved")
    assert_that(spawned.of(tool)).is_not_empty()
    assert_that(explained_argv(document)).is_equal_to(spawned.of(tool))


@pytest.mark.parametrize(
    ("tool", "target", "tools"),
    [
        # A default run here selects Black too, which decides Ruff's
        # formatting; the run names both so it applies the same decision.
        pytest.param("ruff", "lintro/enums", "ruff,black", id="ruff"),
        pytest.param("semgrep", "lintro/enums", "semgrep", id="semgrep"),
        pytest.param("prettier", "docs/adr", "prettier", id="prettier"),
    ],
)
@pytest.mark.usefixtures("no_version_gate")
def test_repository_explained_argv_is_the_run_argv(
    in_repo: Path,
    cli_runner: CliRunner,
    spawned: Spawned,
    tool: str,
    target: str,
    tools: str,
) -> None:
    """In this repository, explain shows the argv ``lintro check`` runs.

    The run goes first: it caches Black's probe, which explain reads but
    never runs, so the Ruff/Black decision is confirmed for both.

    Args:
        in_repo: Repository root, the working directory.
        cli_runner: Click runner.
        spawned: Records spawned commands.
        tool: Tool to explain.
        target: Scan target inside the repository.
        tools: ``--tools`` for the real run.
    """
    run_check(cli_runner, target, tools)
    ran = spawned.of(tool)

    document = explain(cli_runner, tool, "--path", target)

    assert_that(document["config"]["file"]).is_equal_to(
        str(in_repo / ".lintro-config.yaml"),
    )
    assert_that(ran).is_not_empty()
    assert_that(explained_argv(document)).is_equal_to(ran)
    for note in document["command"]["notes"]:
        assert_that(note).does_not_contain("unconfirmed")


@pytest.mark.parametrize(
    ("files", "tool", "target", "tool_options", "commands"),
    [
        pytest.param(
            # A default run selects only Black, so explain follows
            # `check --tools ruff`, which runs Ruff's format check too.
            {".lintro-config.yaml": "execution:\n  enabled_tools: [black]\n"},
            "ruff",
            "src",
            (),
            2,
            id="explicit-selection",
        ),
        pytest.param(
            {".lintro-config.yaml": "execution:\n  enabled_tools: [ruff]\n"},
            "ruff",
            "src",
            ("--tool-options", "ruff:_baseline_coverage=true"),
            2,
            id="reserved-option-dropped",
        ),
    ],
)
@pytest.mark.usefixtures("no_version_gate")
def test_selection_and_option_filtering_match_check(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    spawned: Spawned,
    files: dict[str, str],
    tool: str,
    target: str,
    tool_options: tuple[str, ...],
    commands: int,
) -> None:
    """Explain selects tools and filters options as ``check --tools`` does.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        spawned: Records spawned commands.
        files: Project files besides the Python sources.
        tool: Tool to explain and run.
        target: Scan target.
        tool_options: ``--tool-options`` given to both commands.
        commands: Number of commands the run spawns.
    """
    project({"src/app.py": "VALUE = 1\n", **files})
    document = explain(cli_runner, tool, "--path", target, *tool_options)
    spawned.calls.clear()

    run_check(cli_runner, target, tool, *tool_options)

    assert_that(spawned.of(tool)).is_length(commands)
    assert_that(explained_argv(document)).is_equal_to(spawned.of(tool))
    assert_that(
        [argv for argv, _cwd in explained_argv(document) if "--verbose" in argv],
    ).is_empty()


@pytest.mark.usefixtures("no_version_gate")
def test_reserved_option_is_reported_with_its_reason(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
) -> None:
    """A reserved ``--tool-options`` key is listed as ignored, as check warns.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
    """
    project({"src/app.py": "VALUE = 1\n"})

    document = explain(
        cli_runner,
        "ruff",
        "--tool-options",
        "ruff:_baseline_coverage=true",
    )

    assert_that(document["ignored"]).contains(
        {
            "code": "reserved_option",
            "location": "--tool-options ruff:_baseline_coverage",
            "message": (
                "reserved for lintro's internal use; lintro check drops it and "
                "warns 'Ignoring reserved internal tool option'"
            ),
        },
    )


@pytest.mark.usefixtures("no_version_gate")
def test_semgrep_batches_are_listed_one_command_each(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    spawned: Spawned,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the files do not fit one command line, each batch is its own command.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        spawned: Records spawned commands.
        monkeypatch: Shrinks the argv budget to one byte.
    """
    project({"src/app.py": "VALUE = 1\n", "src/util.py": "OTHER = 2\n"})
    monkeypatch.setattr(
        "lintro.tools.core.argv_batching.argv_byte_budget",
        lambda: 1,
    )
    document = explain(cli_runner, "semgrep", "--path", "src")
    spawned.calls.clear()

    run_check(cli_runner, "src", "semgrep")

    assert_that(spawned.of("semgrep")).is_length(2)
    assert_that(explained_argv(document)).is_equal_to(spawned.of("semgrep"))
    assert_that([c["files"] for c in document["command"]["commands"]]).is_equal_to(
        [["app.py"], ["util.py"]],
    )


@pytest.mark.usefixtures("no_version_gate")
def test_generated_prettier_config_replays_the_run(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    spawned: Spawned,
) -> None:
    """The run's argv is explain's with the placeholder replaced by its file.

    The file the run writes holds exactly the content explain reports.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        spawned: Records spawned commands.
    """
    project(
        {
            ".lintro-config.yaml": "defaults:\n  prettier:\n    printWidth: 70\n",
            "docs/guide.md": "# Guide\n",
        },
    )
    document = explain(cli_runner, "prettier", "--path", "docs")
    spawned.calls.clear()

    run_check(cli_runner, "docs", "prettier")

    generated = document["native_config"]["generated"]
    ((run_argv, run_cwd),) = spawned.of("prettier")
    written = run_argv[run_argv.index("--config") + 1]
    ((argv, cwd),) = explained_argv(document)
    replayed = [written if arg == generated["placeholder"] else arg for arg in argv]
    assert_that((replayed, cwd)).is_equal_to((run_argv, run_cwd))
    assert_that(Path(written).read_text(encoding="utf-8")).is_equal_to(
        generated["content"],
    )
    assert_that(generated["redacted"]).is_false()


@pytest.mark.usefixtures("no_version_gate")
def test_tool_check_skips_gets_no_command_line(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    spawned: Spawned,
) -> None:
    """A tool ``check --tools`` skips is not planned, as the run does not run it.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        spawned: Records spawned commands.
    """
    project(
        {
            ".lintro-config.yaml": "tools:\n  ruff:\n    enabled: false\n",
            "src/app.py": "VALUE = 1\n",
        },
    )
    document = explain(cli_runner, "ruff", "--path", "src")
    spawned.calls.clear()

    run_check(cli_runner, "src", "ruff")

    command = document["command"]
    assert_that(spawned.of("ruff")).is_empty()
    assert_that(command["status"]).is_equal_to("not-run")
    assert_that(command["commands"]).is_empty()
    assert_that(command["detail"]).starts_with("`lintro check --tools ruff` skips it")
    assert_that(document["native_config"]["status"]).is_equal_to("unresolved")
