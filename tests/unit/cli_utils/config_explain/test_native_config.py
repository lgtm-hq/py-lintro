"""``lintro config explain`` reports the native config only as far as it knows it.

A file is named only when lintro passes it to the tool. When the tool finds
its own config, possibly per file, the report says so and names no file
(#3677).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from tests.unit.cli_utils.config_explain._helpers import explain, sources

PY_FILE = {"src/app.py": "VALUE = 1\n"}


@pytest.mark.parametrize(
    ("tool", "files", "status", "path"),
    [
        pytest.param(
            "semgrep",
            # Lintro looks in the directory Semgrep runs from: the targets' root.
            {"src/.semgrep.yml": "rules: []\n"},
            "selected",
            ".semgrep.yml",
            id="semgrep-local-config",
        ),
        pytest.param(
            "semgrep",
            {".lintro-config.yaml": "tools:\n  semgrep:\n    config: rules/mine.yml\n"},
            "selected",
            "rules/mine.yml",
            id="semgrep-config-option",
        ),
        pytest.param("semgrep", {}, "none", None, id="semgrep-registry-default"),
        pytest.param(
            "ruff",
            {"pyproject.toml": "[tool.ruff]\nline-length = 100\n"},
            "tool-discovery",
            None,
            id="ruff",
        ),
        pytest.param(
            "yamllint",
            {".lintro-config.yaml": "tools:\n  yamllint:\n    config_file: lint.yml\n"},
            "selected",
            "lint.yml",
            id="selector-without-plan",
        ),
        pytest.param("yamllint", {}, "tool-discovery", None, id="no-selector-set"),
    ],
)
@pytest.mark.usefixtures("no_version_gate")
def test_native_config_is_named_only_when_known(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    tool: str,
    files: dict[str, str],
    status: str,
    path: str | None,
) -> None:
    """The report names the file the tool loads, or says lintro does not know.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        tool: Tool to explain.
        files: Project files besides the Python source.
        status: Expected native config status.
        path: Expected file, or None.
    """
    project({**PY_FILE, "src/conf.yaml": "a: 1\n", **files})

    native = explain(cli_runner, tool, "--path", "src")["native_config"]

    assert_that(native["status"]).is_equal_to(status)
    if path is None:
        assert_that(native["path"]).is_none()
    else:
        assert_that(native["path"]).ends_with(path)


@pytest.mark.usefixtures("no_version_gate")
def test_prettier_config_found_by_lintro_is_not_claimed(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
) -> None:
    """Prettier resolves its config per file, so lintro names no file.

    A nested ``.prettierrc`` would win for the files beneath it, so the
    project-level file lintro's own search finds is mentioned, not claimed.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
    """
    root = project(
        {
            ".prettierrc": "{}\n",
            "docs/intro.md": "# Intro\n",
            "docs/nested/.prettierrc": '{"printWidth": 40}\n',
            "docs/nested/guide.md": "# Guide\n",
        },
    )

    native = explain(cli_runner, "prettier", "--path", "docs")["native_config"]

    assert_that(native["status"]).is_equal_to("tool-discovery")
    assert_that(native["path"]).is_none()
    assert_that(native["detail"]).contains(
        "lintro has not resolved which one it loads",
        str(root / ".prettierrc"),
    )


@pytest.mark.usefixtures("no_version_gate")
def test_prettier_generated_defaults_file_is_the_one_on_the_command_line(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
) -> None:
    """With no Prettier config, the file lintro writes and passes is named.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
    """
    project(
        {
            ".lintro-config.yaml": "defaults:\n  prettier:\n    printWidth: 70\n",
            "docs/guide.md": "# Guide\n",
        },
    )

    document = explain(cli_runner, "prettier", "--path", "docs")

    native = document["native_config"]
    argv = document["command"]["commands"][0]["argv"]
    assert_that(native["status"]).is_equal_to("generated")
    assert_that(argv[argv.index("--config") + 1]).is_equal_to(native["path"])
    written = json.loads(Path(native["path"]).read_text(encoding="utf-8"))
    assert_that(written).contains_entry({"printWidth": 70})


@pytest.mark.usefixtures("no_version_gate")
def test_semgrep_config_option_names_its_source(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
) -> None:
    """The selecting option is traced to its key, and passed as ``--config``.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
    """
    project(
        {
            **PY_FILE,
            ".lintro-config.yaml": "tools:\n  semgrep:\n    config: rules/mine.yml\n",
        },
    )

    document = explain(cli_runner, "semgrep")

    argv = document["command"]["commands"][0]["argv"]
    assert_that(sources(document)["config"]).is_equal_to(
        ("lintro-config", "tools.semgrep.config"),
    )
    assert_that(argv[argv.index("--config") + 1]).ends_with("rules/mine.yml")
