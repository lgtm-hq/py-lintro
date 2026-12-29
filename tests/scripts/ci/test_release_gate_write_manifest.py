# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
"""Tests for the release gate's manifest writer (#2562)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "ci" / "release-gate" / "write_manifest.py"

FULL = "sha256:" + "a" * 64
BASE = "sha256:" + "b" * 64
AI = "sha256:" + "c" * 64


def _load_module() -> Any:
    """Load the gate's manifest writer as an importable module."""
    spec = importlib.util.spec_from_file_location("release_gate_write_manifest", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_assets(assets: Path, *, bundles: bool = True) -> dict[str, str]:
    """Create a release-assets directory with a matching SHA256SUMS."""
    assets.mkdir()
    names = [
        "lintro-1.2.3.tar.gz",
        "lintro-macos-arm64",
        "lintro.1",
        "lintro-1.2.3-py3-none-any.whl",
    ]
    for name in names:
        (assets / name).write_bytes(f"bytes of {name}\n".encode())
    if bundles:
        for name in (names[0], names[1], names[3]):
            (assets / f"{name}.intoto.jsonl").write_text('{"bundle": true}\n')
    return _write_checksums(assets)


def _write_checksums(assets: Path) -> dict[str, str]:
    """Record the current payload and bundle hashes, excluding the list itself."""
    digests = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(assets.iterdir())
        if path.name != "SHA256SUMS"
    }
    (assets / "SHA256SUMS").write_text(
        "".join(f"{digest}  {name}\n" for name, digest in sorted(digests.items())),
    )
    return digests


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    """A complete, valid environment for the writer."""
    _write_assets(tmp_path / "release-assets")
    return {
        "RELEASE_TAG": "v1.2.3",
        "GITHUB_REF": "refs/tags/v1.2.3",
        "GITHUB_SHA": "d" * 40,
        "RUN_ID": "123456",
        "BASE_DIGEST": BASE,
        "FULL_DIGEST": FULL,
        "AI_DIGEST": AI,
        "ASSETS_DIR": str(tmp_path / "release-assets"),
    }


def test_manifest_carries_images_and_files(env: dict[str, str]) -> None:
    """The image section from PR (b) survives and every asset is described."""
    manifest = _load_module().build_manifest(env)
    assert_that(manifest["schema"]).is_equal_to(1)
    assert_that(manifest["images"]).is_equal_to(
        {
            "ghcr.io/lgtm-hq/py-lintro-base": BASE,
            "ghcr.io/lgtm-hq/py-lintro": FULL,
            "ghcr.io/lgtm-hq/py-lintro-ai": AI,
        },
    )
    assert_that(manifest["commit_sha"]).is_equal_to(env["GITHUB_SHA"])
    assert_that(manifest["asset_sha256"]).is_equal_to(
        {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in Path(env["ASSETS_DIR"]).iterdir()
        },
    )
    files = manifest["files"]
    assert_that(set(files)).is_equal_to(
        {
            "lintro-1.2.3.tar.gz",
            "lintro-macos-arm64",
            "lintro.1",
            "lintro-1.2.3-py3-none-any.whl",
        },
    )
    assert_that(files["lintro-macos-arm64"]["bundle"]).is_equal_to(
        "lintro-macos-arm64.intoto.jsonl",
    )
    assert_that(files["lintro.1"]["bundle"]).is_none()
    expected = hashlib.sha256(b"bytes of lintro-macos-arm64\n").hexdigest()
    assert_that(files["lintro-macos-arm64"]["sha256"]).is_equal_to(expected)
    assert_that(files["lintro-macos-arm64"]["size"]).is_equal_to(
        len(b"bytes of lintro-macos-arm64\n"),
    )


@pytest.mark.parametrize(
    ("key", "value"),
    [
        pytest.param("GITHUB_REF", None, id="missing-ref"),
        pytest.param("GITHUB_REF", "refs/heads/v1.2.3", id="branch"),
        pytest.param("GITHUB_REF", "refs/tags/v1.2.3-rc1", id="tag-extension"),
        pytest.param("GITHUB_SHA", None, id="missing-commit"),
        pytest.param("GITHUB_REF", "refs/tags/1.2.3", id="different-tag"),
        pytest.param("GITHUB_SHA", "a" * 39, id="short-commit"),
        pytest.param("GITHUB_SHA", "A" * 40, id="uppercase-commit"),
        pytest.param("GITHUB_SHA", "", id="empty-commit"),
    ],
)
def test_manifest_requires_tag_context(
    env: dict[str, str],
    key: str,
    value: str | None,
) -> None:
    """Reject the wrong ref or malformed build commit before publication."""
    if value is None:
        del env[key]
    else:
        env[key] = value
    with pytest.raises(ValueError, match="tag commit"):
        _load_module().build_manifest(env)


@pytest.mark.parametrize(
    ("fault", "error"),
    [
        pytest.param("missing", "missing bundle", id="missing-bundle"),
        pytest.param("empty", "empty bundle", id="empty-bundle"),
        pytest.param("changed", "SHA256SUMS disagrees", id="changed-bundle"),
    ],
)
def test_manifest_requires_verified_bundles(
    env: dict[str, str],
    fault: str,
    error: str,
) -> None:
    """Reject missing or empty bundles even when the checksum list agrees."""
    assets = Path(env["ASSETS_DIR"])
    bundle = assets / "lintro-macos-arm64.intoto.jsonl"
    if fault == "changed":
        bundle.write_bytes(b"changed")
    else:
        if fault == "missing":
            bundle.unlink()
        else:
            bundle.write_bytes(b"")
        _write_checksums(assets)
    with pytest.raises(ValueError, match=error):
        _load_module().build_manifest(env)


