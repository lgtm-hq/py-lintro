"""Tests for the Trivy plugin definition and options."""

from __future__ import annotations

import pytest
from assertpy import assert_that

from lintro.enums.tool_type import ToolType
from lintro.tools.trivy.definition import TRIVY_DEFAULT_TIMEOUT, TrivyPlugin


def test_definition_is_an_opt_in_check_only_scanner(
    trivy_plugin: TrivyPlugin,
) -> None:
    """Trivy is opt-in, check-only, project-scoped and not cacheable.

    Args:
        trivy_plugin: Plugin under test.
    """
    definition = trivy_plugin.definition

    assert_that(definition.name).is_equal_to("trivy")
    assert_that(definition.default_enabled).is_false()
    assert_that(definition.can_fix).is_false()
    assert_that(definition.tool_type & ToolType.SECURITY).is_true()
    assert_that(definition.tool_type & ToolType.INFRASTRUCTURE).is_true()
    assert_that(definition.file_patterns).is_empty()
    assert_that(definition.partitionable).is_false()
    assert_that(definition.incremental_cacheable).is_false()
    assert_that(definition.native_configs).contains("trivy.yaml", ".trivy.yaml")
    assert_that(definition.version_command).is_equal_to(["trivy", "--version"])
    assert_that(definition.default_timeout).is_equal_to(TRIVY_DEFAULT_TIMEOUT)


def test_only_timeout_is_a_lintro_option(trivy_plugin: TrivyPlugin) -> None:
    """Lintro owns no Trivy policy: timeout is its only option.

    Args:
        trivy_plugin: Plugin under test.
    """
    assert_that(set(trivy_plugin.definition.option_kinds)).is_equal_to({"timeout"})


@pytest.mark.parametrize("value", [0, -5, "abc"])
def test_invalid_timeout_is_rejected(trivy_plugin: TrivyPlugin, value: object) -> None:
    """A non-positive or non-integer timeout is refused.

    Args:
        trivy_plugin: Plugin under test.
        value: Invalid timeout.
    """
    with pytest.raises(ValueError):
        trivy_plugin.set_options(timeout=value)


def test_fix_is_not_supported(trivy_plugin: TrivyPlugin) -> None:
    """Trivy has no fix mode.

    Args:
        trivy_plugin: Plugin under test.
    """
    with pytest.raises(NotImplementedError):
        trivy_plugin.fix(["."], {})


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("CVE-2019-19844", "https://avd.aquasec.com/nvd/cve-2019-19844"),
        ("DS-0002", "https://avd.aquasec.com/misconfig/ds-0002"),
        ("AVD-DS-0002", "https://avd.aquasec.com/misconfig/ds-0002"),
        ("github-pat", None),
        ("GHSA-vfq6-hq5r-27r6", None),
    ],
)
def test_doc_url(trivy_plugin: TrivyPlugin, code: str, expected: str | None) -> None:
    """Doc URLs point at the Aqua Vulnerability Database when one exists.

    Args:
        trivy_plugin: Plugin under test.
        code: Finding id.
        expected: Expected URL.
    """
    assert_that(trivy_plugin.doc_url(code)).is_equal_to(expected)


def test_no_paths_is_no_files(trivy_plugin: TrivyPlugin) -> None:
    """With nothing to scan the plugin reports no files, not a pass.

    Args:
        trivy_plugin: Plugin under test.
    """
    result = trivy_plugin.check([], {})

    assert_that(result.output).is_equal_to("No paths to check.")
