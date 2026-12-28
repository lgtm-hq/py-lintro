"""The values ``lintro config explain`` reports are the ones the tool gets (#3677).

Each case is one where the applied option and the command line could
disagree, or where a value could be credited to the wrong place.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from tests.unit.cli_utils.config_explain._helpers import explain, sources

PY_FILE = {"src/app.py": "VALUE = 1\n"}


def _option(document: dict[str, Any], name: str) -> dict[str, Any]:
    """Return one option entry.

    Args:
        document: Explain JSON.
        name: Option name.

    Returns:
        The entry.
    """
    options: list[dict[str, Any]] = document["options"]
    return next(item for item in options if item["name"] == name)


def _flag_value(argv: list[str], flag: str) -> str:
    """Return the value that follows a flag.

    Args:
        argv: Command line.
        flag: The flag.

    Returns:
        The argument after it.
    """
    return argv[argv.index(flag) + 1]


@pytest.mark.usefixtures("no_version_gate")
def test_enforce_wins_over_cli_and_the_request_is_shown_apart(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
) -> None:
    """``enforce`` values are the effective ones, as on Ruff's command lines.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
    """
    root = project(
        {
            **PY_FILE,
            ".lintro-config.yaml": (
                "enforce:\n  line_length: 80\n  target_python: py311\n"
            ),
        },
    )

    document = explain(
        cli_runner,
        "ruff",
        "--tool-options",
        "ruff:line_length=99,ruff:target_version=py312",
    )

    config = str(root / ".lintro-config.yaml")
    for command in document["command"]["commands"]:
        assert_that(_flag_value(command["argv"], "--line-length")).is_equal_to("80")
        assert_that(_flag_value(command["argv"], "--target-version")).is_equal_to(
            "py311",
        )
    assert_that(_option(document, "line_length")["value"]).is_equal_to(80)
    assert_that(_option(document, "target_version")["value"]).is_equal_to("py311")
    assert_that(_option(document, "target_version")["source"]).contains_entry(
        {"file": config},
        {"key": "enforce.target_python"},
    )
    lost = {
        item["name"]: (
            item["value"],
            item["source"]["key"],
            item["overridden_by"]["key"],
        )
        for item in document["overridden"]
    }
    assert_that(lost).is_equal_to(
        {
            "line_length": (
                99,
                "--tool-options ruff:line_length",
                "enforce.line_length",
            ),
            "target_version": (
                "py312",
                "--tool-options ruff:target_version",
                "enforce.target_python",
            ),
        },
    )


@pytest.mark.usefixtures("no_version_gate")
def test_user_level_keys_are_not_credited_to_the_project(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keys only the user-level file sets name that file, key by key.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        tmp_path: Holds the user-level file.
        monkeypatch: Points lintro at the user-level file.
    """
    user = tmp_path / "user-config.yaml"
    user.write_text(
        "tools:\n  semgrep:\n    rule_packs: [python/none-coercion]\n"
        "    auto_install: true\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("LINTRO_GLOBAL_CONFIG", str(user))
    root = project(
        {**PY_FILE, ".lintro-config.yaml": "tools:\n  semgrep:\n    jobs: 2\n"},
    )

    document = explain(cli_runner, "semgrep")

    by_name = {item["name"]: item["source"] for item in document["options"]}
    assert_that(by_name["rule_packs"]).contains_entry(
        {"file": str(user)},
        {"key": "tools.semgrep.rule_packs"},
    )
    assert_that(by_name["auto_install"]).contains_entry(
        {"file": str(user)},
        {"key": "tools.semgrep.auto_install"},
    )
    assert_that(by_name["jobs"]).contains_entry(
        {"file": str(root / ".lintro-config.yaml")},
    )


@pytest.mark.parametrize(
    ("files", "args", "option", "expected"),
    [
        pytest.param(
            {},
            ("--tool-options", "ruff:exclude_patterns=app.py|other.py"),
            "exclude_patterns",
            ("cli", "--tool-options ruff:exclude_patterns"),
            id="cli-exclude-patterns-is-not---exclude",
        ),
        pytest.param(
            {"pyproject.toml": "[tool.lintro.ruff]\nline-length = 70\n"},
            (),
            "line_length",
            ("pyproject", "[tool.lintro.ruff] line-length"),
            id="toml-spelling-kept",
        ),
    ],
)
@pytest.mark.usefixtures("no_version_gate")
def test_source_names_the_key_as_given(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    files: dict[str, str],
    args: tuple[str, ...],
    option: str,
    expected: tuple[str, str],
) -> None:
    """A value is credited to the key that set it, spelled as written.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        files: Project files besides the Python source.
        args: Further explain arguments.
        option: Option to look at.
        expected: Source kind and key.
    """
    project({**PY_FILE, **files})

    document = explain(cli_runner, "ruff", *args)

    assert_that(sources(document)[option]).is_equal_to(expected)


@pytest.mark.parametrize("raw", ["nan", "inf", "0", "-1"])
@pytest.mark.usefixtures("no_version_gate")
def test_rejected_timeout_reports_the_fallback(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    raw: str,
) -> None:
    """A timeout the run rejects is diagnosed; the default in force is shown.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        raw: The rejected value.
    """
    project(PY_FILE)

    document = explain(cli_runner, "ruff", "--tool-options", f"ruff:timeout={raw}")

    timeout = _option(document, "timeout")
    rejected = [
        item
        for item in document["ignored"]
        if item["location"] == "--tool-options ruff:timeout"
    ]
    assert_that(timeout["value"]).is_equal_to(30)
    assert_that(timeout["source"]["kind"]).is_equal_to("plugin-default")
    assert_that(rejected).is_length(1)
    assert_that(rejected[0]["code"]).is_equal_to("invalid_type")
    assert_that(rejected[0]["message"]).contains(
        "timeout must be a finite number above 0",
        "plugin default 30s",
    )


@pytest.mark.usefixtures("no_version_gate")
def test_non_finite_values_stay_strict_json(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
) -> None:
    """A non-finite value is printed as text, never as a bare ``NaN``.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
    """
    project(PY_FILE)

    document = explain(
        cli_runner,
        "ruff",
        "--tool-options",
        "ruff:custom_setting=inf",
    )

    value = _option(document, "custom_setting")["value"]
    assert_that(json.dumps(value, allow_nan=False)).is_equal_to('"inf"')


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        pytest.param("jobs: 2", ("plugin-default", None), id="omitted-stays-default"),
        pytest.param(
            "rule_packs: []",
            ("lintro-config", "tools.semgrep.rule_packs"),
            id="explicit-empty-keeps-its-file",
        ),
    ],
)
@pytest.mark.usefixtures("no_version_gate")
def test_rule_packs_source_follows_the_written_key(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
    block: str,
    expected: tuple[str, str | None],
) -> None:
    """``rule_packs`` is credited to the file only when the file writes it.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
        block: The project's ``tools.semgrep`` block.
        expected: Source kind and key of ``rule_packs``.
    """
    project({**PY_FILE, ".lintro-config.yaml": f"tools:\n  semgrep:\n    {block}\n"})

    document = explain(cli_runner, "semgrep")

    assert_that(_option(document, "rule_packs")["value"]).is_equal_to([])
    assert_that(sources(document)["rule_packs"]).is_equal_to(expected)


@pytest.mark.usefixtures("no_version_gate")
def test_null_timeout_reports_the_default_a_run_uses(
    project: Callable[[dict[str, str]], Path],
    cli_runner: CliRunner,
) -> None:
    """``timeout=null`` means the plugin default, as ``lintro check`` uses it.

    Args:
        project: Fixture project writer.
        cli_runner: Click runner.
    """
    project(PY_FILE)

    document = explain(cli_runner, "ruff", "--tool-options", "ruff:timeout=null")

    timeout = _option(document, "timeout")
    assert_that(timeout["value"]).is_equal_to(30)
    assert_that(timeout["source"]["kind"]).is_equal_to("plugin-default")
    assert_that(
        [item for item in document["ignored"] if "timeout" in item["location"]],
    ).is_empty()
