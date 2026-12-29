#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
"""Write the full release manifest from the release gate (#2562).

Extends the image manifest ``scripts/ci/write-release-manifest.py`` builds
(the three Docker index digests) with a ``files`` section describing each
primary release file, its SHA-256, size and optional Sigstore bundle.
The writer checks the computed digests against the gate's ``SHA256SUMS``.
The checksum list cannot include itself.
The ``asset_sha256`` map also covers the bundles and the checksum list.
The next CI step resolves the tag against ``commit_sha`` before upload.
Older schema-1 manifests lack both of these additional fields.

Usage:
    GITHUB_REF=refs/tags/<tag> GITHUB_SHA=<commit> \
        RELEASE_TAG=<tag> RUN_ID=<id> BASE_DIGEST=<sha256:...> \
        FULL_DIGEST=<sha256:...> AI_DIGEST=<sha256:...> \
        ASSETS_DIR=release-assets OUTPUT=release-manifest.json \
        python3 scripts/ci/release-gate/write_manifest.py

Set ``MAN_PAGE`` on both assembly and manifest steps to override ``lintro.1``.
An unset or empty value uses the default.

Exit codes:
    0 — Manifest written.
    1 — Invalid tag context or image digest, missing required input,
        missing, empty or orphaned bundle, or invalid files or checksums.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from require_ci_green import tag_commit

BUNDLE_SUFFIX = ".intoto.jsonl"
CHECKSUMS_NAME = "SHA256SUMS"
IMAGE_MANIFEST_SCRIPT = (
    Path(__file__).resolve().parent.parent / "write-release-manifest.py"
)


def _load_image_manifest_module() -> Any:
    """Import the PR (b) image-manifest writer by path (hyphenated name)."""
    spec = importlib.util.spec_from_file_location(
        "write_release_manifest",
        IMAGE_MANIFEST_SCRIPT,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {IMAGE_MANIFEST_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sha256(path: Path) -> str:
    """Return the hex SHA-256 of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_checksums(content: bytes) -> dict[str, str]:
    """Parse a ``sha256sum`` manifest into ``{name: hex}``."""
    parsed: dict[str, str] = {}
    for line in content.decode("utf-8").splitlines():
        if not line.strip():
            continue
        digest, _, name = line.partition("  ")
        name = name.lstrip("*")
        if len(digest) != 64 or not name or name in parsed:
            raise ValueError(f"malformed {CHECKSUMS_NAME} line: {line!r}")
        parsed[name] = digest
    if CHECKSUMS_NAME in parsed:
        raise ValueError(f"{CHECKSUMS_NAME} cannot list itself")
    return parsed


def build_files(
    assets_dir: Path,
    *,
    man_page: str,
) -> tuple[dict[str, dict[str, object]], dict[str, str]]:
    """Describe every release asset in ``assets_dir``.

    Args:
        assets_dir: The directory the gate assembled.
        man_page: The only asset assembled without an attestation.

    Returns:
        Schema-1 primary file records and SHA-256 digests of all assets.

    Raises:
        ValueError: Assets or required bundles are missing, a bundle is
            empty or orphaned, or checksums are missing or inconsistent.
    """
    if not assets_dir.is_dir():
        raise ValueError(f"ASSETS_DIR {assets_dir} is not a directory")
    checksums_path = assets_dir / CHECKSUMS_NAME
    if not checksums_path.is_file():
        raise ValueError(f"{checksums_path} is missing")
    checksums = checksums_path.read_bytes()
    expected = _parse_checksums(checksums)
    hashes: dict[str, str] = {}
    files: dict[str, dict[str, object]] = {}
    for path in sorted(assets_dir.iterdir()):
        if not path.is_file() or path.name == CHECKSUMS_NAME:
            continue
        digest = _sha256(path)
        if expected.get(path.name) != digest:
            raise ValueError(
                f"{CHECKSUMS_NAME} disagrees with {path.name}: "
                f"{expected.get(path.name)!r} != {digest!r}",
            )
        hashes[path.name] = digest
        if path.name.endswith(BUNDLE_SUFFIX):
            if not path.stat().st_size:
                raise ValueError(f"empty bundle: {path.name}")
            continue
        bundle = path.with_name(path.name + BUNDLE_SUFFIX)
        if path.name != man_page and not bundle.is_file():
            raise ValueError(f"missing bundle: {bundle.name}")
        files[path.name] = {
            "sha256": digest,
            "size": path.stat().st_size,
            "bundle": bundle.name if bundle.is_file() else None,
        }
    for name in hashes:
        primary = name.removesuffix(BUNDLE_SUFFIX)
        if primary != name and primary not in files:
            raise ValueError(f"orphaned bundle: {name}")
    if not files:
        raise ValueError(f"no release assets found in {assets_dir}")
    missing = set(expected) - hashes.keys()
    if missing:
        raise ValueError(
            f"{CHECKSUMS_NAME} lists files that are absent: {sorted(missing)}",
        )
    hashes[CHECKSUMS_NAME] = hashlib.sha256(checksums).hexdigest()
    return files, hashes


def build_manifest(env: dict[str, str]) -> dict[str, object]:
    """Assemble the full manifest: image digests plus release files.

    Args:
        env: Environment mapping (normally ``os.environ``).

    Returns:
        The manifest document.

    Raises:
        ValueError: Any input is missing or inconsistent.
    """
    manifest: dict[str, object] = _load_image_manifest_module().build_manifest(env)
    assets_dir = env.get("ASSETS_DIR", "").strip()
    if not assets_dir:
        raise ValueError("ASSETS_DIR is required")
    manifest["commit_sha"] = tag_commit(
        env=env,
        tag=str(manifest["tag"]),
    )
    manifest["files"], manifest["asset_sha256"] = build_files(
        assets_dir=Path(assets_dir),
        man_page=env.get("MAN_PAGE") or "lintro.1",
    )
    return manifest


def main() -> int:
    """Write the manifest named by ``OUTPUT``.

    Returns:
        Process exit code.
    """
    output = os.environ.get("OUTPUT", "").strip()
    if not output:
        print("OUTPUT is required", file=sys.stderr)
        return 1
    try:
        manifest = build_manifest(dict(os.environ))
    except ValueError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    path = Path(output)
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    files = manifest["files"]
    assert isinstance(files, dict)
    if outputs := os.environ.get("GITHUB_OUTPUT"):
        hashes = {
            name: entry["sha256"]
            for name, entry in files.items()
            if name.endswith((".whl", ".tar.gz"))
        }
        with Path(outputs).open("a", encoding="utf-8") as stream:
            print(f"dist-hashes={json.dumps(hashes)}", file=stream)
    print(f"Wrote {path} with {len(files)} release file(s) and 3 image digest(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
