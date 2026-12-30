"""The manifest's ``version_source`` field is validated twice (#3758).

The generator rejects a declaration before it reaches ``manifest.json``, and
the runtime refuses one it cannot apply rather than falling back to running
``--version``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

from lintro.tools.core.manifest_models import ManifestError
from lintro.tools.core.npm_package_version import VERSION_SOURCES
from lintro.tools.core.tool_registry import ManifestRegistry
from lintro_build.versions.errors import GenerationError
from lintro_build.versions.version_source import (
    VERSION_SOURCES as GENERATOR_VERSION_SOURCES,
)
from lintro_build.versions.version_source import validate_version_sources

REPO_ROOT = Path(__file__).resolve().parents[4]


def _entry(**overrides: Any) -> dict[str, Any]:
    """Build a manifest entry that declares a package.json version source.

    Args:
        **overrides: Keys to replace.

    Returns:
        The entry.
    """
    entry: dict[str, Any] = {
        "name": "vue_tsc",
        "version": "3.4.1",
        "install": {"type": "npm", "package": "vue-tsc", "bin": "vue-tsc"},
        "version_command": ["vue-tsc"],
        "version_source": "npm-package-json",
    }
    entry.update(overrides)
    return entry


def test_generator_and_runtime_accept_the_same_sources() -> None:
    """The stdlib-only generator repeats the runtime's accepted values."""
    assert_that(set(GENERATOR_VERSION_SOURCES)).is_equal_to(set(VERSION_SOURCES))


def test_shipped_manifest_source_is_valid() -> None:
    """``manifest.src.json`` passes the generator's check."""
    data = json.loads(
        (REPO_ROOT / "lintro" / "tools" / "manifest.src.json").read_text(
            encoding="utf-8",
        ),
    )

    validate_version_sources(data)

    declared = [tool["name"] for tool in data["tools"] if "version_source" in tool]
    assert_that(declared).is_equal_to(["markdownlint", "vue_tsc"])


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"version_source": "stdout"}, "must be one of"),
        ({"install": {"type": "binary"}}, "needs an npm install"),
        ({"version_command": ["vue-tsc", "--version"]}, "only the executable"),
    ],
    ids=["unknown-source", "not-npm", "asks-for-version"],
)
def test_generator_rejects_inapplicable_declarations(
    overrides: dict[str, Any],
    message: str,
) -> None:
    """A declaration the runtime could not apply fails generation."""
    data = {"tools": [_entry(**overrides)]}

    assert_that(validate_version_sources).raises(GenerationError).when_called_with(
        data,
    ).contains(message)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"version_source": "stdout"}, "must be one of"),
        ({"install": {"type": "binary"}}, "needs an npm install"),
    ],
    ids=["unknown-source", "not-npm"],
)
def test_registry_refuses_inapplicable_declarations(
    overrides: dict[str, Any],
    message: str,
) -> None:
    """The runtime fails the load instead of running ``--version``."""
    assert_that(ManifestRegistry._parse_tool_entry).raises(
        ManifestError,
    ).when_called_with(_entry(**overrides), 2).contains(message)


def test_registry_reads_the_declared_source() -> None:
    """A valid declaration reaches the manifest entry."""
    tool = ManifestRegistry._parse_tool_entry(_entry(), 2)

    assert_that(tool).is_not_none()
    assert_that(tool.version_source if tool else None).is_equal_to(
        "npm-package-json",
    )


@pytest.mark.parametrize(
    "source",
    [["npm-package-json"], {"type": "npm-package-json"}, 1],
    ids=["list", "object", "number"],
)
def test_non_string_source_fails_generation_and_load(source: object) -> None:
    """An unhashable or non-string value is a manifest error, not a crash."""
    entry = _entry(version_source=source)

    assert_that(validate_version_sources).raises(GenerationError).when_called_with(
        {"tools": [entry]},
    ).contains("must be one of")
    assert_that(ManifestRegistry._parse_tool_entry).raises(
        ManifestError,
    ).when_called_with(entry, 2).contains("must be one of")
