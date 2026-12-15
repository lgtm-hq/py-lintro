"""Semgrep loads the rules the precedence in ``rule_source`` picks (#3614)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.plugins.subprocess_executor import SubprocessResult
from lintro.rules import resolve_rule_pack
from lintro.tools.core.argv_batching import argv_cost
from lintro.tools.semgrep.definition import SemgrepPlugin
from lintro.tools.semgrep.rule_source import split_semgrep_rules
from lintro.utils.tool_metadata import tool_notes
from lintro.utils.tool_options import parse_tool_options

PACK = "python/none-coercion"
RULE_YAML = "rules: []\n"
# Every local config location, created together.
ALL_LOCAL = (".semgrep.yml", ".semgrep.yaml", ".semgrep/")


def _configs(cmd: list[str]) -> list[str]:
    """Return the ``--config`` values of a command line, in order.

    Args:
        cmd: Semgrep command line.

    Returns:
        Each value following a ``--config`` flag.
    """
    return [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--config"]


def _write_local(root: Path, names: tuple[str, ...]) -> None:
    """Create repository Semgrep configs that hold a rule file.

    Args:
        root: Directory Semgrep runs from.
        names: Config locations; one ending in ``/`` is a directory.
    """
    for name in names:
        if name.endswith("/"):
            (root / name).mkdir()
            (root / name / "rules.yml").write_text(RULE_YAML, encoding="utf-8")
        else:
            (root / name).write_text(RULE_YAML, encoding="utf-8")


def _pack() -> str:
    """Return the installed rule file of the test pack.

    Returns:
        The pack's absolute path.
    """
    return str(resolve_rule_pack(PACK))


@pytest.mark.parametrize(
    ("options", "env", "local", "expected"),
    [
        ({"config": "p/python"}, "env.yml", ALL_LOCAL, ["p/python"]),
        ({"config": ["a.yml", "b.yml"]}, None, (), ["a.yml", "b.yml"]),
        ({"config": "auto"}, None, (".semgrep.yml",), ["auto"]),
        ({"config": "custom.yml", "rule_packs": [PACK]}, None, (), ["custom.yml", 1]),
        ({}, "one.yml two.yml", ALL_LOCAL, []),
        ({"rule_packs": [PACK]}, " one.yml\ttwo.yml ", (), ["one.yml", "two.yml", 1]),
        ({"rule_packs": [PACK]}, "-dash.yml", (), ["./-dash.yml", 1]),
        ({}, "   ", (".semgrep.yml",), [".semgrep.yml"]),
        ({}, None, ALL_LOCAL, [".semgrep.yml", ".semgrep.yaml", ".semgrep/"]),
        ({"rule_packs": [PACK]}, None, (".semgrep.yaml",), [".semgrep.yaml", 1]),
        ({}, None, (), []),
        ({"rule_packs": [PACK]}, None, (), [1]),
    ],
    ids=[
        "explicit-beats-env-and-local",
        "explicit-list",
        "explicit-auto-stays-auto",
        "explicit-plus-pack",
        "env-without-packs-passes-nothing",
        "env-with-packs-expands",
        "env-entry-protected-from-option-parsing",
        "blank-env-is-absent",
        "all-local-configs",
        "local-plus-pack",
        "nothing-is-semgrep-default",
        "pack-only-adds-no-registry",
    ],
)
def test_precedence_selects_config_arguments(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    options: dict[str, Any],
    env: str | None,
    local: tuple[str, ...],
    expected: list[str | int],
) -> None:
    """Explicit config, then SEMGREP_RULES, then local configs, then default.

    Args:
        tmp_path: Directory Semgrep runs from.
        monkeypatch: Sets ``SEMGREP_RULES`` for the case.
        options: Plugin options; setting ``config`` makes it explicit.
        env: ``SEMGREP_RULES`` value, or None to leave it unset.
        local: Repository configs to create.
        expected: ``--config`` values; ``1`` stands for the pack's file.
    """
    if env is not None:
        monkeypatch.setenv("SEMGREP_RULES", env)
    _write_local(tmp_path, local)
    plugin = SemgrepPlugin()
    plugin.set_options(**options)

    cmd = plugin._build_check_command(["a.py"], cwd=str(tmp_path))

    assert_that(_configs(cmd)).is_equal_to(
        [_pack() if entry == 1 else entry for entry in expected],
    )


def test_local_configs_are_probed_only_where_semgrep_runs(tmp_path: Path) -> None:
    """A config in a parent directory is not Semgrep's; only its cwd counts.

    Args:
        tmp_path: Parent holding a config above the nested scan root.
    """
    _write_local(tmp_path, (".semgrep.yml",))
    nested = tmp_path / "service"
    nested.mkdir()
    plugin = SemgrepPlugin()

    nested_cmd = plugin._build_check_command(["a.py"], cwd=str(nested))
    parent_cmd = plugin._build_check_command(["a.py"], cwd=str(tmp_path))

    assert_that(_configs(nested_cmd)).is_empty()
    assert_that(_configs(parent_cmd)).is_equal_to([".semgrep.yml"])


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({"settings.yml": "a: 1\n"}, ["auto"]),
        ({}, ["auto"]),
        (
            {"settings.yml": "a: 1\n", "top.yml": RULE_YAML, "sub/r.yaml": RULE_YAML},
            [".semgrep/sub/r.yaml", ".semgrep/top.yml"],
        ),
        ({"sub/r.yml": RULE_YAML, ".hidden/x.yml": RULE_YAML}, [".semgrep/"]),
        (
            {
                "settings.yml": "a: 1\n",
                "top.yml": RULE_YAML,
                "top.test.yml": "x = 1\n",
                "top.test.yaml": "x = 1\n",
                "sub/r.fixed.yml": "x = 1\n",
                "sub/r.fixed.yaml": "x = 1\n",
            },
            [".semgrep/top.yml"],
        ),
        ({"r.test.yml": "x = 1\n", "r.fixed.yaml": "x = 1\n"}, ["auto"]),
    ],
    ids=[
        "settings-only",
        "empty",
        "settings-beside-rules",
        "rules-only",
        "settings-beside-rules-and-fixtures",
        "fixtures-only",
    ],
)
def test_semgrep_dir_without_rules_never_drops_config(
    tmp_path: Path,
    files: dict[str, str],
    expected: list[str],
) -> None:
    """A ``.semgrep/`` is a rule config only when it holds rule files.

    Without ``--config`` Semgrep aborts beside an empty ``.semgrep/``, and
    passing a directory that holds ``settings.yml`` fails on that file.

    Args:
        tmp_path: Directory Semgrep runs from.
        files: Files to create under ``.semgrep/``.
        expected: The ``--config`` values lintro passes.
    """
    directory = tmp_path / ".semgrep"
    directory.mkdir()
    for name, text in files.items():
        (directory / name).parent.mkdir(parents=True, exist_ok=True)
        (directory / name).write_text(text, encoding="utf-8")
    plugin = SemgrepPlugin()

    cmd = plugin._build_check_command(["a.py"], cwd=str(tmp_path))

    assert_that(_configs(cmd)).is_equal_to(expected)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, []),
        ("", []),
        (" \n\t", []),
        ("a.yml", ["a.yml"]),
        ("'a b.yml'  p/python\nr/x", ["'a", "b.yml'", "p/python", "r/x"]),
    ],
    ids=["unset", "empty", "blank", "one", "whitespace-no-quoting"],
)
def test_semgrep_rules_splits_like_click(
    value: str | None,
    expected: list[str],
) -> None:
    """Split on any whitespace, with no shell quoting; blank is absent.

    Args:
        value: ``SEMGREP_RULES`` value.
        expected: Entries Semgrep would read.
    """
    assert_that(split_semgrep_rules(value)).is_equal_to(expected)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("semgrep:config=a.yml|p/python", ["a.yml", "p/python"]),
        ("semgrep:config=auto", ["auto"]),
    ],
    ids=["pipe-list", "scalar-auto"],
)
def test_cli_tool_options_reach_the_command(
    tmp_path: Path,
    raw: str,
    expected: list[str],
) -> None:
    """``--tool-options`` gives one ``--config`` per pipe-separated entry.

    Args:
        tmp_path: Directory Semgrep runs from, holding a local config.
        raw: The ``--tool-options`` value.
        expected: ``--config`` values in the command.
    """
    _write_local(tmp_path, (".semgrep.yml",))
    options: dict[str, Any] = dict(parse_tool_options(raw)["semgrep"])
    plugin = SemgrepPlugin()
    plugin.set_options(**options)

    cmd = plugin._build_check_command(["a.py"], cwd=str(tmp_path))

    assert_that(_configs(cmd)).is_equal_to(expected)


@pytest.mark.parametrize(
    "config",
    ["", "  ", [], ["a.yml", ""], ["a.yml", 3], 7],
    ids=["empty", "blank", "empty-list", "blank-entry", "non-string-entry", "int"],
)
def test_invalid_config_option_is_rejected(config: object) -> None:
    """A config that names no rule source fails before Semgrep runs.

    Args:
        config: Invalid option value.
    """
    plugin = SemgrepPlugin()
    options: dict[str, Any] = {"config": config}

    with pytest.raises(ValueError, match="config must be"):
        plugin.set_options(**options)


@pytest.mark.parametrize(
    ("env", "local", "rejected"),
    [
        ("auto", (), True),
        ("p/python auto", (), True),
        (None, (), True),
        ("p/python", (), False),
        (None, (".semgrep.yml",), False),
    ],
    ids=["env-auto", "env-list-with-auto", "default", "env-ruleset", "local"],
)
def test_metrics_off_is_checked_against_the_rules_in_effect(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    env: str | None,
    local: tuple[str, ...],
    rejected: bool,
) -> None:
    """Registry ``auto`` from any source conflicts with metrics off.

    Args:
        tmp_path: Directory Semgrep runs from.
        monkeypatch: Sets ``SEMGREP_RULES`` for the case.
        env: ``SEMGREP_RULES`` value, or None to leave it unset.
        local: Repository configs to create.
        rejected: Whether lintro refuses the combination.
    """
    if env is not None:
        monkeypatch.setenv("SEMGREP_RULES", env)
    _write_local(tmp_path, local)
    plugin = SemgrepPlugin()
    plugin.set_options(metrics="off")

    if rejected:
        with pytest.raises(ValueError, match="metrics=off cannot be combined"):
            plugin._build_check_command(["a.py"], cwd=str(tmp_path))
    else:
        cmd = plugin._build_check_command(["a.py"], cwd=str(tmp_path))
        assert_that(cmd[cmd.index("--metrics") + 1]).is_equal_to("off")


def _scripted_scan(
    plugin: SemgrepPlugin,
    root: Path,
    respond: Callable[[list[str]], SubprocessResult],
) -> tuple[Any, list[list[str]]]:
    """Run the plugin over ``root`` against a scripted Semgrep.

    Args:
        plugin: Plugin under test.
        root: Directory to scan.
        respond: Answers one invocation given its command line.

    Returns:
        The result and every command line Semgrep was run with.
    """
    calls: list[list[str]] = []

    def fake(cmd: list[str], **_kwargs: object) -> SubprocessResult:
        """Record the command and answer it.

        Args:
            cmd: Command line lintro ran.
            **_kwargs: Timeout and working directory, unused.

        Returns:
            The scripted answer.
        """
        calls.append(cmd)
        return respond(cmd)

    with (
        patch.object(plugin, "_run_subprocess_result", side_effect=fake),
        patch(
            "lintro.plugins.execution_preparation.verify_tool_version",
            return_value=None,
        ),
    ):
        result = plugin.check([str(root)], {})
    return result, calls


def _clean(cmd: list[str]) -> SubprocessResult:
    """Answer an invocation with a clean report for its files.

    Args:
        cmd: Command line lintro ran; trailing ``.py`` arguments are files.

    Returns:
        Exit 0 with no findings.
    """
    files = [arg for arg in cmd if arg.endswith(".py")]
    text = json.dumps({"results": [], "errors": [], "paths": {"scanned": files}})
    return SubprocessResult(0, text, "", text)


@pytest.mark.parametrize("env", [None, "env_rules.yml"], ids=["local", "env"])
def test_every_batch_loads_the_same_rules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    env: str | None,
) -> None:
    """A batched scan resolves its rules once; every batch carries them.

    Args:
        tmp_path: Directory with six files and a local config.
        monkeypatch: Sets ``SEMGREP_RULES`` for the case.
        env: ``SEMGREP_RULES`` value, or None to leave it unset.
    """
    if env is not None:
        monkeypatch.setenv("SEMGREP_RULES", env)
    _write_local(tmp_path, (".semgrep.yml",))
    for index in range(6):
        (tmp_path / f"f{index}.py").write_text("value = 1\n")
    plugin = SemgrepPlugin()
    plugin.set_options(rule_packs=[PACK])
    prefix = plugin._build_check_command(files=[], cwd=str(tmp_path))
    budget = argv_cost(prefix) + 2 * argv_cost(["./f0.py"])

    with patch(
        "lintro.tools.core.argv_batching.argv_byte_budget",
        return_value=budget,
    ):
        result, calls = _scripted_scan(plugin, tmp_path, _clean)

    first = "env_rules.yml" if env else ".semgrep.yml"
    assert_that(calls).is_length(3)
    assert_that([_configs(cmd) for cmd in calls]).contains_only([first, _pack()])
    assert_that(result.success).is_true()
    summaries = [note["summary"] for note in tool_notes(result.metadata)]
    assert_that(summaries).contains(
        "rules: SEMGREP_RULES" if env else "rules: .semgrep.yml",
    )


def test_invalid_local_config_fails_the_scan_visibly(tmp_path: Path) -> None:
    """A rule config Semgrep rejects fails the run; it never reads as clean.

    Args:
        tmp_path: Directory with a broken local config.
    """
    (tmp_path / ".semgrep.yml").write_text("not_rules: 1\n", encoding="utf-8")
    (tmp_path / "a.py").write_text("value = 1\n")
    report = {
        "results": [],
        "errors": [
            {
                "code": 7,
                "level": "error",
                "type": "SemgrepError",
                "message": "invalid configuration file found (1 configs were invalid)",
            },
        ],
        "paths": {"scanned": []},
    }
    text = json.dumps(report)

    result, calls = _scripted_scan(
        SemgrepPlugin(),
        tmp_path,
        lambda _cmd: SubprocessResult(7, text, "", text),
    )

    assert_that(_configs(calls[0])).is_equal_to([".semgrep.yml"])
    assert_that(result.success).is_false()
    assert_that(result.execution_failed).is_true()
    assert_that(result.output).contains("invalid configuration file")
    notes = tool_notes(result.metadata)
    assert_that([note["summary"] for note in notes]).contains("rules: .semgrep.yml")


@pytest.mark.parametrize(
    ("options", "env", "summary", "phrases"),
    [
        ({}, None, "rules: registry auto", ["Semgrep's default (auto)", "auto"]),
        (
            {"config": ["p/python", "mine.yml"]},
            None,
            "rules: lintro config (registry)",
            ["lintro config option (p/python, mine.yml)", "in use: p/python."],
        ),
        ({}, "mine.yml", "rules: SEMGREP_RULES", ["SEMGREP_RULES (mine.yml)"]),
        ({"rule_packs": [PACK]}, None, "rules: packs only", [f"Rule packs: {PACK}"]),
    ],
    ids=["default", "explicit-registry", "env-local-file", "packs-only"],
)
def test_note_names_the_rule_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    options: dict[str, Any],
    env: str | None,
    summary: str,
    phrases: list[str],
) -> None:
    """The result says which rules it is clean against, and any registry use.

    Args:
        tmp_path: Directory Semgrep runs from.
        monkeypatch: Sets ``SEMGREP_RULES`` for the case.
        options: Plugin options.
        env: ``SEMGREP_RULES`` value, or None to leave it unset.
        summary: Expected short note.
        phrases: Text the full note contains.
    """
    if env is not None:
        monkeypatch.setenv("SEMGREP_RULES", env)
    (tmp_path / "a.py").write_text("value = 1\n")
    plugin = SemgrepPlugin()
    plugin.set_options(**options)

    result, _calls = _scripted_scan(plugin, tmp_path, _clean)

    note = tool_notes(result.metadata)[0]
    assert_that(note["summary"]).is_equal_to(summary)
    assert_that(note["message"]).contains(*phrases)


@pytest.mark.parametrize(
    ("packs", "expected"),
    [([], []), ([PACK], ["home", 1])],
    ids=["without-packs", "with-packs"],
)
def test_semgrep_rules_home_entry_is_expanded_with_packs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    packs: list[str],
    expected: list[str | int],
) -> None:
    """A ``~/`` entry in ``SEMGREP_RULES`` still names the home directory.

    Without packs Semgrep reads and expands the variable itself; with packs
    lintro passes the entry, expanded, instead of a literal ``./~`` path.

    Args:
        tmp_path: Directory Semgrep runs from, holding the fake home.
        monkeypatch: Sets ``SEMGREP_RULES`` and the home directory.
        packs: Enabled rule packs.
        expected: ``--config`` values; ``"home"`` is the expanded entry and
            ``1`` the pack's file.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("SEMGREP_RULES", "~/rules.yml")
    plugin = SemgrepPlugin()
    plugin.set_options(rule_packs=packs)

    cmd = plugin._build_check_command(["a.py"], cwd=str(tmp_path))

    named = {"home": str(home / "rules.yml"), 1: _pack()}
    assert_that(_configs(cmd)).is_equal_to([named[entry] for entry in expected])
