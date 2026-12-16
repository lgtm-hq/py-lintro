"""Every per-tool option is classified as a run option or a rule (#3676)."""

import copy
import dataclasses
import gc
import inspect
from typing import Any

import pytest
from assertpy import assert_that

from lintro.enums.option_kind import OptionKind
from lintro.plugins.discovery import discover_builtin_tools
from lintro.plugins.protocol import (
    RULE,
    RUN,
    OptionSpec,
    ToolDefinition,
    no_native_home,
)
from lintro.plugins.registry import ToolRegistry
from lintro.tools.pytest.pytest_config import PytestConfiguration
from lintro.utils.run_options import CONFIG_SELECTORS


def _builtin_tools() -> dict[str, Any]:
    """Load every builtin plugin.

    Returns:
        Plugins keyed by registered name.
    """
    discover_builtin_tools()
    return {name: ToolRegistry.get(name) for name in ToolRegistry.get_names()}


def _declared_options(tool: Any) -> set[str]:
    """Collect the options a plugin advertises without a classification.

    Args:
        tool: Registered plugin.

    Returns:
        Its ``default_options`` keys and explicit ``set_options`` parameters.
    """
    parameters = inspect.signature(tool.set_options).parameters.values()
    explicit = {
        parameter.name
        for parameter in parameters
        if parameter.kind
        in {inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY}
    }
    return set(tool.definition.default_options) | explicit


def test_every_builtin_option_is_classified() -> None:
    """Fail when a plugin adds an option without saying who owns it."""
    unclassified = {
        f"{name}.{key}"
        for name, tool in _builtin_tools().items()
        for key in _declared_options(tool) - set(tool.definition.option_kinds)
    }
    assert_that(sorted(unclassified)).is_empty()


def test_classified_options_are_accepted_by_the_plugin() -> None:
    """Reject a classification for an option the plugin cannot receive."""
    stray = {
        f"{name}.{key}"
        for name, tool in _builtin_tools().items()
        for key in set(tool.definition.option_kinds) - _declared_options(tool)
        if not any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in inspect.signature(tool.set_options).parameters.values()
        )
    }
    assert_that(sorted(stray)).is_empty()


def test_every_pytest_setting_is_classified() -> None:
    """Cover the pytest settings that arrive through ``**kwargs``."""
    kinds = _builtin_tools()["pytest"].definition.option_kinds
    fields = {field.name for field in dataclasses.fields(PytestConfiguration)}
    assert_that(sorted(fields - set(kinds))).is_empty()


def test_config_selectors_are_run_options() -> None:
    """Keep every verified native-config selector settable under tools.<name>."""
    tools = _builtin_tools()
    kinds = {
        name: tools[name].definition.option_kinds[selector].kind
        for name, selector in CONFIG_SELECTORS.items()
    }
    assert_that(set(kinds.values())).is_equal_to({OptionKind.RUN})


def test_yaml_run_options_follow_the_classification() -> None:
    """Forward exactly the run options and the rules with no native home."""
    tool = _builtin_tools()["semgrep"]
    assert_that(sorted(tool.definition.run_options)).contains(
        "config",
        "metrics",
        "exclude_rule",
        "severity",
    )
    (
        assert_that(_builtin_tools()["ruff"].definition.run_options)
        .does_not_contain("select")
        .does_not_contain("line_length")
    )


def test_definition_derives_run_options_from_option_kinds() -> None:
    """Leave rules and command-line-only options out of the YAML set."""
    definition = ToolDefinition(
        name="probe",
        description="Probe",
        option_kinds={
            "timeout": RUN,
            "rules": RULE,
            "ignore": no_native_home("the probe reads no config file"),
            "deadline": RUN.because("means two things", cli_only=True),
        },
    )
    assert_that(sorted(definition.run_options)).is_equal_to(["ignore", "timeout"])


def test_definition_keeps_run_options_for_unclassified_plugins() -> None:
    """Keep a third-party plugin's own run_options when it classifies nothing."""
    definition = ToolDefinition(
        name="probe",
        description="Probe",
        run_options=frozenset({"timeout", "jobs"}),
    )
    assert_that(sorted(definition.run_options)).is_equal_to(["jobs", "timeout"])


def test_definition_rejects_run_options_that_disagree() -> None:
    """Refuse run_options that contradict option_kinds, the only source."""
    with pytest.raises(ValueError, match="declare run options in option_kinds"):
        ToolDefinition(
            name="probe",
            description="Probe",
            run_options=frozenset({"timeout", "jobs"}),
            option_kinds={"timeout": RUN, "jobs": RULE},
        )


def _classified() -> ToolDefinition:
    """Build a definition whose derived run options are not the default.

    Returns:
        A classified probe definition.
    """
    return ToolDefinition(
        name="probe",
        description="Probe",
        option_kinds={"timeout": RUN, "jobs": RUN, "rules": RULE},
    )


def test_replace_keeps_a_classified_definition_working() -> None:
    """Allow dataclasses.replace for a change that leaves options alone."""
    copy = dataclasses.replace(_classified(), description="Renamed")
    assert_that(copy.description).is_equal_to("Renamed")
    assert_that(sorted(copy.run_options)).is_equal_to(["jobs", "timeout"])


def test_replace_rederives_run_options_from_new_option_kinds() -> None:
    """Derive run_options again when replace changes the classification."""
    copy = dataclasses.replace(
        _classified(),
        option_kinds={"timeout": RUN, "jobs": RULE},
    )
    assert_that(sorted(copy.run_options)).is_equal_to(["timeout"])


