"""Unit ownership for a project check that ran over part of its project (#3366)."""

from __future__ import annotations

from pathlib import Path

from assertpy import assert_that

from lintro.models.core.unit_coverage import unit_coverage, unit_coverage_of


def _package(root: Path) -> Path:
    """Create a Cargo package with one source file.

    Args:
        root: Package directory.

    Returns:
        The package's ``src/lib.rs``.
    """
    (root / "src").mkdir(parents=True)
    (root / "Cargo.toml").write_text(f'[package]\nname = "{root.name}"\n')
    source = root / "src" / "lib.rs"
    source.write_text("")
    return source


def test_a_member_nested_in_a_covered_root_package_is_not_covered(
    tmp_path: Path,
) -> None:
    """A file belongs to its nearest package, not to every package above it.

    Args:
        tmp_path: Workspace root that is also a package.
    """
    root_source = _package(tmp_path)
    member_source = _package(tmp_path / "crates" / "member")

    coverage = unit_coverage_of("Cargo.toml", [str(root_source)])

    assert_that(coverage.covers(str(root_source))).is_true()
    assert_that(coverage.covers(str(tmp_path / "build.rs"))).is_true()
    assert_that(coverage.covers(str(member_source))).is_false()


def test_a_path_no_unit_owns_is_not_covered(tmp_path: Path) -> None:
    """Without a marker above it a path cannot be attributed, so it is kept.

    Args:
        tmp_path: Directory holding one Go module and a loose file.
    """
    module = tmp_path / "module"
    module.mkdir()
    (module / "go.mod").write_text("module example.com/module\n")
    coverage = unit_coverage("go.mod", [module])

    assert_that(coverage.covers(str(module / "pkg" / "main.go"))).is_true()
    assert_that(coverage.covers(str(tmp_path / "loose.go"))).is_false()
    assert_that(coverage.roots).is_equal_to(frozenset({str(module.resolve())}))
