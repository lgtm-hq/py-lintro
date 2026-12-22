"""Unit tests for resolve_extends_chain."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

from lintro.utils.tsconfig import resolve_extends_chain
from tests.unit.utils.tsconfig_helpers import write_tsconfig


def test_resolve_single_level_extends(tmp_path: Path) -> None:
    """Child inherits include from parent via extends."""
    write_tsconfig(
        tmp_path / "tsconfig.base.json",
        {"include": ["src/**/*.ts"], "exclude": ["dist"]},
    )
    write_tsconfig(
        tmp_path / "tsconfig.json",
        {"extends": "./tsconfig.base.json", "compilerOptions": {"strict": True}},
    )
    info = resolve_extends_chain(tmp_path / "tsconfig.json")
    assert_that(info.include_patterns).is_equal_to(["src/**/*.ts"])
    assert_that(info.exclude_patterns).is_equal_to(["dist"])


def test_resolve_child_overrides_parent(tmp_path: Path) -> None:
    """Child's include overrides parent's include."""
    write_tsconfig(
        tmp_path / "tsconfig.base.json",
        {"include": ["src/**/*.ts"]},
    )
    write_tsconfig(
        tmp_path / "tsconfig.json",
        {"extends": "./tsconfig.base.json", "include": ["lib/**/*.ts"]},
    )
    info = resolve_extends_chain(tmp_path / "tsconfig.json")
    assert_that(info.include_patterns).is_equal_to(["lib/**/*.ts"])


def test_resolve_multi_level_extends(tmp_path: Path) -> None:
    """Three-level chain: grandparent → parent → child."""
    write_tsconfig(
        tmp_path / "tsconfig.grandparent.json",
        {"include": ["src/**/*.ts"], "exclude": ["test"]},
    )
    write_tsconfig(
        tmp_path / "tsconfig.base.json",
        {"extends": "./tsconfig.grandparent.json", "exclude": ["dist"]},
    )
    write_tsconfig(
        tmp_path / "tsconfig.json",
        {"extends": "./tsconfig.base.json"},
    )
    info = resolve_extends_chain(tmp_path / "tsconfig.json")
    # include from grandparent (not overridden)
    assert_that(info.include_patterns).is_equal_to(["src/**/*.ts"])
    # exclude from parent (overrides grandparent)
    assert_that(info.exclude_patterns).is_equal_to(["dist"])


def test_resolve_circular_extends(tmp_path: Path) -> None:
    """Circular extends does not infinite loop."""
    write_tsconfig(
        tmp_path / "a.json",
        {"extends": "./b.json", "include": ["src/**/*.ts"]},
    )
    write_tsconfig(
        tmp_path / "b.json",
        {"extends": "./a.json"},
    )
    # Should not hang — cycle detection kicks in
    info = resolve_extends_chain(tmp_path / "a.json")
    assert_that(info.include_patterns).is_equal_to(["src/**/*.ts"])


def test_resolve_missing_extends_target(tmp_path: Path) -> None:
    """Missing extends target is skipped for field merge but flagged.

    Args:
        tmp_path: Pytest temporary directory.
    """
    write_tsconfig(
        tmp_path / "tsconfig.json",
        {"extends": "./nonexistent.json", "include": ["src/**/*.ts"]},
    )
    info = resolve_extends_chain(tmp_path / "tsconfig.json")
    assert_that(info.include_patterns).is_equal_to(["src/**/*.ts"])
    assert_that(info.unresolved_extends).is_true()


def test_resolve_array_extends_ts5(tmp_path: Path) -> None:
    """TS 5.0+ array extends merges in order, child overrides all."""
    write_tsconfig(
        tmp_path / "base1.json",
        {"include": ["a/**/*.ts"]},
    )
    write_tsconfig(
        tmp_path / "base2.json",
        {"include": ["b/**/*.ts"]},
    )
    write_tsconfig(
        tmp_path / "tsconfig.json",
        {"extends": ["./base1.json", "./base2.json"]},
    )
    info = resolve_extends_chain(tmp_path / "tsconfig.json")
    # base2 overrides base1; child has no include so inherits from base2
    assert_that(info.include_patterns).is_equal_to(["b/**/*.ts"])


def test_resolve_dotted_relative_extends_basename(tmp_path: Path) -> None:
    """``./tsconfig.base`` resolves to ``tsconfig.base.json``, not the child.

    Args:
        tmp_path: Pytest temporary directory.
    """
    write_tsconfig(
        tmp_path / "tsconfig.base.json",
        {"compilerOptions": {"checkJs": True}},
    )
    write_tsconfig(tmp_path / "tsconfig.json", {"extends": "./tsconfig.base"})

    info = resolve_extends_chain(tmp_path / "tsconfig.json")

    assert_that(info.compiler_options).is_equal_to({"checkJs": True})
    assert_that(info.unresolved_extends).is_false()


def test_resolve_dotted_package_extends_subpath(tmp_path: Path) -> None:
    """``pkg/tsconfig.strict`` resolves to ``tsconfig.strict.json``.

    Args:
        tmp_path: Pytest temporary directory.
    """
    package = tmp_path / "node_modules" / "@example" / "tsconfig"
    write_tsconfig(package / "tsconfig.json", {"compilerOptions": {"strict": False}})
    write_tsconfig(
        package / "tsconfig.strict.json",
        {"compilerOptions": {"strict": True}},
    )
    write_tsconfig(
        tmp_path / "tsconfig.json",
        {"extends": "@example/tsconfig/tsconfig.strict"},
    )

    info = resolve_extends_chain(tmp_path / "tsconfig.json")

    assert_that(info.compiler_options).is_equal_to({"strict": True})


def test_resolve_dotted_package_json_tsconfig_field(tmp_path: Path) -> None:
    """A package's ``tsconfig`` field naming ``tsconfig.base`` gains ``.json``.

    Args:
        tmp_path: Pytest temporary directory.
    """
    package = tmp_path / "node_modules" / "example-config"
    write_tsconfig(package / "package.json", {"tsconfig": "tsconfig.base"})
    write_tsconfig(package / "tsconfig.json", {"compilerOptions": {"strict": False}})
    write_tsconfig(
        package / "tsconfig.base.json",
        {"compilerOptions": {"strict": True}},
    )
    write_tsconfig(tmp_path / "tsconfig.json", {"extends": "example-config"})

    info = resolve_extends_chain(tmp_path / "tsconfig.json")

    assert_that(info.compiler_options).is_equal_to({"strict": True})


@pytest.mark.parametrize(
    "exports",
    [
        {"./base": "./settings.json"},
        {"./base": {"default": "./settings.json", "node": "./base.json"}},
    ],
    ids=["string-target", "default-first"],
)
def test_package_exports_resolve_to_their_target(
    tmp_path: Path,
    exports: dict[str, Any],
) -> None:
    """A deterministic ``exports`` target is followed, not the physical file.

    tsc follows ``exports`` to ``settings.json``, so the ``base.json`` at the
    specifier's path is not what tsc reads. Taking it would hide inherited
    options such as ``incremental``. The package stays marked as one, so
    the build-info guard still applies.

    Args:
        tmp_path: Pytest temporary directory.
        exports: The package's ``exports`` map.
    """
    package = tmp_path / "node_modules" / "my-config"
    write_tsconfig(package / "package.json", {"name": "my-config", "exports": exports})
    write_tsconfig(
        package / "settings.json",
        {"compilerOptions": {"checkJs": True}, "include": ["src/**/*.ts"]},
    )
    write_tsconfig(package / "base.json", {"compilerOptions": {}})
    write_tsconfig(tmp_path / "tsconfig.json", {"extends": "my-config/base"})

    info = resolve_extends_chain(tmp_path / "tsconfig.json")

    assert_that(info.unresolved_extends).is_false()
    assert_that(info.package_extends).is_true()
    assert_that(info.compiler_options).is_equal_to({"checkJs": True})
    assert_that(info.include_patterns).is_equal_to(["src/**/*.ts"])


@pytest.mark.parametrize(
    ("extends", "exports"),
    [
        ("my-config", "./base.json"),
        ("my-config", {"default": "./base.json"}),
    ],
    ids=["string", "conditions"],
)
def test_package_root_export_resolves(
    tmp_path: Path,
    extends: str,
    exports: object,
) -> None:
    """An ``exports`` value without subpath keys exports the package root.

    Args:
        tmp_path: Pytest temporary directory.
        extends: The bare package specifier.
        exports: The package's ``exports`` value.
    """
    package = tmp_path / "node_modules" / "my-config"
    write_tsconfig(package / "package.json", {"exports": exports})
    write_tsconfig(package / "base.json", {"compilerOptions": {"strict": True}})
    write_tsconfig(tmp_path / "tsconfig.json", {"extends": extends})

    info = resolve_extends_chain(tmp_path / "tsconfig.json")

    assert_that(info.unresolved_extends).is_false()
    assert_that(info.compiler_options).is_equal_to({"strict": True})


@pytest.mark.parametrize(
    "exports",
    [
        {"./base": {"types": "./base.json", "node": "./base.json"}},
        {"./base": ["./base.json"]},
        {"./other": "./base.json"},
        {"./base": "./missing.json"},
        {"./base": "../outside.json"},
        {"./base": "./base.json", "default": "./base.json"},
        ["./base.json"],
    ],
    ids=[
        "conditional",
        "fallback-array",
        "not-exported",
        "missing-target",
        "outside-package",
        "mixed-keys",
        "array-map",
    ],
)
def test_ambiguous_package_exports_stay_unresolved(
    tmp_path: Path,
    exports: object,
) -> None:
    """An ``exports`` map lintro cannot follow exactly leaves ``extends`` open.

    The physical ``base.json`` at the specifier's path is never used in its
    place, because tsc may read a different file.

    Args:
        tmp_path: Pytest temporary directory.
        exports: The package's ``exports`` value.
    """
    package = tmp_path / "node_modules" / "my-config"
    write_tsconfig(package / "package.json", {"exports": exports})
    write_tsconfig(package / "base.json", {"compilerOptions": {"strict": True}})
    write_tsconfig(tmp_path / "node_modules" / "outside.json", {})
    write_tsconfig(tmp_path / "tsconfig.json", {"extends": "my-config/base"})

    info = resolve_extends_chain(tmp_path / "tsconfig.json")

    assert_that(info.unresolved_extends).is_true()
    assert_that(info.compiler_options).is_empty()


def test_scoped_package_with_exports_is_unresolved(tmp_path: Path) -> None:
    """A scoped package's ``exports`` also leaves its ``extends`` unresolved.

    Args:
        tmp_path: Pytest temporary directory.
    """
    package = tmp_path / "node_modules" / "@example" / "config"
    write_tsconfig(package / "package.json", {"exports": {"./*": "./dist/*"}})
    write_tsconfig(package / "tsconfig.json", {"compilerOptions": {}})
    write_tsconfig(
        tmp_path / "tsconfig.json",
        {"extends": "@example/config/tsconfig.json"},
    )

    info = resolve_extends_chain(tmp_path / "tsconfig.json")

    assert_that(info.unresolved_extends).is_true()


def test_relative_extends_is_not_a_package_extends(tmp_path: Path) -> None:
    """A relative ``extends`` chain is resolved and not marked as a package.

    Args:
        tmp_path: Pytest temporary directory.
    """
    write_tsconfig(tmp_path / "base.json", {"compilerOptions": {"strict": True}})
    write_tsconfig(tmp_path / "tsconfig.json", {"extends": "./base.json"})

    info = resolve_extends_chain(tmp_path / "tsconfig.json")

    assert_that(info.unresolved_extends).is_false()
    assert_that(info.package_extends).is_false()