def test_reused_run_options_stay_an_explicit_declaration() -> None:
    """Treat another definition's run_options as explicit input.

    A definition without a classification keeps the reused set as its own,
    and one with a different classification rejects it.
    """
    source = _classified()
    reused = ToolDefinition(name="b", description="B", run_options=source.run_options)
    assert_that(sorted(reused.run_options)).is_equal_to(["jobs", "timeout"])
    other = ToolDefinition(
        name="c",
        description="C",
        option_kinds={"verbose": RUN},
    )
    with pytest.raises(ValueError, match="declare run options in option_kinds"):
        dataclasses.replace(other, run_options=source.run_options)
    assert_that(type(source.run_options)).is_equal_to(frozenset)


def test_explicit_default_run_options_must_agree() -> None:
    """Reject an explicit frozenset({"timeout"}) that disagrees.

    Only an omitted run_options is derived; an explicit one equal to the
    default value is a declaration like any other.
    """
    with pytest.raises(ValueError, match="declare run options in option_kinds"):
        ToolDefinition(
            name="probe",
            description="Probe",
            run_options=frozenset({"timeout"}),
            option_kinds={"timeout": RUN, "jobs": RUN},
        )


def _verbose_only() -> ToolDefinition:
    """Build a definition whose only run option is verbose.

    Returns:
        A classified probe definition.
    """
    return ToolDefinition(name="c", description="C", option_kinds={"verbose": RUN})


@pytest.mark.parametrize(
    ("kinds", "expected"),
    [
        (lambda: _verbose_only().option_kinds, ["verbose"]),
        (lambda: {}, ["timeout"]),
    ],
    ids=["other-definitions-snapshot", "empty"],
)
def test_replace_classification_rederives_for_any_mapping(
    kinds: Any,
    expected: list[str],
) -> None:
    """Derive again from another definition's snapshot, or reset when empty.

    Args:
        kinds: Factory for the replacement classification.
        expected: Run options the replacement derives.
    """
    copy = dataclasses.replace(_classified(), option_kinds=kinds())
    assert_that(sorted(copy.run_options)).is_equal_to(expected)


def test_replace_does_not_depend_on_other_copies_living() -> None:
    """Keep replace working after a shallow copy of the source is collected."""
    source = _classified()
    clone = copy.copy(source)
    del clone
    gc.collect()
    replaced = dataclasses.replace(source, option_kinds={"verbose": RUN})
    assert_that(sorted(replaced.run_options)).is_equal_to(["verbose"])


def _with_verbose_only(run_options: frozenset[str]) -> ToolDefinition:
    """Declare run_options next to a classification that disagrees.

    Args:
        run_options: Explicit run options.

    Returns:
        Never returns for a disagreeing set.
    """
    return ToolDefinition(
        name="b",
        description="B",
        run_options=run_options,
        option_kinds={"verbose": RUN},
    )


def test_foreign_run_options_with_a_classification_always_raise() -> None:
    """Reject another definition's set whether or not that definition lives."""
    source = _classified()
    reused = source.run_options
    with pytest.raises(ValueError, match="declare run options in option_kinds"):
        _with_verbose_only(reused)
    del source
    gc.collect()
    with pytest.raises(ValueError, match="declare run options in option_kinds"):
        _with_verbose_only(reused)


def test_option_kinds_is_a_read_only_snapshot() -> None:
    """Keep run_options in step when the caller's dict changes later."""
    kinds = {"timeout": RUN, "jobs": RUN}
    definition = ToolDefinition(name="probe", description="Probe", option_kinds=kinds)
    kinds["jobs"] = RULE
    assert_that(definition.option_kinds["jobs"]).is_equal_to(RUN)
    with pytest.raises(TypeError):
        definition.option_kinds["jobs"] = RULE  # type: ignore[index]


def test_classified_definition_survives_deepcopy() -> None:
    """Deep-copy a definition holding a read-only mapping."""
    restored = copy.deepcopy(_classified())
    assert_that(dict(restored.option_kinds)).is_equal_to(
        dict(_classified().option_kinds),
    )
    assert_that(sorted(restored.run_options)).is_equal_to(["jobs", "timeout"])


@pytest.mark.parametrize(
    "spec",
    [
        {"kind": OptionKind.RULE_WITHOUT_NATIVE_HOME},
        {"kind": OptionKind.RUN, "cli_only": True},
        {"kind": OptionKind.RULE_WITHOUT_NATIVE_HOME, "reason": "  "},
    ],
    ids=["no-native-home", "cli-only", "blank-reason"],
)
def test_judgement_calls_need_a_reason(spec: dict[str, Any]) -> None:
    """Require the one-line reason the issue asks for.

    Args:
        spec: OptionSpec fields without a usable reason.
    """
    with pytest.raises(ValueError, match="needs a one-line reason"):
        OptionSpec(**spec)


def test_rule_is_never_cli_only() -> None:
    """Refuse a rule marked cli_only, since rules are never read from YAML."""
    with pytest.raises(ValueError, match="never read from tools"):
        OptionSpec(OptionKind.RULE, "reason", cli_only=True)


def test_reserved_key_collisions_are_recorded() -> None:
    """Record how the two reserved tools.<name> keys reach their plugins."""
    tools = _builtin_tools()
    enabled = tools["idiom-review"].definition.option_kinds["enabled"]
    rule_packs = tools["semgrep"].definition.option_kinds["rule_packs"]
    assert_that(enabled.cli_only).is_true()
    assert_that(enabled.reason).contains("tools.idiom-review.enabled")
    assert_that(rule_packs.applies_from_yaml).is_true()
    assert_that(rule_packs.reason).contains("tools.semgrep.rule_packs")
