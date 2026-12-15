#!/usr/bin/env python3
"""Verify installed tools against the manifest inside a container image."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess  # nosec B404 - subprocess is the core mechanism for invoking external tools; all invocations use shell=False
import sys
from collections.abc import Iterable
from pathlib import Path
from types import ModuleType
from typing import Any

_VERSION_RE = re.compile(r"\d+(?:\.\d+){1,3}")

#: The shared package.json resolver (#3758), loaded from this checkout by
#: file path: the image's own lintro may predate it, and the module is
#: stdlib-only so it loads without lintro's dependencies.
_RESOLVER_PATH = (
    Path(__file__).resolve().parents[2]
    / "lintro"
    / "tools"
    / "core"
    / "npm_package_version.py"
)


def _load_resolver() -> ModuleType:
    """Load ``lintro/tools/core/npm_package_version.py`` from this checkout.

    Returns:
        The loaded module.

    Raises:
        ImportError: When the module cannot be loaded.
    """
    name = "_verify_manifest_npm_package_version"
    spec = importlib.util.spec_from_file_location(name, _RESOLVER_PATH)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {_RESOLVER_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _read_package_version(
    tool_entry: dict[str, Any],
    cmd: list[str],
) -> tuple[int, str, bool]:
    """Read a tool's version from its own ``package.json`` (#3758).

    For a manifest entry with ``version_source``. The tool is never run, so
    a ``--version`` that prints another package's version (vue-tsc prints
    TypeScript's) cannot pass the gate.

    Args:
        tool_entry: Manifest tool entry.
        cmd: Its ``version_command``; ``cmd[0]`` is the executable.

    Returns:
        tuple[int, str, bool]: The same shape as :func:`_run`: 127 when the
        executable is not on PATH, 1 with a diagnostic when no version can be
        read, otherwise 0 and the version.
    """
    resolver = _load_resolver()
    source = tool_entry.get("version_source")
    if source not in resolver.VERSION_SOURCES:
        return 1, f"unknown version_source {source!r}", False
    install = tool_entry.get("install")
    package = install.get("package") if isinstance(install, dict) else None
    package = package or str(tool_entry.get("name", ""))
    executable = resolver.locate_executable(cmd, which=shutil.which)
    if executable is None:
        return _MISSING_BINARY_EXIT, "", False
    version = resolver.resolve_npm_package_version(executable, package)
    if version is None:
        detail = f"no readable {package} version in the package.json of {executable}"
        return 1, detail, False
    return 0, version, False


def _run(cmd: list[str]) -> tuple[int, str, bool]:
    """Run a version-probe command and return its exit code, output, and timeout state.

    Args:
        cmd: Argv of the probe command (run with ``shell=False``).

    Returns:
        tuple[int, str, bool]: The exit code (or a synthetic code: 127
        missing binary, 126 permission denied, 125 OS error, 124 timeout),
        the combined stdout/stderr text captured before the command ended,
        and whether the probe actually hit ``subprocess.TimeoutExpired``.
        The ``timed_out`` flag is the only reliable signal that the probe
        was killed for running long — a well-behaved child process that
        happens to exit with code 124 on its own is NOT a timeout and must
        not be treated as one.
    """
    try:
        result = subprocess.run(  # nosec B603 - argv is an internally-built list run with shell=False; binary resolved from a known command, no user shell input
            cmd,
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except FileNotFoundError:
        return 127, "", False
    except PermissionError as exc:
        return 126, f"permission denied: {exc}", False
    except OSError as exc:
        return 125, f"OS error running command: {exc}", False
    except subprocess.TimeoutExpired as exc:
        stdout = (exc.stdout or b"").decode()
        stderr = (exc.stderr or b"").decode()
        output = stdout + stderr
        if not output:
            output = "Command timed out"
        return _TIMEOUT_EXIT, output.strip(), True
    output = (result.stdout or "") + (result.stderr or "")
    return result.returncode, output.strip(), False


def _parse_version(output: str, tool_name: str) -> str | None:
    if tool_name == "clippy":
        match = re.search(r"clippy\s+0\.1\.(\d+)", output, re.IGNORECASE)
        if match:
            return f"1.{match.group(1)}.0"
    match = _VERSION_RE.search(output)
    if not match:
        return None
    return match.group(0)


def _versions_match(tool_name: str, expected: str, actual: str) -> bool:
    # `cargo clippy --version` reports only `clippy 0.1.<minor>`; it never
    # exposes the toolchain patch level, so `_parse_version` synthesizes a
    # trailing `.0`. Comparing that against a manifest patch (e.g. 1.97.1)
    # would always fail. Match clippy at major.minor granularity — the patch
    # is unobservable from the binary, while any real minor/major drift is
    # still caught.
    if tool_name == "clippy":
        # Compare only over the segments the manifest actually declares (still
        # capped at major.minor), so a major-only manifest version like "1"
        # matches "1.97.0" instead of erroring on a missing minor segment.
        expected_parts = expected.split(".")[:2]
        actual_parts = actual.split(".")[: len(expected_parts)]
        return actual_parts == expected_parts
    return expected == actual


def _tool_command(
    tool_name: str,
    tool_entry: dict[str, Any],
) -> list[str]:
    version_command = tool_entry.get("version_command")
    if not isinstance(version_command, list) or not version_command:
        raise ValueError(
            f"tool {tool_name!r} requires a non-empty 'version_command' list, "
            f"got {version_command!r}",
        )
    bad = [t for t in version_command if not isinstance(t, str) or not t.strip()]
    if bad:
        raise ValueError(
            f"tool {tool_name!r} has invalid version_command tokens: {bad!r}",
        )
    return version_command


def _load_manifest(path: str) -> list[dict[str, Any]]:
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"manifest must be a JSON object, got {type(data).__name__}")
    raw_version = data.get("version")
    if isinstance(raw_version, bool) or not isinstance(raw_version, int):
        raise ValueError(f"manifest version must be an integer, got {raw_version!r}")
    if raw_version != 2:
        raise ValueError(
            f"unsupported manifest version {raw_version}, required: 2",
        )
    tools = data.get("tools", [])
    if not isinstance(tools, list):
        raise ValueError("manifest tools must be a list")
    for i, entry in enumerate(tools):
        if not isinstance(entry, dict):
            raise ValueError(
                f"manifest tools[{i}] must be a dict, got {type(entry).__name__}",
            )
    return tools


def _iter_tools(
    tools: list[dict[str, Any]],
    tiers: Iterable[str],
) -> list[dict[str, Any]]:
    allowed = {t.strip() for t in tiers if t.strip()}
    selected = []
    for tool in tools:
        tier = tool.get("tier", "tools")
        if tier in allowed:
            selected.append(tool)
    return selected


# Exit code returned by `_run` when the binary itself cannot be found on PATH
# (FileNotFoundError). This is the ONLY failure mode tolerated for an
# explicit --allow-missing tool (install types the app image cannot carry).
# Newly-added tools are verified, not tolerated (#2192). Any other non-zero
# exit means the binary IS present but misbehaving, which stays a hard failure
# even for an allow-missing tool.
_MISSING_BINARY_EXIT = 127

# Exit code returned by `_run` when the probe exceeded its timeout. Some tools
# print their version immediately and then hang on blocked egress before
# exiting (semgrep's telemetry / version check on network-restricted runners,
# #1874). When the captured output already carries the expected version, the
# probe answered the only question the gate asks, so it is treated as a PASS.
# A timeout with no usable version output stays a hard failure.
_TIMEOUT_EXIT = 124


def _parse_allow_missing(values: list[str] | None) -> set[str]:
    """Parse repeated/comma-separated --allow-missing values into a name set.

    Args:
        values: Raw ``--allow-missing`` argument values, each of which may
            itself be a comma-separated list of tool names. ``None`` when the
            flag was never supplied.

    Returns:
        The set of tool names whose missing binary should be tolerated.
    """
    if not values:
        return set()
    names: set[str] = set()
    for value in values:
        names.update(part.strip() for part in value.split(",") if part.strip())
    return names


# Alias: --allow-version-lag uses the same comma/repeat parsing as allow-missing.
_parse_allow_version_lag = _parse_allow_missing


def _version_tuple(version: str) -> tuple[int, ...]:
    """Parse a dotted numeric version into a comparable integer tuple.

    Non-numeric trailing segments (pre-release tags) are dropped so
    ``7.1.0-rc.1`` compares as ``(7, 1, 0)``.

    Args:
        version: A dotted version string.

    Returns:
        Integer segments for lexicographic comparison. Empty when no digits
        are found.
    """
    parts: list[int] = []
    for segment in version.split("."):
        digits = ""
        for char in segment:
            if char.isdigit():
                digits += char
            else:
                break
        if not digits:
            break
        parts.append(int(digits))
        if len(digits) != len(segment):
            # Segment had trailing non-digit content (e.g. "0-rc"): stop
            # entirely so a pre-release tag drops everything after it and
            # "7.1.0-rc.1" compares as (7, 1, 0), per the documented contract.
            break
    return tuple(parts)


def _is_image_older_than_manifest(*, expected: str, actual: str) -> bool:
    """Return True when the installed version is strictly older than expected.

    Used by ``--allow-version-lag``: an image that still ships the pre-bump
    version is tolerated; an image that is *newer* than the manifest (or
    equal) must not use this escape hatch.

    Args:
        expected: Manifest-declared version.
        actual: Version parsed from the installed binary.

    Returns:
        True when ``actual < expected`` under numeric segment comparison.
        False when equal, newer, or either side cannot be parsed.
    """
    expected_parts = _version_tuple(expected)
    actual_parts = _version_tuple(actual)
    if not expected_parts or not actual_parts:
        return False
    # Pad the shorter tuple with zeros so 7.1 vs 7.1.0 compares fairly.
    width = max(len(expected_parts), len(actual_parts))
    expected_padded = expected_parts + (0,) * (width - len(expected_parts))
    actual_padded = actual_parts + (0,) * (width - len(actual_parts))
    return actual_padded < expected_padded


def _is_image_newer_than_manifest(*, expected: str, actual: str) -> bool:
    """Return True when the installed version is strictly newer than expected.

    Args:
        expected: Manifest-declared version.
        actual: Version parsed from the installed binary.

    Returns:
        True when ``actual > expected`` under numeric segment comparison.
        False when equal, older, or either side cannot be parsed.
    """
    return _is_image_older_than_manifest(expected=actual, actual=expected)


def _versions_compare_equal(*, expected: str, actual: str) -> bool:
    """Return True when two unequal version strings compare numerically equal.

    ``7.1`` and ``7.1.0`` are the same release written two ways. Neither the
    older nor the newer check fires for such a pair, so report the mismatch as
    a manifest-string alignment rather than as unorderable versions.

    Args:
        expected: Manifest-declared version.
        actual: Version parsed from the installed binary.

    Returns:
        True when both sides parse and compare equal under numeric padding.
    """
    expected_parts = _version_tuple(expected)
    actual_parts = _version_tuple(actual)
    if not expected_parts or not actual_parts:
        return False
    width = max(len(expected_parts), len(actual_parts))
    return expected_parts + (0,) * (width - len(expected_parts)) == actual_parts + (
        0,
    ) * (width - len(actual_parts))


def main() -> int:
    """Verify tools in manifest.json are installed with correct versions."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--manifest",
        default=os.environ.get("LINTRO_MANIFEST", "lintro/tools/manifest.json"),
        help="Path to manifest.json",
    )
    parser.add_argument(
        "--tiers",
        default=os.environ.get("LINTRO_MANIFEST_TIERS", "tools"),
        help="Comma-separated tiers to verify (default: tools)",
    )
    parser.add_argument(
        "--allow-missing",
        action="append",
        default=None,
        help=(
            "Tool name(s) whose missing binary downgrades to a warning instead "
            "of failing. Repeatable and/or comma-separated. Explicit allowlist "
            "only — install types the app image cannot carry (#2192). Newly "
            "added tools are verified, not listed here. An allow-missing tool "
            "that IS present must still version-match; every other tool keeps "
            "hard-fail behavior."
        ),
    )
    parser.add_argument(
        "--allow-version-lag",
        action="append",
        default=None,
        help=(
            "Tool name(s) whose *older-than-manifest* installed version "
            "downgrades to a warning instead of failing. Repeatable and/or "
            "comma-separated. Intended for a PR that bumps a baked tool's "
            "manifest version before the digest-pinned base image republishes "
            "(#1582). Missing binaries, parse failures, and image-newer-than-"
            "manifest mismatches still hard-fail for these tools."
        ),
    )
    args = parser.parse_args()
    image_ref = os.environ.get("LINTRO_IMAGE_REF", "<image>")

    tiers = [t.strip() for t in args.tiers.split(",")]
    allow_missing = _parse_allow_missing(args.allow_missing)
    allow_version_lag = _parse_allow_version_lag(args.allow_version_lag)
    try:
        all_tools = _load_manifest(args.manifest)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"Failed to load manifest {args.manifest}: {exc}", file=sys.stderr)
        return 2
    tools = _iter_tools(all_tools, tiers)

    if not tools:
        print(f"No tools found for tiers {tiers} in {args.manifest}")
        return 2

    failures: list[str] = []
    warnings: list[str] = []
    notices: list[str] = []
    for tool in tools:
        name = str(tool.get("name", "")).strip()
        expected = str(tool.get("version", "")).strip()
        if not name or not expected:
            failures.append(f"{name or '<unknown>'}: missing name or version")
            continue

        try:
            cmd = _tool_command(name, tool)
        except ValueError as exc:
            failures.append(f"{name}: invalid manifest entry ({exc})")
            continue
        if "version_source" in tool:
            code, output, timed_out = _read_package_version(tool, cmd)
        else:
            code, output, timed_out = _run(cmd)
        if timed_out:
            # Exit-lag tolerance (#1874): the binary printed its version and
            # then hung (blocked telemetry/version-check egress). If that
            # captured output already matches the manifest, the probe proved
            # what the gate needs; otherwise fall through to the hard failure.
            # `timed_out` comes only from an actual subprocess.TimeoutExpired
            # (see `_run`) — an ordinary exit code of 124 is NOT a timeout and
            # must not take this branch.
            timed_out_version = _parse_version(output, name)
            if timed_out_version and _versions_match(
                name,
                expected,
                timed_out_version,
            ):
                notices.append(
                    f"{name}: version {timed_out_version} matched before the "
                    f"probe timed out; treating the hung exit as a pass",
                )
                continue
        if code != 0:
            cmd_str = " ".join(cmd)
            # Tolerate ONLY a genuinely-absent binary (127) for an explicit
            # allow-missing name. Newly-added tools are not placed on this
            # list (#2192). Any other exit code means the binary is present
            # but broken, which stays a failure even for an allow-missing tool.
            if name in allow_missing and code == _MISSING_BINARY_EXIT:
                warnings.append(
                    f"{name}: binary not found in image ({cmd_str}); tolerated "
                    f"because this tool is on the explicit allow-missing list",
                )
                continue
            diagnostic = output.strip()
            message = f"{name}: command failed with exit code {code} ({cmd_str})"
            if diagnostic:
                message = f"{message}: {diagnostic}"
            failures.append(message)
            continue

        actual = _parse_version(output, name)
        if not actual:
            failures.append(f"{name}: failed to parse version from '{output}'")
            continue

        if not _versions_match(name, expected, actual):
            # Digest-lag version bump (#1582): when the PR raised the manifest
            # version and the digest-pinned base image still ships the older
            # build, tolerate with a loud warning. Image-newer-than-manifest
            # (or unparseable ordering) stays a hard failure.
            if name in allow_version_lag and _is_image_older_than_manifest(
                expected=expected,
                actual=actual,
            ):
                warnings.append(
                    f"{name}: version lag (manifest {expected}, image {actual}); "
                    f"tolerated because this PR bumped the tool version and the "
                    f"digest-pinned base image has not republished yet",
                )
                continue
            if _is_image_older_than_manifest(expected=expected, actual=actual):
                guidance = f"digest-bump required: image {image_ref} lags the manifest"
            elif _is_image_newer_than_manifest(expected=expected, actual=actual):
                guidance = (
                    f"manifest bump required: image {image_ref} is newer than "
                    f"the manifest; update the manifest to {actual}"
                )
            elif _versions_compare_equal(expected=expected, actual=actual):
                guidance = (
                    f"align the manifest string to the installed version {actual}"
                )
            else:
                guidance = (
                    "version ordering unavailable; inspect the manifest and "
                    "image versions for a mismatch"
                )
            failures.append(
                f"{name}: version mismatch (expected {expected}, got {actual}); "
                f"{guidance}",
            )

    if notices:
        # Informational only: the tool verified correctly, it just did not
        # exit before the probe deadline.
        for item in notices:
            print(f"::notice::{item}")

    if warnings:
        # GitHub Actions annotation (::warning::) plus a human-readable block so
        # the tolerated tool is prominent in both the checks UI and raw logs.
        print("::warning::Tool verification tolerated tool(s):")
        for item in warnings:
            print(f"::warning::{item}")
        print("Tolerated tool(s) (explicit allow-missing or version-lag):")
        for item in warnings:
            print(f"  - {item}")

    if failures:
        print("Tool verification failed:")
        for item in failures:
            print(f"  - {item}")
        return 1

    tiers_str = ", ".join(tiers)
    summary = f"Verified {len(tools)} tool(s) against manifest tiers: {tiers_str}"
    if warnings:
        summary = f"{summary} ({len(warnings)} tolerated tool(s))"
    print(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
