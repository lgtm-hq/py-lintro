"""``lintro config explain`` reports the native config only as far as it knows it.

A file is named only when lintro passes it to the tool on a command line it
built. When the tool finds its own config, possibly per file, or when no
command line was built, the report says so and names no file (#3677).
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
        pytest.param(
            "semgrep",
            {
                ".lintro-config.yaml": (
                    "tools:\n  semgrep:\n    rule_packs: [python/none-coercion]\n"
                ),
            },
            "selected",
            "none-coercion.yaml",
            id="semgrep-packs-only",
        ),
        pytest.param("semgrep", {}, "none", None, id="semgrep-registry-default"),
        pytest.param(
            "ruff",
            {"pyproject.toml": "[tool.ruff]\nline-length = 100\n"},
            "tool-discovery",
            None,
            id="ruff",
        ),
    ],
)
@pytest.mark.usefixtures("no_version_gate")
def test_native_config_follows_the_command_line(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    tool: str,
    files: dict[str, str],
    status: str,
    path: str | None,
) -> None:
    """The status and file come from the ``--config`` the plan passes.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        tool: Tool to explain.
        files: Project files besides the Python source.
        status: Expected native config status.
        path: Expected end of the file entry, or None.
    """
    project({**PY_FILE, **files})

    document = explain(cli_runner, tool, "--path", "src")

    native = document["native_config"]
    assert_that(document["command"]["status"]).is_equal_to("resolved")
    assert_that(native["status"]).is_equal_to(status)
    if path is None:
        assert_that(native["path"]).is_none()
    else:
        argv = document["command"]["commands"][0]["argv"]
        assert_that(native["path"]).ends_with(path)
        assert_that(argv[argv.index("--config") + 1]).ends_with(path)


@pytest.mark.parametrize(
    ("tool", "files", "args", "requested"),
    [
        pytest.param(
            "yamllint",
            {".lintro-config.yaml": "tools:\n  yamllint:\n    config_file: lint.yml\n"},
            (),
            ("config_file", "lint.yml", "tools.yamllint.config_file"),
            id="not-exposed-with-selector",
        ),
        pytest.param("yamllint", {}, (), None, id="not-exposed"),
        pytest.param(
            "trufflehog",
            {},
            ("--tool-options", "trufflehog:config=missing.yaml"),
            ("config", "missing.yaml", "--tool-options trufflehog:config"),
            id="missing-requested-file",
        ),
    ],
)
@pytest.mark.usefixtures("no_version_gate")
def test_no_command_line_confirms_no_config(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    tool: str,
    files: dict[str, str],
    args: tuple[str, ...],
    requested: tuple[str, str, str] | None,
) -> None:
    """Without a built command line, a selector is a request, not a file.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        tool: Tool to explain.
        files: Project files besides the Python source.
        args: Further explain arguments.
        requested: Expected selector option, value and source key, or None.
    """
    project({**PY_FILE, "src/conf.yaml": "a: 1\n", **files})

    native = explain(cli_runner, tool, "--path", "src", *args)["native_config"]

    assert_that(native["status"]).is_equal_to("unresolved")
    assert_that(native["path"]).is_none()
    if requested is None:
        assert_that(native["requested"]).is_none()
    else:
        option, value, key = requested
        assert_that(native["requested"]).contains_entry(
            {"option": option},
            {"value": value},
        )
        assert_that(native["requested"]["source"]["key"]).is_equal_to(key)


@pytest.mark.usefixtures("no_version_gate")
def test_skipped_check_keeps_its_reason_and_claims_no_config(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
) -> None:
    """A Semgrep scan of a symlink alone says why it is skipped.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
    """
    root = project(
        {
            "src/real.py": "VALUE = 1\n",
            ".lintro-config.yaml": "tools:\n  semgrep:\n    config: rules.yml\n",
        },
    )
    (root / "src" / "link.py").symlink_to("real.py")

    document = explain(cli_runner, "semgrep", "--path", "src/link.py")

    command = document["command"]
    assert_that(command["status"]).is_equal_to("not-run")
    assert_that(command["detail"]).contains(
        "semgrep refuses a symbolic link",
        "link.py",
    )
    assert_that(document["native_config"]["status"]).is_equal_to("unresolved")
    assert_that(document["native_config"]["requested"]["value"]).is_equal_to(
        "rules.yml",
    )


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
def test_prettier_generated_config_is_shown_not_written(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
) -> None:
    """The generated config is reported as content and an argv placeholder.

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
    generated = native["generated"]
    argv = document["command"]["commands"][0]["argv"]
    assert_that(native["status"]).is_equal_to("generated")
    assert_that(native["path"]).is_none()
    assert_that(argv[argv.index("--config") + 1]).is_equal_to(generated["placeholder"])
    assert_that(generated["suffix"]).is_equal_to(".json")
    assert_that(json.loads(generated["content"])).contains_entry({"printWidth": 70})
    assert_that(Path(generated["placeholder"]).exists()).is_false()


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


@pytest.mark.parametrize(
    ("files", "status", "isolated"),
    [
        pytest.param(
            # Ruff alone, so no Black decision turns its format check off.
            {".lintro-config.yaml": "execution:\n  enabled_tools: [ruff]\n"},
            "tool-discovery",
            [True, False],
            id="format-check-not-isolated",
        ),
        pytest.param(
            {
                ".lintro-config.yaml": (
                    "execution:\n  enabled_tools: [ruff]\n"
                    "tools:\n  ruff:\n    format_check: false\n"
                ),
            },
            "none",
            [True],
            id="lint-only-isolated",
        ),
    ],
)
@pytest.mark.usefixtures("no_version_gate")
def test_ruff_isolation_counts_every_command(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    files: dict[str, str],
    status: str,
    isolated: list[bool],
) -> None:
    """Ruff reads no config only when every command it runs is isolated.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        monkeypatch: Sets lintro's test mode, which isolates the lint command.
        files: Project files besides the Python source.
        status: Expected native config status.
        isolated: Whether each planned command passes ``--isolated``.
    """
    monkeypatch.setenv("LINTRO_TEST_MODE", "1")
    project({**PY_FILE, **files})

    document = explain(cli_runner, "ruff", "--path", "src")

    commands = document["command"]["commands"]
    assert_that(["--isolated" in c["argv"] for c in commands]).is_equal_to(isolated)
    assert_that(document["native_config"]["status"]).is_equal_to(status)


@pytest.mark.parametrize(
    ("rules", "status"),
    [
        pytest.param("auto", "none", id="registry-auto"),
        pytest.param("p/python", "none", id="registry-ruleset"),
        pytest.param("rules.yml", "selected", id="rule-file"),
    ],
)
@pytest.mark.usefixtures("no_version_gate")
def test_semgrep_rules_variable_is_classified_like_the_option(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    rules: str,
    status: str,
) -> None:
    """``SEMGREP_RULES`` registry selectors are not config files.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        monkeypatch: Sets ``SEMGREP_RULES``.
        rules: The variable's value.
        status: Expected native config status.
    """
    project(PY_FILE)
    monkeypatch.setenv("SEMGREP_RULES", rules)

    native = explain(cli_runner, "semgrep", "--path", "src")["native_config"]

    assert_that(native["status"]).is_equal_to(status)
    assert_that(native["detail"]).contains("SEMGREP_RULES")
    if status == "none":
        assert_that(native["path"]).is_none()
    else:
        assert_that(native["path"]).is_equal_to(rules)
