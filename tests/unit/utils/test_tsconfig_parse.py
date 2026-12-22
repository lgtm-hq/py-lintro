"""Unit tests for parse_tsconfig."""

from __future__ import annotations

from pathlib import Path

from assertpy import assert_that

from lintro.utils.tsconfig import (
    parse_tsconfig,
    resolve_extends_chain,
)
from tests.unit.utils.tsconfig_helpers import write_tsconfig


def test_parse_basic_tsconfig(tmp_path: Path) -> None:
    """Parse a tsconfig with include, exclude, and compilerOptions."""
    tsconfig = write_tsconfig(
        tmp_path / "tsconfig.json",
        {
            "compilerOptions": {"strict": True, "composite": True},
            "include": ["src/**/*.ts"],
            "exclude": ["node_modules"],
            "files": ["globals.d.ts"],
        },
    )
    info = parse_tsconfig(tsconfig)
    assert_that(info.include_patterns).is_equal_to(["src/**/*.ts"])
    assert_that(info.exclude_patterns).is_equal_to(["node_modules"])
    assert_that(info.files_list).is_equal_to(["globals.d.ts"])
    assert_that(info.is_composite).is_true()
    assert_that(info.project_dir).is_equal_to(tmp_path.resolve())


def test_parse_tsconfig_no_optional_fields(tmp_path: Path) -> None:
    """Parse a tsconfig with only compilerOptions."""
    tsconfig = write_tsconfig(
        tmp_path / "tsconfig.json",
        {"compilerOptions": {"strict": True}},
    )
    info = parse_tsconfig(tsconfig)
    assert_that(info.include_patterns).is_none()
    assert_that(info.exclude_patterns).is_none()
    assert_that(info.files_list).is_none()
    assert_that(info.references).is_empty()
    assert_that(info.is_composite).is_false()


def test_parse_tsconfig_with_jsonc_comments(tmp_path: Path) -> None:
    """Parse a tsconfig that uses JSONC comments and trailing commas."""
    tsconfig_path = tmp_path / "tsconfig.json"
    tsconfig_path.write_text(
        '{\n  // This is a comment\n  "include": ["src/**/*.ts"],\n'
        '  "compilerOptions": {\n    "strict": true,\n  },\n}\n',
        encoding="utf-8",
    )
    info = parse_tsconfig(tsconfig_path)
    assert_that(info.include_patterns).is_equal_to(["src/**/*.ts"])


def test_parse_tsconfig_with_references(tmp_path: Path) -> None:
    """Parse a tsconfig with project references."""
    write_tsconfig(
        tmp_path / "packages" / "api" / "tsconfig.json",
        {"compilerOptions": {"strict": True}},
    )
    write_tsconfig(
        tmp_path / "packages" / "web" / "tsconfig.json",
        {"compilerOptions": {"strict": True}},
    )
    tsconfig = write_tsconfig(
        tmp_path / "tsconfig.json",
        {
            "references": [
                {"path": "./packages/api"},
                {"path": "./packages/web"},
            ],
        },
    )
    info = parse_tsconfig(tsconfig)
    expected_refs = {
        (tmp_path / "packages" / "api" / "tsconfig.json").resolve(),
        (tmp_path / "packages" / "web" / "tsconfig.json").resolve(),
    }
    assert_that(info.references).is_length(2)
    assert_that({Path(r).resolve() for r in info.references}).is_equal_to(
        expected_refs,
    )


def test_parse_tsconfig_malformed_file(tmp_path: Path) -> None:
    """Return empty info for a malformed tsconfig."""
    tsconfig_path = tmp_path / "tsconfig.json"
    tsconfig_path.write_text("not valid json", encoding="utf-8")
    info = parse_tsconfig(tsconfig_path)
    assert_that(info.include_patterns).is_none()
    assert_that(info.raw_config).is_empty()


