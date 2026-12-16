"""The ``relaxed`` option reaches yamllint as config data, never as a flag (#3547).

yamllint has no ``--relaxed`` flag; its relaxed preset is ``-d relaxed``. These
tests pin the argv lintro builds, how ``relaxed`` combines with the config
options, and that every option is read from the options merged for one run.
yamllint itself is replaced by a recorder, so nothing here needs the binary.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
import yaml
from assertpy import assert_that

from lintro.models.core.tool_result import ToolResult
from lintro.tools.yamllint.definition import YamllintPlugin
from lintro.tools.yamllint.invocation_options import YamllintRunOptions


@pytest.fixture
def argv_log(
    yamllint_plugin: YamllintPlugin,
    monkeypatch: pytest.MonkeyPatch,
) -> list[list[str]]:
    """Record the argv of every yamllint run instead of starting yamllint.

    Args:
        yamllint_plugin: The YamllintPlugin instance to test.
        monkeypatch: Pytest fixture used to replace the subprocess runner.

    Returns:
        The list each run's argv is appended to.
    """
    runs: list[list[str]] = []

    def record(cmd: list[str], **_: Any) -> tuple[bool, str]:
        runs.append(list(cmd))
        return True, ""

    monkeypatch.setattr(yamllint_plugin, "_run_subprocess", record)
    return runs


@pytest.fixture
def yaml_file(tmp_path: Path) -> str:
    """Create a YAML file for the plugin to check.

    Args:
        tmp_path: Directory to create the file in.

    Returns:
        The file's path.
    """
    target = tmp_path / "sub" / "doc.yaml"
    target.parent.mkdir()
    target.write_text("key: value\n")
    return str(target)


def _flag_value(argv: list[str], flag: str) -> str:
    """Return the argument that follows ``flag``.

    Args:
        argv: A yamllint argv.
        flag: The option to look up.

    Returns:
        The value after the first ``flag``.
    """
    return argv[argv.index(flag) + 1]


def test_relaxed_true_passes_config_data_not_a_flag(
    yamllint_plugin: YamllintPlugin,
    argv_log: list[list[str]],
    yaml_file: str,
) -> None:
    """``relaxed`` becomes ``-d relaxed`` and no flag yamllint lacks.

    Args:
        yamllint_plugin: The YamllintPlugin instance to test.
        argv_log: The recorded argv of each run.
        yaml_file: The file to check.
    """
    yamllint_plugin.set_options(relaxed=True)
    yamllint_plugin.check([yaml_file], {})

    assert_that(argv_log).is_length(1)
    argv = argv_log[0]
    assert_that(argv).does_not_contain("--relaxed")
    assert_that(_flag_value(argv, "-d")).is_equal_to("relaxed")
    assert_that(argv).does_not_contain("--config-file").does_not_contain("-c")


def test_relaxed_false_adds_no_config_data(
    yamllint_plugin: YamllintPlugin,
    argv_log: list[list[str]],
    yaml_file: str,
) -> None:
    """Without ``relaxed`` yamllint gets neither the preset nor its flag.

    Args:
        yamllint_plugin: The YamllintPlugin instance to test.
        argv_log: The recorded argv of each run.
        yaml_file: The file to check.
    """
    yamllint_plugin.set_options(relaxed=False)
    yamllint_plugin.check([yaml_file], {})

    (
        assert_that(argv_log[0])
        .does_not_contain("--relaxed")
        .does_not_contain("-d")
        .does_not_contain("--config-data")
    )


def test_relaxed_keeps_strict_and_no_warnings(
    yamllint_plugin: YamllintPlugin,
    argv_log: list[list[str]],
    yaml_file: str,
) -> None:
    """``strict`` and ``no_warnings`` are separate flags and still apply.

    Args:
        yamllint_plugin: The YamllintPlugin instance to test.
        argv_log: The recorded argv of each run.
        yaml_file: The file to check.
    """
    yamllint_plugin.set_options(relaxed=True, strict=True, no_warnings=True)
    yamllint_plugin.check([yaml_file], {})

    argv = argv_log[0]
    assert_that(argv).contains("--strict", "--no-warnings")
    assert_that(_flag_value(argv, "-d")).is_equal_to("relaxed")


def test_relaxed_merges_into_config_data(
    yamllint_plugin: YamllintPlugin,
    argv_log: list[list[str]],
    yaml_file: str,
) -> None:
    """``relaxed`` with ``config_data`` extends the preset with those rules.

    Args:
        yamllint_plugin: The YamllintPlugin instance to test.
        argv_log: The recorded argv of each run.
        yaml_file: The file to check.
    """
    yamllint_plugin.set_options(
        relaxed=True,
        config_data="rules:\n  colons: disable\n",
    )
    yamllint_plugin.check([yaml_file], {})

    sent = yaml.safe_load(_flag_value(argv_log[0], "-d"))
    assert_that(sent).is_equal_to(
        {"extends": "relaxed", "rules": {"colons": "disable"}},
    )
    assert_that(argv_log[0]).does_not_contain("--config-data")


def test_relaxed_merge_keeps_the_first_merge_source_winning() -> None:
    """A merge key in ``config_data`` resolves with the earlier source winning."""
    resolved = YamllintRunOptions.from_mapping(
        {
            "relaxed": True,
            "config_data": "rules: {<<: [{colons: disable}, {colons: enable}]}",
        },
    )

    assert_that(yaml.safe_load(resolved.inline_config or "")).is_equal_to(
        {"extends": "relaxed", "rules": {"colons": "disable"}},
    )


def test_config_data_alone_is_passed_unchanged(
    yamllint_plugin: YamllintPlugin,
    argv_log: list[list[str]],
    yaml_file: str,
) -> None:
    """``config_data`` without ``relaxed`` reaches yamllint verbatim.

    Args:
        yamllint_plugin: The YamllintPlugin instance to test.
        argv_log: The recorded argv of each run.
        yaml_file: The file to check.
    """
    data = "{extends: default, rules: {colons: disable}}"
    yamllint_plugin.set_options(config_data=data)
    yamllint_plugin.check([yaml_file], {})

    assert_that(_flag_value(argv_log[0], "-d")).is_equal_to(data)


@pytest.mark.parametrize(
    ("first", "second", "needle"),
    [
        ({"config_file": "ci.yaml"}, {"relaxed": True}, "config_file"),
        ({"relaxed": True}, {"config_file": "ci.yaml"}, "config_file"),
        ({"config_file": "ci.yaml"}, {"config_data": "{}"}, "config_data"),
        ({"relaxed": True}, {"config_data": "extends: default"}, "extends"),
        ({"relaxed": True}, {"config_data": "[a, b]"}, "mapping"),
        ({"relaxed": True}, {"config_data": "a: [unclosed"}, "not valid YAML"),
    ],
    ids=[
        "config_file_then_relaxed",
        "relaxed_then_config_file",
        "config_file_with_config_data",
        "relaxed_with_extends",
        "relaxed_with_sequence_data",
        "relaxed_with_invalid_yaml",
    ],
)
def test_conflicting_options_are_rejected_when_set(
    yamllint_plugin: YamllintPlugin,
    first: dict[str, object],
    second: dict[str, object],
    needle: str,
) -> None:
    """A combination yamllint cannot take is refused by ``set_options``.

    Args:
        yamllint_plugin: The YamllintPlugin instance to test.
        first: Options set first.
        second: Options set second, completing the conflict.
        needle: Text the message must contain.
    """
    yamllint_plugin.set_options(**first)  # type: ignore[arg-type]

    with pytest.raises(ValueError, match=needle) as raised:
        yamllint_plugin.set_options(**second)  # type: ignore[arg-type]

    assert_that(str(raised.value)).does_not_contain("usage:")
    for key, value in second.items():
        assert_that(yamllint_plugin.options.get(key)).is_not_equal_to(value)


def test_per_run_relaxed_conflicting_with_instance_config_fails_visibly(
    yamllint_plugin: YamllintPlugin,
    argv_log: list[list[str]],
    yaml_file: str,
    tmp_path: Path,
) -> None:
    """``relaxed`` given for one run still cannot override a ``config_file``.

    Args:
        yamllint_plugin: The YamllintPlugin instance to test.
        argv_log: The recorded argv of each run.
        yaml_file: The file to check.
        tmp_path: Directory holding the config file.
    """
    config = tmp_path / "ci.yaml"
    config.write_text("extends: default\n")
    yamllint_plugin.set_options(config_file=str(config))

    result = yamllint_plugin.check([yaml_file], {"relaxed": True})

    assert_that(result.success).is_false()
    assert_that(result.output).contains("relaxed", "config_file")
    assert_that(result.output).does_not_contain("usage:")
    assert_that(argv_log).is_empty()


def test_relaxed_with_discovered_config_fails_visibly(
    yamllint_plugin: YamllintPlugin,
    argv_log: list[list[str]],
    yaml_file: str,
    tmp_path: Path,
) -> None:
    """``relaxed`` is refused, naming the project config yamllint would use.

    Args:
        yamllint_plugin: The YamllintPlugin instance to test.
        argv_log: The recorded argv of each run.
        yaml_file: The file to check, below the project config.
        tmp_path: Directory holding the project config.
    """
    config = tmp_path / ".yamllint"
    config.write_text("extends: default\n")
    yamllint_plugin.set_options(relaxed=True)

    result = yamllint_plugin.check([yaml_file], {})

    assert_that(result.success).is_false()
    assert_that(result.output).contains("relaxed", str(config), "extends: relaxed")
    assert_that(argv_log).is_empty()


def test_relaxed_with_config_data_ignores_discovered_config(
    yamllint_plugin: YamllintPlugin,
    argv_log: list[list[str]],
    yaml_file: str,
    tmp_path: Path,
) -> None:
    """Inline config data replaces discovery, so ``relaxed`` merges into it.

    Args:
        yamllint_plugin: The YamllintPlugin instance to test.
        argv_log: The recorded argv of each run.
        yaml_file: The file to check, below a project config.
        tmp_path: Directory holding the project config.
    """
    (tmp_path / ".yamllint").write_text("extends: default\n")
    yamllint_plugin.set_options(relaxed=True, config_data="rules: {}")

    result = yamllint_plugin.check([yaml_file], {})

    assert_that(result.success).is_true()
    assert_that(argv_log[0]).does_not_contain("--config-file")
    assert_that(yaml.safe_load(_flag_value(argv_log[0], "-d"))).contains_entry(
        {"extends": "relaxed"},
    )


def test_per_run_config_file_takes_effect(
    yamllint_plugin: YamllintPlugin,
    argv_log: list[list[str]],
    yaml_file: str,
    tmp_path: Path,
) -> None:
    """A ``config_file`` passed to ``check`` is the one yamllint receives.

    Args:
        yamllint_plugin: The YamllintPlugin instance to test.
        argv_log: The recorded argv of each run.
        yaml_file: The file to check.
        tmp_path: Directory holding the config file.
    """
    (tmp_path / ".yamllint").write_text("extends: default\n")
    per_run = tmp_path / "per-run.yaml"
    per_run.write_text("extends: relaxed\n")

    yamllint_plugin.check([yaml_file], {"config_file": str(per_run)})

    assert_that(_flag_value(argv_log[0], "--config-file")).is_equal_to(
        os.path.abspath(per_run),
    )


def test_per_run_config_file_overrides_the_instance_option(
    yamllint_plugin: YamllintPlugin,
    argv_log: list[list[str]],
    yaml_file: str,
    tmp_path: Path,
) -> None:
    """The per-run ``config_file`` wins over the one set on the plugin.

    Args:
        yamllint_plugin: The YamllintPlugin instance to test.
        argv_log: The recorded argv of each run.
        yaml_file: The file to check.
        tmp_path: Directory holding both config files.
    """
    instance = tmp_path / "instance.yaml"
    per_run = tmp_path / "per-run.yaml"
    for config in (instance, per_run):
        config.write_text("extends: default\n")
    yamllint_plugin.set_options(config_file=str(instance))

    yamllint_plugin.check([yaml_file], {"config_file": str(per_run)})
    yamllint_plugin.check([yaml_file], {})

    assert_that([_flag_value(argv, "--config-file") for argv in argv_log]).is_equal_to(
        [os.path.abspath(per_run), os.path.abspath(instance)],
    )


def test_per_run_options_take_effect_for_that_run_only(
    yamllint_plugin: YamllintPlugin,
    argv_log: list[list[str]],
    yaml_file: str,
) -> None:
    """``relaxed``, ``strict``, ``no_warnings`` and ``format`` are read per run.

    Args:
        yamllint_plugin: The YamllintPlugin instance to test.
        argv_log: The recorded argv of each run.
        yaml_file: The file to check.
    """
    yamllint_plugin.check(
        [yaml_file],
        {"relaxed": True, "strict": True, "no_warnings": True, "format": "github"},
    )
    yamllint_plugin.check([yaml_file], {})

    per_run, plain = argv_log
    assert_that(per_run).contains("--strict", "--no-warnings")
    assert_that(_flag_value(per_run, "-d")).is_equal_to("relaxed")
    assert_that(_flag_value(per_run, "--format")).is_equal_to("github")
    (
        assert_that(plain)
        .does_not_contain("--strict")
        .does_not_contain("--no-warnings")
        .does_not_contain("-d")
    )
    assert_that(_flag_value(plain, "--format")).is_equal_to("parsable")


def test_per_run_config_data_replaces_discovery(
    yamllint_plugin: YamllintPlugin,
    argv_log: list[list[str]],
    yaml_file: str,
    tmp_path: Path,
) -> None:
    """A per-run ``config_data`` stops the project config being searched for.

    Args:
        yamllint_plugin: The YamllintPlugin instance to test.
        argv_log: The recorded argv of each run.
        yaml_file: The file to check.
        tmp_path: Directory holding a project config.
    """
    (tmp_path / ".yamllint").write_text("extends: default\n")

    yamllint_plugin.check([yaml_file], {"config_data": "extends: default"})

    assert_that(argv_log[0]).does_not_contain("--config-file")
    assert_that(_flag_value(argv_log[0], "-d")).is_equal_to("extends: default")


@pytest.mark.parametrize(
    ("per_run", "needle"),
    [
        ({"relaxed": "yes"}, "relaxed must be a boolean"),
        ({"strict": 1}, "strict must be a boolean"),
        ({"config_file": 3}, "config_file must be a string"),
        ({"config_file": "a.yaml", "config_data": "{}"}, "config_data"),
    ],
    ids=["relaxed_type", "strict_type", "config_file_type", "both_config_sources"],
)
def test_invalid_per_run_options_fail_the_run_visibly(
    yamllint_plugin: YamllintPlugin,
    argv_log: list[list[str]],
    yaml_file: str,
    per_run: dict[str, object],
    needle: str,
) -> None:
    """Per-run options skip ``set_options``, so ``check`` validates them itself.

    Args:
        yamllint_plugin: The YamllintPlugin instance to test.
        argv_log: The recorded argv of each run.
        yaml_file: The file to check.
        per_run: The options given to ``check``.
        needle: Text the failure must contain.
    """
    result: ToolResult = yamllint_plugin.check([yaml_file], per_run)

    assert_that(result.success).is_false()
    assert_that(result.output).contains(needle)
    assert_that(argv_log).is_empty()


def test_run_options_resolve_without_a_plugin() -> None:
    """The resolved options expose what ends up on the command line."""
    resolved = YamllintRunOptions.from_mapping(
        {"relaxed": True, "config_data": "rules: {}", "format": "STANDARD"},
    )

    assert_that(resolved.format).is_equal_to("standard")
    assert_that(resolved.config_data).is_equal_to("rules: {}")
    assert_that(yaml.safe_load(resolved.inline_config or "")).is_equal_to(
        {"extends": "relaxed", "rules": {}},
    )
