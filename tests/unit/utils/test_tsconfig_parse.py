"""Unit tests for parse_tsconfig."""

from __future__ import annotations

from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.utils.tsconfig import (
    may_hide_build_info,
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
    assert_that(info.unreadable).is_false()
    assert_that(may_hide_build_info(info)).is_false()


@pytest.mark.parametrize(
    "content",
    [b"not valid json", b'["not", "a", "dict"]', b"\xff\xfe{}"],
    ids=["malformed", "non-dict", "not-utf8"],
)
def test_unreadable_tsconfig_may_hide_build_info(
    tmp_path: Path,
    content: bytes,
) -> None:
    """A tsconfig lintro cannot read is treated as possibly writing build info.

    Args:
        tmp_path: Pytest temporary directory.
        content: Raw bytes of the tsconfig.
    """
    tsconfig_path = tmp_path / "tsconfig.json"
    tsconfig_path.write_bytes(content)
    info = parse_tsconfig(tsconfig_path)
    assert_that(info.unreadable).is_true()
    assert_that(may_hide_build_info(info)).is_true()


def test_unreadable_extends_parent_may_hide_build_info(tmp_path: Path) -> None:
    """An unreadable ``extends`` parent makes the whole chain uncertain."""
    (tmp_path / "base.json").write_text("not valid json", encoding="utf-8")
    child = write_tsconfig(
        tmp_path / "tsconfig.json",
        {"extends": "./base.json", "compilerOptions": {"noEmit": True}},
    )
    info = resolve_extends_chain(child)
    assert_that(info.unreadable).is_true()
    assert_that(may_hide_build_info(info)).is_true()


def test_parse_tsconfig_keeps_symlink_source_path(tmp_path: Path) -> None:
    """A symlinked tsconfig records the link path as well as its target."""
    target = write_tsconfig(tmp_path / "settings" / "common.json", {})
    link = tmp_path / "tsconfig.json"
    link.symlink_to(Path("settings") / "common.json")
    info = resolve_extends_chain(link)
    assert_that(info.path).is_equal_to(target.resolve())
    assert_that(info.source_path).is_equal_to(link.absolute())
