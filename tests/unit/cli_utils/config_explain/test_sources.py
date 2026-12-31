"""``lintro config explain`` names where each effective value came from (#3677)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from tests.unit.cli_utils.config_explain._helpers import (
    Spawned,
    explain,
    run_check,
    sources,
)

PY_FILE = {"src/app.py": "VALUE = 1\n"}


@pytest.mark.parametrize(
    ("files", "args", "option", "expected"),
    [
        pytest.param(
            {".lintro-config.yaml": "tools:\n  semgrep:\n    jobs: 2\n"},
            ("semgrep",),
            "jobs",
            (2, "lintro-config", "tools.semgrep.jobs"),
            id="yaml-key",
        ),
        pytest.param(
            {".lintro-config.yaml": "tools:\n  semgrep:\n    jobs: 2\n"},
            ("semgrep", "--tool-options", "semgrep:jobs=4"),
            "jobs",
            (4, "cli", "--tool-options semgrep:jobs"),
            id="cli-beats-yaml",
        ),
        pytest.param(
            {"pyproject.toml": "[tool.lintro.semgrep]\ntimeout = 99\n"},
            ("semgrep",),
            "timeout",
            (99, "pyproject", "[tool.lintro.semgrep] timeout"),
            id="tool-lintro-table",
        ),
        pytest.param(
            {
                "pyproject.toml": "[tool.lintro.semgrep]\ntimeout = 99\n",
                ".lintro-config.yaml": "tools:\n  semgrep:\n    timeout: 120\n",
            },
            ("semgrep",),
            "timeout",
            (120, "lintro-config", "tools.semgrep.timeout"),
            id="yaml-beats-tool-lintro-table",
        ),
        pytest.param(
            {"pyproject.toml": "[tool.lintro]\nline_length = 77\n"},
            ("ruff",),
            "line_length",
            (77, "pyproject", "[tool.lintro] line_length"),
            id="shared-line-length",
        ),
        pytest.param(
            {"pyproject.toml": "[tool.ruff]\nline-length = 100\n"},
            ("ruff",),
            "line_length",
            (100, "native-config", "[tool.ruff] line-length"),
            id="ruff-native-line-length",
        ),
        pytest.param(
            {
                ".lintro-config.yaml": (
                    "tools:\n  semgrep:\n    rule_packs: [python/none-coercion]\n"
                ),
            },
            ("semgrep",),
            "rule_packs",
            (["python/none-coercion"], "lintro-config", "tools.semgrep.rule_packs"),
            id="semgrep-rule-packs",
        ),
        pytest.param(
            {},
            ("semgrep",),
            "jobs",
            (None, "plugin-default", None),
            id="plugin-default",
        ),
    ],
)
@pytest.mark.usefixtures("no_version_gate")
def test_each_option_names_its_source(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    files: dict[str, str],
    args: tuple[str, ...],
    option: str,
    expected: tuple[object, str, str | None],
) -> None:
    """The value in force is shown with the place that set it.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        files: Project files besides the Python source.
        args: Tool and extra explain arguments.
        option: Option to look at.
        expected: Value, source kind and source key.
    """
    project({**PY_FILE, **files})

    document = explain(cli_runner, *args)

    values = {item["name"]: item["value"] for item in document["options"]}
    value, kind, key = expected
    assert_that(values[option]).is_equal_to(value)
    assert_that(sources(document)[option]).is_equal_to((kind, key))


@pytest.mark.usefixtures("no_version_gate")
def test_yaml_source_names_the_selected_file(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
) -> None:
    """A ``tools.<name>`` source names the config file the run selected.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
    """
    root = project(
        {**PY_FILE, ".lintro-config.yaml": "tools:\n  ruff:\n    timeout: 45\n"},
    )

    document = explain(cli_runner, "ruff")

    timeout = next(o for o in document["options"] if o["name"] == "timeout")
    selected = str(root / ".lintro-config.yaml")
    assert_that(document["config"]["file"]).is_equal_to(selected)
    assert_that(timeout["source"]["file"]).is_equal_to(selected)
    assert_that(timeout["source"]["text"]).is_equal_to(
        f"{selected}: tools.ruff.timeout",
    )
    assert_that(timeout["kind"]).is_equal_to("run")


@pytest.mark.usefixtures("no_version_gate")
def test_cli_override_reaches_the_command_line(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
) -> None:
    """The command line carries the value the source list says is in force.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
    """
    project({**PY_FILE, ".lintro-config.yaml": "tools:\n  semgrep:\n    jobs: 2\n"})

    document = explain(cli_runner, "semgrep", "--tool-options", "semgrep:jobs=4")

    argv = document["command"]["commands"][0]["argv"]
    jobs = argv.index("--jobs")
    assert_that(argv[jobs + 1]).is_equal_to("4")
    assert_that(argv).does_not_contain("2")


@pytest.mark.usefixtures("no_version_gate")
def test_tool_a_default_run_leaves_out_says_so(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
) -> None:
    """A disabled tool is explained as ``--tools`` would run it, and says so.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
    """
    project(
        {**PY_FILE, ".lintro-config.yaml": "tools:\n  ruff:\n    enabled: false\n"},
    )

    document = explain(cli_runner, "ruff")

    assert_that(document["selection"]["selected"]).is_false()
    assert_that(document["selection"]["detail"]).contains(
        "`lintro check --tools ruff`",
    )


# What this repository sets for each tool: .lintro-config.yaml enables ruff
# and prettier with no options, gives semgrep two jobs and a
# time limit, sets
# enforce.line_length = 88 (passed to Ruff as --line-length, so it wins over
# [tool.lintro] line_length in pyproject.toml) and
# execution.auto_install_deps. Every option not listed must come from the
# plugin default.
_RUN_FLAGS: dict[str, tuple[str, str | None]] = {
    "auto_install": ("run", "execution.auto_install_deps"),
    "include_venv": ("run", "--include-venv not given"),
}
_REPOSITORY_SOURCES: dict[str, dict[str, tuple[str, str | None]]] = {
    "ruff": {
        **_RUN_FLAGS,
        "line_length": ("lintro-config", "enforce.line_length"),
        # Black is selected too, so the formatting decision sets these.
        "format": ("run", None),
        "format_check": ("run", None),
    },
    "semgrep": {
        **_RUN_FLAGS,
        "jobs": ("lintro-config", "tools.semgrep.jobs"),
        "timeout": ("lintro-config", "tools.semgrep.timeout"),
    },
    "prettier": _RUN_FLAGS,
}


@pytest.mark.parametrize("tool", sorted(_REPOSITORY_SOURCES))
@pytest.mark.usefixtures("no_version_gate")
def test_repository_names_the_right_source_for_each_option(
    in_repo: Path,
    cli_runner: CliRunner,
    spawned: Spawned,
    tool: str,
) -> None:
    """In this repository every option of the tool names where it was set.

    For Ruff a run goes first, as a user's would: it caches Black's probe,
    so the Ruff/Black decision explain reads is confirmed.

    Args:
        in_repo: Repository root, the working directory.
        cli_runner: Click runner.
        spawned: Keeps the run from executing the tools.
        tool: Tool to explain.
    """
    if tool == "ruff":
        run_check(cli_runner, "lintro/enums", "ruff,black")
        assert_that(spawned.of("ruff")).is_not_empty()

    document = explain(cli_runner, tool, "--path", "lintro/enums")

    actual = sources(document)
    expected = {
        name: _REPOSITORY_SOURCES[tool].get(name, ("plugin-default", None))
        for name in actual
    }
    # The decision's wording depends on Black's install; its kind does not.
    for name, (kind, key) in expected.items():
        if key is None and kind == "run":
            actual[name] = (actual[name][0], None)
    assert_that(document["config"]["pyproject"]).is_equal_to(
        str(in_repo / "pyproject.toml"),
    )
    assert_that(actual).is_equal_to(expected)
    assert_that(set(actual)).contains(*_REPOSITORY_SOURCES[tool])