@pytest.mark.parametrize(
    ("setting", "name"),
    [
        pytest.param("custom.1", "custom.1", id="custom-man-page"),
        pytest.param("", "lintro.1", id="empty-uses-default"),
    ],
)
def test_manifest_accepts_configured_man_page(
    env: dict[str, str],
    setting: str,
    name: str,
) -> None:
    """The configured man page can be shipped without a bundle."""
    assets = Path(env["ASSETS_DIR"])
    env["MAN_PAGE"] = setting
    if setting:
        (assets / "lintro.1").rename(assets / name)
    digests = _write_checksums(assets)
    manifest = _load_module().build_manifest(env)
    assert_that(manifest["files"][name]["bundle"]).is_none()
    assert_that(manifest["asset_sha256"][name]).is_equal_to(digests[name])


def test_manifest_rejects_orphaned_bundle(env: dict[str, str]) -> None:
    """Even a correctly hashed bundle must have a matching primary file."""
    assets = Path(env["ASSETS_DIR"])
    (assets / "ghost.intoto.jsonl").write_text('{"bundle": true}\n')
    _write_checksums(assets)
    with pytest.raises(ValueError, match="orphaned bundle"):
        _load_module().build_manifest(env)


def test_manifest_rejects_self_listing_checksums(env: dict[str, str]) -> None:
    """The checksum file is hashed separately and cannot list itself."""
    sums = Path(env["ASSETS_DIR"]) / "SHA256SUMS"
    sums.write_text(sums.read_text() + "0" * 64 + "  SHA256SUMS\n")
    with pytest.raises(ValueError, match="SHA256SUMS cannot list itself"):
        _load_module().build_manifest(env)


def test_manifest_rejects_duplicate_checksum_rows(env: dict[str, str]) -> None:
    """An identical repeated entry still makes the checksum list ambiguous."""
    sums = Path(env["ASSETS_DIR"]) / "SHA256SUMS"
    text = sums.read_text()
    sums.write_text(text + text.splitlines(keepends=True)[0])
    with pytest.raises(ValueError, match="malformed SHA256SUMS"):
        _load_module().build_manifest(env)


def test_manifest_rejects_a_checksum_mismatch(env: dict[str, str]) -> None:
    """A tampered asset must not be recorded with a stale digest."""
    (Path(env["ASSETS_DIR"]) / "lintro.1").write_text("tampered\n")
    with pytest.raises(ValueError, match="SHA256SUMS disagrees with lintro.1"):
        _load_module().build_manifest(env)


def test_manifest_rejects_checksums_listing_absent_files(env: dict[str, str]) -> None:
    """SHA256SUMS naming a file that is not on disk is a broken assembly."""
    sums = Path(env["ASSETS_DIR"]) / "SHA256SUMS"
    sums.write_text(sums.read_text() + "0" * 64 + "  ghost\n")
    with pytest.raises(ValueError, match="absent"):
        _load_module().build_manifest(env)


def test_manifest_requires_assets_dir_and_checksums(
    env: dict[str, str],
    tmp_path: Path,
) -> None:
    """An empty ASSETS_DIR or a directory without SHA256SUMS fails closed."""
    module = _load_module()
    env["ASSETS_DIR"] = ""
    with pytest.raises(ValueError, match="ASSETS_DIR is required"):
        module.build_manifest(env)
    bare = tmp_path / "bare"
    bare.mkdir()
    env["ASSETS_DIR"] = str(bare)
    with pytest.raises(ValueError, match="SHA256SUMS"):
        module.build_manifest(env)


def test_manifest_still_validates_the_image_digests(env: dict[str, str]) -> None:
    """The PR (b) digest validation is reused, not reimplemented."""
    env["AI_DIGEST"] = "latest"
    with pytest.raises(ValueError, match="AI_DIGEST is not a sha256 digest"):
        _load_module().build_manifest(env)


def test_main_writes_the_output_file(
    env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The CLI entry point writes JSON to OUTPUT and exits 0."""
    output = tmp_path / "release-manifest.json"
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    outputs = tmp_path / "job-outputs"
    monkeypatch.setenv("GITHUB_OUTPUT", str(outputs))
    monkeypatch.setenv("OUTPUT", str(output))
    assert_that(_load_module().main()).is_equal_to(0)
    written = json.loads(output.read_text(encoding="utf-8"))
    assert_that(written["files"]["lintro-1.2.3.tar.gz"]["bundle"]).is_equal_to(
        "lintro-1.2.3.tar.gz.intoto.jsonl",
    )
    assert_that(written["tag"]).is_equal_to("v1.2.3")
    assert_that(written["commit_sha"]).is_equal_to(env["GITHUB_SHA"])
    checksums = Path(env["ASSETS_DIR"]) / "SHA256SUMS"
    assert_that(written["asset_sha256"]["SHA256SUMS"]).is_equal_to(
        hashlib.sha256(checksums.read_bytes()).hexdigest(),
    )
    key, value = outputs.read_text(encoding="utf-8").strip().split("=", 1)
    assert_that(key).is_equal_to("dist-hashes")
    assert_that(json.loads(value)).is_equal_to(
        {
            name: written["files"][name]["sha256"]
            for name in ("lintro-1.2.3.tar.gz", "lintro-1.2.3-py3-none-any.whl")
        },
    )
