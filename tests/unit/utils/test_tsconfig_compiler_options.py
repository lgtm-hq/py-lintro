"""Unit tests for effective ``compilerOptions`` across ``extends`` (#1185)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

from lintro.utils.tsconfig import parse_tsconfig, resolve_extends_chain
from tests.unit.utils.tsconfig_helpers import write_tsconfig


@pytest.mark.parametrize(
    ("parents", "child", "expected"),
    [
        ({}, {"compilerOptions": {"checkJs": True}}, {"checkJs": True}),
        (
            {"base.json": {"compilerOptions": {"checkJs": True}}},
            {"extends": "./base.json"},
            {"checkJs": True},
        ),
        (
            {"base.json": {"compilerOptions": {"checkJs": True, "strict": True}}},
            {"extends": "./base.json", "compilerOptions": {"checkJs": False}},
            {"checkJs": False, "strict": True},
        ),
        (
            {
                "base1.json": {"compilerOptions": {"checkJs": False, "strict": True}},
                "base2.json": {"compilerOptions": {"checkJs": True}},
            },
            {"extends": ["./base1.json", "./base2.json"]},
            {"checkJs": True, "strict": True},
        ),
        (
            {
                "base1.json": {"compilerOptions": {"checkJs": True}},
                "base2.json": {"compilerOptions": {"checkJs": False}},
            },
            {"extends": ["./base1.json", "./base2.json"]},
            {"checkJs": False},
        ),
        (
            {
                "grand.json": {"compilerOptions": {"checkJs": True}},
                "base.json": {"extends": "./grand.json"},
            },
            {"extends": "./base.json"},
            {"checkJs": True},
        ),
    ],
    ids=[
        "local",
        "inherited",
        "child-overrides-parent",
        "array-later-enables",
        "array-later-disables",
        "two-levels",
    ],
)
def test_resolve_extends_chain_merges_compiler_options(
    tmp_path: Path,
    parents: dict[str, dict[str, Any]],
    child: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    """Compiler options merge per key; children and later parents win.

    Args:
        tmp_path: Pytest temporary directory.
        parents: Extended configs to write, keyed by file name.
        child: Content of the tsconfig under test.
        expected: Effective ``compilerOptions`` after resolution.
    """
    for name, content in parents.items():
        write_tsconfig(tmp_path / name, content)
    path = write_tsconfig(tmp_path / "tsconfig.json", child)

    info = resolve_extends_chain(path)

    assert_that(info.compiler_options).is_equal_to(expected)
    assert_that(info.unresolved_extends).is_false()


@pytest.mark.parametrize(
    "extends",
    [
        "@example/missing-config/tsconfig.json",
        ["./base.json", "./missing.json"],
        "./base-with-missing-parent.json",
    ],
    ids=["package", "array-entry", "nested"],
)
def test_resolve_extends_chain_flags_unresolved_extends(
    tmp_path: Path,
    extends: str | list[str],
) -> None:
    """Any unresolvable ``extends`` target in the chain is flagged.

    Args:
        tmp_path: Pytest temporary directory.
        extends: ``extends`` value whose chain holds a missing target.
    """
    write_tsconfig(tmp_path / "base.json", {"compilerOptions": {"strict": True}})
    write_tsconfig(
        tmp_path / "base-with-missing-parent.json",
        {"extends": "./missing.json"},
    )
    path = write_tsconfig(tmp_path / "tsconfig.json", {"extends": extends})

    assert_that(resolve_extends_chain(path).unresolved_extends).is_true()


def test_parse_tsconfig_reads_only_local_compiler_options(tmp_path: Path) -> None:
    """``parse_tsconfig`` keeps the file's own options and ignores ``extends``.

    Args:
        tmp_path: Pytest temporary directory.
    """
    write_tsconfig(tmp_path / "base.json", {"compilerOptions": {"checkJs": True}})
    path = write_tsconfig(
        tmp_path / "tsconfig.json",
        {"extends": "./base.json", "compilerOptions": {"strict": True}},
    )

    assert_that(parse_tsconfig(path).compiler_options).is_equal_to({"strict": True})


@pytest.mark.parametrize(
    ("extends", "child_options", "settled"),
    [
        ("missing-config/base", {"checkJs": False}, {"checkJs"}),
        (["./base.json", "missing-config/base"], {}, set()),
        (
            ["missing-config/base", "./base.json"],
            {"noEmit": True},
            {"noEmit", "strict"},
        ),
        ("./base-with-missing-parent.json", {}, {"allowJs"}),
    ],
    ids=["child-sets", "after-resolved-sibling", "later-sibling", "nested"],
)
def test_resolve_extends_chain_settles_options_set_after_unresolved_targets(
    tmp_path: Path,
    extends: str | list[str],
    child_options: dict[str, Any],
    settled: set[str],
) -> None:
    """Options set after every unresolved target cannot be overridden by one.

    Args:
        tmp_path: Pytest temporary directory.
        extends: ``extends`` value whose chain holds a missing target.
        child_options: The child's own ``compilerOptions``.
        settled: Keys expected in ``settled_options``.
    """
    write_tsconfig(tmp_path / "base.json", {"compilerOptions": {"strict": True}})
    write_tsconfig(
        tmp_path / "base-with-missing-parent.json",
        {"extends": "missing-config/base", "compilerOptions": {"allowJs": True}},
    )
    path = write_tsconfig(
        tmp_path / "tsconfig.json",
        {"extends": extends, "compilerOptions": child_options},
    )

    info = resolve_extends_chain(path)

    assert_that(info.unresolved_extends).is_true()
    assert_that(set(info.settled_options)).is_equal_to(settled)
