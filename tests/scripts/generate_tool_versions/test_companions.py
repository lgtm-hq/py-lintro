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
        expected_lists=1,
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


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (
            '["@commitlint/config-conventional"]',
            '[\n          "@commitlint/config-conventional"\n        ]',
        ),
        ('"companions": [', '"companions" :\n  ['),
    ],
    ids=["wrapped-list", "spaced-colon"],
)
def test_render_companions_reads_a_reformatted_list(
    gen: ModuleType,
    old: str,
    new: str,
) -> None:
    """A list a formatter wrapped or spaced differently renders the same way.

    Args:
        gen: Imported generator module.
        old: Source fragment to replace.
        new: Reformatted fragment.
    """
    rendered = gen.render_companions(
        _SRC.replace(old, new),
        {"@commitlint/config-conventional": "4.5.6"},
        expected_lists=1,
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
        expected_lists=1,
    ).contains("no resolved version")


def test_render_companions_fails_when_a_list_is_not_matched(gen: ModuleType) -> None:
    r"""A companions list the pattern misses stops the build, not the load.

    ``"compan\\u0069ons"`` is the same key to a JSON parser, so the tool
    declares companions, but the text pattern cannot see it and would leave
    bare names behind.

    Args:
        gen: Imported generator module.
    """
    hidden = _SRC.replace('"companions"', '"compan\\u0069ons"')
    data = json.loads(hidden)

    assert_that(gen.count_companion_lists(data)).is_equal_to(1)
    assert_that(gen.render_companions).raises(gen.GenerationError).when_called_with(
        hidden,
        {"@commitlint/config-conventional": "4.5.6"},
        expected_lists=gen.count_companion_lists(data),
    ).contains("rendered 0 companions list(s) but 1 tool(s)")


def test_render_companions_fails_when_a_rendered_entry_is_not_an_object(
    gen: ModuleType,
) -> None:
    """Every tool's companions must parse as objects once rendered.

    A stray ``"companions"`` list outside any tool makes the match count
    agree with the declaring tools while one tool's list, under a key the
    pattern cannot see, keeps its bare names. The parsed-output check
    catches what the count cannot.

    Args:
        gen: Imported generator module.
    """
    other = (
        '    {"name": "other", "install": {"type": "npm", "package": "other", '
        '"compan\\u0069ons": ["@commitlint/config-conventional"]}}\n'
    )
    text = _SRC.replace("    }\n  ]\n}", "    },\n" + other + "  ],\n").replace(
        "  ],\n",
        '  ],\n  "extra": {"companions": ["@commitlint/config-conventional"]}\n}',
    )

    assert_that(gen.count_companion_lists(json.loads(text))).is_equal_to(2)
    assert_that(gen.render_companions).raises(gen.GenerationError).when_called_with(
        text,
        {"@commitlint/config-conventional": "4.5.6"},
        expected_lists=2,
    ).contains("'other'")
