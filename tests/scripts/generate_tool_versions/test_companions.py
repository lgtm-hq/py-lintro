"""Tests for ``lintro_build.versions.companions`` (#3621)."""

from __future__ import annotations

import json
from types import ModuleType
from typing import Any

import pytest
from assertpy import assert_that

_SRC = (
    "{\n"
    '  "tools": [\n'
    "    {\n"
    '      "name": "commitlint",\n'
    '      "install": {\n'
    '        "type": "npm",\n'
    '        "package": "@commitlint/cli",\n'
    '        "companions": ["@commitlint/config-conventional"]\n'
    "      }\n"
    "    }\n"
    "  ]\n"
    "}\n"
)

_NPM = {"@commitlint/cli": "1.2.3", "@commitlint/config-conventional": "4.5.6"}


def test_companion_versions_come_from_the_npm_pins(gen: ModuleType) -> None:
    """Each companion resolves to its package.json pin.

    Args:
        gen: Imported generator module.
    """
    versions = gen.build_companion_versions(json.loads(_SRC), _NPM)

    assert_that(versions).is_equal_to({"@commitlint/config-conventional": "4.5.6"})


def test_render_companions_writes_pinned_objects(gen: ModuleType) -> None:
    """The names list becomes package/version objects; other bytes stay.

    Args:
        gen: Imported generator module.
    """
    rendered = gen.render_companions(
        _SRC,
        {"@commitlint/config-conventional": "4.5.6"},
    )

    assert_that(rendered).is_equal_to(
        _SRC.replace(
            '["@commitlint/config-conventional"]',
            '[{"package": "@commitlint/config-conventional", "version": "4.5.6"}]',
        ),
    )
    assert_that(
        json.loads(rendered)["tools"][0]["install"]["companions"],
    ).is_equal_to(
        [{"package": "@commitlint/config-conventional", "version": "4.5.6"}],
    )


def test_render_companions_reads_a_wrapped_list(gen: ModuleType) -> None:
    """A list a formatter wrapped over several lines renders the same way.

    Args:
        gen: Imported generator module.
    """
    wrapped = _SRC.replace(
        '["@commitlint/config-conventional"]',
        '[\n          "@commitlint/config-conventional"\n        ]',
    )

    rendered = gen.render_companions(
        wrapped,
        {"@commitlint/config-conventional": "4.5.6"},
    )

    assert_that(json.loads(rendered)["tools"][0]["install"]["companions"]).is_equal_to(
        [{"package": "@commitlint/config-conventional", "version": "4.5.6"}],
    )


@pytest.mark.parametrize(
    ("install", "message"),
    [
        (
            {
                "type": "npm",
                "package": "@commitlint/cli",
                "companions": [{"package": "x", "version": "1.0.0"}],
            },
            "list of npm package names",
        ),
        (
            {"type": "npm", "package": "@commitlint/cli", "companions": ["left-pad"]},
            "not an npm seed",
        ),
        (
            {"type": "pip", "package": "ruff", "companions": ["left-pad"]},
            "companions are npm-only",
        ),
    ],
    ids=["hand-written-version", "not-a-seed", "not-npm"],
)
def test_build_companion_versions_rejects_bad_sources(
    gen: ModuleType,
    install: dict[str, Any],
    message: str,
) -> None:
    """A hand-written version, unknown package or non-npm tool is an error.

    Args:
        gen: Imported generator module.
        install: The install block under test.
        message: Expected fragment of the error.
    """
    data = {"tools": [{"name": "tool", "install": install}]}

    assert_that(gen.build_companion_versions).raises(
        gen.GenerationError,
    ).when_called_with(data, _NPM).contains(message)


def test_render_companions_rejects_an_unresolved_package(gen: ModuleType) -> None:
    """A companions list outside a validated install block is not left raw.

    Args:
        gen: Imported generator module.
    """
    assert_that(gen.render_companions).raises(gen.GenerationError).when_called_with(
        _SRC,
        {},
    ).contains("no resolved version")