def test_parse_tsconfig_non_dict_content(tmp_path: Path) -> None:
    """Return empty info when tsconfig content is not a dict."""
    tsconfig_path = tmp_path / "tsconfig.json"
    tsconfig_path.write_text('["not", "a", "dict"]', encoding="utf-8")
    info = parse_tsconfig(tsconfig_path)
    assert_that(info.include_patterns).is_none()


def test_parse_tsconfig_with_utf8_bom(tmp_path: Path) -> None:
    """A UTF-8 byte order mark does not stop the options being read."""
    tsconfig_path = tmp_path / "tsconfig.json"
    tsconfig_path.write_bytes(
        b'\xef\xbb\xbf{"compilerOptions": {"incremental": true}}',
    )
    info = parse_tsconfig(tsconfig_path)
    assert_that(info.compiler_options).is_equal_to({"incremental": True})


def test_parse_tsconfig_keeps_symlink_source_path(tmp_path: Path) -> None:
    """A symlinked tsconfig records the link path as well as its target."""
    target = write_tsconfig(tmp_path / "settings" / "common.json", {})
    link = tmp_path / "tsconfig.json"
    link.symlink_to(Path("settings") / "common.json")
    info = resolve_extends_chain(link)
    assert_that(info.path).is_equal_to(target.resolve())
    assert_that(info.source_path).is_equal_to(link.absolute())
    assert_that(info.project_dir).is_equal_to(tmp_path.absolute())
    assert_that(info.config_path).is_equal_to(link.absolute())


def test_symlinked_tsconfig_extends_from_the_link_directory(tmp_path: Path) -> None:
    """A relative ``extends`` in a symlinked tsconfig resolves from the link.

    tsc reads ``./base.json`` beside ``tsconfig.json``, not beside the file
    the link points to, so the root base's options are the effective ones.

    Args:
        tmp_path: Pytest temporary directory.
    """
    write_tsconfig(
        tmp_path / "settings" / "common.json",
        {"extends": "./base.json", "compilerOptions": {"noEmit": True}},
    )
    write_tsconfig(tmp_path / "settings" / "base.json", {})
    write_tsconfig(
        tmp_path / "base.json",
        {"compilerOptions": {"incremental": True}},
    )
    link = tmp_path / "tsconfig.json"
    link.symlink_to(Path("settings") / "common.json")

    info = resolve_extends_chain(link)

    assert_that(info.compiler_options).is_equal_to(
        {"incremental": True, "noEmit": True},
    )


def test_symlinked_parent_extends_from_its_link_directory(tmp_path: Path) -> None:
    """A symlinked ``extends`` parent keeps the link's directory for its own.

    Args:
        tmp_path: Pytest temporary directory.
    """
    write_tsconfig(tmp_path / "shared" / "base.json", {"extends": "./root.json"})
    write_tsconfig(tmp_path / "shared" / "root.json", {})
    write_tsconfig(
        tmp_path / "config" / "root.json",
        {"compilerOptions": {"composite": True}},
    )
    (tmp_path / "config" / "base.json").symlink_to(
        Path("..") / "shared" / "base.json",
    )
    child = write_tsconfig(
        tmp_path / "tsconfig.json",
        {"extends": "./config/base.json"},
    )

    info = resolve_extends_chain(child)

    assert_that(info.compiler_options).is_equal_to({"composite": True})


def test_symlink_extends_cycle_terminates(tmp_path: Path) -> None:
    """A cycle through symlinked configs stops at the first repeated file.

    Args:
        tmp_path: Pytest temporary directory.
    """
    write_tsconfig(
        tmp_path / "settings" / "common.json",
        {"extends": "./tsconfig.json", "compilerOptions": {"noEmit": True}},
    )
    link = tmp_path / "tsconfig.json"
    link.symlink_to(Path("settings") / "common.json")

    info = resolve_extends_chain(link)

    assert_that(info.compiler_options).is_equal_to({"noEmit": True})
