"""The Linux npm platform packages must declare glibc as their libc."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from assertpy import assert_that

_NPM_DIR = Path(__file__).resolve().parents[2] / "npm"


@pytest.mark.parametrize("platform", ["linux-x64", "linux-arm64"])
def test_linux_packages_declare_glibc(platform: str) -> None:
    """Npm must skip the glibc binary on musl systems such as Alpine.

    Args:
        platform: Linux platform package directory under ``npm/``.
    """
    manifest = json.loads(
        (_NPM_DIR / platform / "package.json").read_text(encoding="utf-8"),
    )
    assert_that(manifest["libc"]).is_equal_to(["glibc"])


def test_macos_package_has_no_libc_field() -> None:
    """The libc field is Linux-only; macOS must not carry it."""
    manifest = json.loads(
        (_NPM_DIR / "darwin-arm64" / "package.json").read_text(encoding="utf-8"),
    )
    assert_that(manifest).does_not_contain_key("libc")
