"""Output contract of ``lintro config explain`` (#3677).

The JSON keys asserted here are the documented schema, version 1. Removing or
renaming one is a breaking change that needs a schema version bump.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli import cli
from tests.unit.cli_utils.config_explain._helpers import explain

PY_FILE = {"src/app.py": "VALUE = 1\n"}
# Synthetic credentials, assembled at runtime so no literal looks like one.
_USER = "dummy" + "user"
_PASSWORD = "-".join(["not", "a", "real", "pass"])
RULE_URL = f"https://{_USER}:{_PASSWORD}@rules.example.test/hidden-team-path/rules.yml"


@pytest.mark.usefixtures("no_version_gate")
def test_json_schema_is_stable(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
) -> None:
    """Every documented key is present, with the schema version.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
    """
    project({**PY_FILE, ".lintro-config.yaml": "tools:\n  ruff:\n    timeout: 45\n"})

    document = explain(cli_runner, "ruff")

    assert_that(document["schema_version"]).is_equal_to(1)
    assert_that(sorted(document)).is_equal_to(
        sorted(
            [
                "schema_version",
                "tool",
                "path",
                "config",
                "selection",
                "options",
                "overridden",
                "ignored",
                "native_config",
                "command",
            ],
        ),
    )
    assert_that(sorted(document["config"])).is_equal_to(
        ["file", "global_file", "pyproject"],
    )
    assert_that(sorted(document["selection"])).is_equal_to(["detail", "selected"])
    assert_that(sorted(document["options"][0])).is_equal_to(
        ["kind", "name", "source", "value"],
    )
    assert_that(sorted(document["options"][0]["source"])).is_equal_to(
        ["file", "key", "kind", "text"],
    )
    assert_that(sorted(document["native_config"])).is_equal_to(
        ["detail", "generated", "path", "requested", "status"],
    )
    assert_that(document["overridden"]).is_empty()
    assert_that(sorted(document["command"])).is_equal_to(
        ["commands", "detail", "notes", "status"],
    )
    assert_that(sorted(document["command"]["commands"][0])).is_equal_to(
        ["argv", "cwd", "files"],
    )
    # Ruff runs from the targets' root and is handed paths relative to it.
    assert_that(document["command"]["commands"][0]["files"]).is_equal_to(
        ["app.py"],
    )


@pytest.mark.usefixtures("no_version_gate")
def test_text_output_shows_each_section(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
) -> None:
    """The text report has the config file, options, ignored keys and argv.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
    """
    root = project(
        {
            **PY_FILE,
            ".lintro-config.yaml": "tools:\n  ruff:\n    timeout: 45\n    select: [E]\n",
        },
    )

    result = cli_runner.invoke(cli, ["config", "explain", "ruff"])

    lines = result.stdout.splitlines()
    assert_that(result.exit_code).is_equal_to(0)
    assert_that(lines).contains(
        f"Lintro config: {root / '.lintro-config.yaml'}",
        f"  timeout = 45.0 [run]  <- {root / '.lintro-config.yaml'}: "
        "tools.ruff.timeout",
        "Native config: tool-discovery",
        "Command line: resolved",
    )
    assert_that(result.stdout).contains("  tools.ruff.select: a rule, not applied")


@pytest.mark.usefixtures("no_version_gate")
def test_json_flag_matches_output_json(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
) -> None:
    """``--json`` is the same as ``--output json``, as on ``config show``.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
    """
    project(PY_FILE)

    flag = cli_runner.invoke(cli, ["config", "explain", "ruff", "--json"])

    assert_that(json.loads(flag.stdout)).is_equal_to(explain(cli_runner, "ruff"))


@pytest.mark.parametrize(
    ("args", "message"),
    [
        pytest.param(("no-such-tool",), "unknown tool 'no-such-tool'", id="tool"),
        pytest.param(("ruff", "--path", "missing"), "path does not exist", id="path"),
    ],
)
def test_bad_target_fails_with_a_reason(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    args: tuple[str, ...],
    message: str,
) -> None:
    """An unknown tool or a missing path exits 1 and says which.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        args: Explain arguments.
        message: Expected error text.
    """
    project(PY_FILE)

    result = cli_runner.invoke(cli, ["config", "explain", *args])

    assert_that(result.exit_code).is_equal_to(1)
    assert_that(result.output).contains(message)


@pytest.mark.usefixtures("no_version_gate")
def test_hyphen_and_underscore_spellings_explain_one_tool(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
) -> None:
    """``import_linter`` and ``import-linter`` name the same plugin.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
    """
    project(PY_FILE)

    underscored = explain(cli_runner, "import_linter")

    assert_that(underscored["tool"]).is_equal_to("import-linter")
    assert_that(underscored).is_equal_to(explain(cli_runner, "import-linter"))


@pytest.mark.parametrize(
    ("tool", "status", "detail"),
    [
        pytest.param("prettier", "not-run", "files found to check", id="no-files"),
        pytest.param("mypy", "not-exposed", "--debug` logs it", id="no-plan"),
    ],
)
@pytest.mark.usefixtures("no_version_gate")
def test_missing_command_line_says_why(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    tool: str,
    status: str,
    detail: str,
) -> None:
    """With no argv to show, the report gives the reason instead of a guess.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        tool: Tool to explain.
        status: Expected command status.
        detail: Text the reason contains.
    """
    project(PY_FILE)

    command = explain(cli_runner, tool, "--path", "src")["command"]

    assert_that(command["status"]).is_equal_to(status)
    assert_that(command["detail"]).contains(detail)
    assert_that(command["commands"]).is_empty()


@pytest.mark.usefixtures("no_version_gate")
def test_rule_url_credentials_are_not_shown(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
) -> None:
    """A rule URL is shown by scheme and host only, in options and argv.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
    """
    project(
        {
            **PY_FILE,
            ".lintro-config.yaml": f"tools:\n  semgrep:\n    config: {RULE_URL}\n",
        },
    )

    result = cli_runner.invoke(
        cli,
        ["config", "explain", "semgrep", "--output", "json"],
    )

    document = json.loads(result.stdout)
    argv = document["command"]["commands"][0]["argv"]
    # One item per call: assertpy's multi-item does_not_contain does not fail
    # on a long string that contains them.
    for part in (_PASSWORD, _USER, "/hidden-team-path/"):
        assert_that(result.stdout).does_not_contain(part)
    assert_that(argv[argv.index("--config") + 1]).starts_with(
        "https://rules.example.test",
    )
    assert_that(document["native_config"]["path"]).starts_with(
        "https://rules.example.test",
    )
