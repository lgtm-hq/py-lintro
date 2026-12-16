#!/usr/bin/env python3
"""Decide and judge the pull-request binary build (#3071).

Two subcommands back ``.github/workflows/binary-build-pr.yml``:

``classify``
    Decide whether a pull request touches anything the standalone binary
    build reads. The changed-file list comes from the pull_request merge
    checkout (``HEAD^1..HEAD``); ``BASE_SHA``/``HEAD_SHA`` override the range.
    The build runs when any changed file is on the path list below, and also
    when the list cannot be read (non-merge HEAD, failed or empty diff): only
    an explicit decision skips the build. Writes ``build=true|false`` and
    ``reason=<text>`` to ``GITHUB_OUTPUT``.

``verdict``
    Turn the classification and the build matrix result into the one stable
    result the workflow reports. Passes on an explicit out-of-scope decision
    or a successful matrix; fails on a failed, cancelled or wrongly skipped
    build. Reads ``CHANGES_RESULT``, ``BUILD_DECISION`` and ``BUILD_RESULT``.

The path list is deliberately narrow: general ``lintro/**`` is left out
because it would match almost every pull request (the review council's
decision on #3071). ``tests/unit/test_workflow_binary_build_pr.py`` fails when
the build starts running a script this list does not cover.

Stdlib-only so it runs on the runner's system Python without a sync.
"""

from __future__ import annotations

import argparse
import os
import subprocess  # nosec B404 - fixed git argv against the checkout
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

# Paths that select the build. An entry ending in "/" covers everything below
# that directory; any other entry is one exact file.
BUILD_PATHS: tuple[str, ...] = (
    # The binary workflows, the release caller and the shared build steps.
    ".github/workflows/build-binaries.yml",
    ".github/workflows/binary-build-pr.yml",
    ".github/workflows/publish-pypi-on-tag.yml",
    ".github/actions/binary/",
    # This classifier: a change to the list must prove itself on a build.
    "scripts/ci/binary-build-pr.py",
    # Build drivers, the builder and floor-distro scripts, and their helpers.
    "scripts/build/",
    "scripts/utils/utils.sh",
    # Smoke, diagnostic and generator scripts the build runs.
    "scripts/ci/smoke-test-binary.py",
    "scripts/ci/generate-builtin-tool-index.py",
    "scripts/ci/generate-tool-versions.py",
    "scripts/ci/memory-sampler.sh",
    "scripts/ci/collect-oom-evidence.sh",
    "scripts/generate-man-page.py",
    # Packaging metadata and the dependency lock the builder syncs from.
    "pyproject.toml",
    "uv.lock",
    "MANIFEST.in",
    # Root package.json: generate-tool-versions.py reads its tool pins.
    "package.json",
    # The importable generators behind the scripts above.
    "lintro_build/",
    # The entry point, bundled data, the tool manifests and version stamps
    # the generators read, and the plugin discovery the frozen binary uses.
    "lintro/__main__.py",
    "lintro/assets/",
    "lintro/tools/manifest.src.json",
    "lintro/tools/manifest.json",
    "lintro/_tool_packages.py",
    "lintro/_tool_versions.py",
    "lintro/_generated_versions.py",
    "lintro/plugins/discovery.py",
    "lintro/plugins/registry.py",
    "lintro/plugins/_builtin_index.py",
)

_PASSING_SKIP_RESULTS = frozenset({"skipped", "success"})


@dataclass(frozen=True)
class Decision:
    """Outcome of the path classification.

    Attributes:
        build: Whether the binary build runs.
        reason: One line saying why, for the log and the result job.
    """

    build: bool
    reason: str


@dataclass(frozen=True)
class Verdict:
    """Outcome of the result job.

    Attributes:
        passed: Whether the stable result check passes.
        message: One line saying why.
    """

    passed: bool
    message: str


def is_build_path(path: str) -> bool:
    """Return whether one changed file selects the build.

    Args:
        path: Repository-relative path, as ``git diff --name-only`` prints it.

    Returns:
        True when the path is on :data:`BUILD_PATHS`.
    """
    for entry in BUILD_PATHS:
        if entry.endswith("/"):
            if path.startswith(entry):
                return True
        elif path == entry:
            return True
    return False


def classify(*, changed_files: Sequence[str] | None) -> Decision:
    """Decide whether the binary build runs for a set of changed files.

    Args:
        changed_files: The pull request's changed files, or None when the
            list could not be read.

    Returns:
        The decision. An unreadable or empty list runs the build.
    """
    if not changed_files:
        return Decision(
            build=True,
            reason="changed-file list unavailable; building to be safe",
        )
    matched = [path for path in changed_files if is_build_path(path)]
    if matched:
        shown = ", ".join(matched[:5])
        more = f" (+{len(matched) - 5} more)" if len(matched) > 5 else ""
        return Decision(build=True, reason=f"build inputs changed: {shown}{more}")
    return Decision(build=False, reason="no binary build input changed")


def judge(
    *,
    changes_result: str,
    build_decision: str,
    build_result: str,
) -> Verdict:
    """Judge the pull-request binary build from its job results.

    Args:
        changes_result: ``needs.changes.result``.
        build_decision: ``needs.changes.outputs.build``; empty when the
            classification job failed.
        build_result: ``needs.build-linux.result``.

    Returns:
        A pass only for an explicit out-of-scope decision whose build did not
        fail, or for a successful build matrix.
    """
    if changes_result == "success" and build_decision == "false":
        if build_result in _PASSING_SKIP_RESULTS:
            return Verdict(
                passed=True,
                message="out of scope: no binary build input changed",
            )
        return Verdict(
            passed=False,
            message=f"out-of-scope pull request, but the build was {build_result}",
        )
    if build_result == "success":
        return Verdict(passed=True, message="both Linux binaries built and verified")
    return Verdict(
        passed=False,
        message=(
            f"binary build {build_result or 'missing'} "
            f"(classification {changes_result or 'missing'}, "
            f"decision {build_decision or 'unknown'})"
        ),
    )


def changed_files_from_git(*, base: str, head: str) -> list[str] | None:
    """Read the pull request's changed files from the checkout.

    Renames are listed as a deletion plus an addition, so moving a build input
    elsewhere still selects the build through its old path.

    Args:
        base: Diff base; empty to use the merge checkout's first parent.
        head: Diff head; empty to use the merge checkout's HEAD.

    Returns:
        The changed paths, or None when they cannot be read.
    """
    if not base or not head:
        probe = _git("rev-parse", "--verify", "--quiet", "HEAD^2")
        if probe is None:
            return None
        base, head = "HEAD^1", "HEAD"
    # NUL-separated and unquoted: by default git prints a path containing
    # non-ASCII, a quote, a tab or a newline as a C-quoted string, which would
    # match no entry of BUILD_PATHS and skip the build.
    output = _git(
        "-c",
        "core.quotePath=false",
        "diff",
        "--name-only",
        "--no-renames",
        "-z",
        base,
        head,
    )
    if output is None:
        return None
    return [name for name in output.split("\0") if name]


def _git(*args: str) -> str | None:
    """Run git and return stdout, or None when it fails.

    Args:
        *args: git arguments.

    Returns:
        Standard output, or None on a nonzero exit or a missing git.
    """
    try:
        completed = subprocess.run(  # nosec B603 B607 - fixed git argv
            ["git", *args],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError:
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout


def _write_outputs(*, pairs: Iterable[tuple[str, str]]) -> None:
    """Print outputs and append them to ``GITHUB_OUTPUT`` when it is set.

    Args:
        pairs: ``(name, value)`` pairs; unprintable characters in a value are
            replaced so each pair stays on one line.
    """
    # A file name may hold a newline; it must not start a second output line.
    lines = [
        f"{name}={''.join(c if c.isprintable() else '?' for c in value)}"
        for name, value in pairs
    ]
    for line in lines:
        print(line)
    output_path = os.environ.get("GITHUB_OUTPUT", "")
    if output_path:
        with Path(output_path).open("a", encoding="utf-8") as handle:
            handle.write("".join(f"{line}\n" for line in lines))


def _run_classify() -> int:
    """Classify the pull request and write the outputs.

    Returns:
        Always 0: every failure mode resolves to building.
    """
    changed = changed_files_from_git(
        base=os.environ.get("BASE_SHA", ""),
        head=os.environ.get("HEAD_SHA", ""),
    )
    decision = classify(changed_files=changed)
    if changed is None:
        print(f"::warning::{decision.reason}")
    _write_outputs(
        pairs=(
            ("build", "true" if decision.build else "false"),
            ("reason", decision.reason),
        ),
    )
    return 0


def _run_verdict() -> int:
    """Judge the build from the job results in the environment.

    Returns:
        0 when the result check passes, 1 otherwise.
    """
    verdict = judge(
        changes_result=os.environ.get("CHANGES_RESULT", ""),
        build_decision=os.environ.get("BUILD_DECISION", ""),
        build_result=os.environ.get("BUILD_RESULT", ""),
    )
    if verdict.passed:
        print(verdict.message)
        return 0
    print(f"::error::{verdict.message}")
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    """Run one subcommand.

    Args:
        argv: Command-line arguments without the program name.

    Returns:
        Process exit code.
    """
    parser = argparse.ArgumentParser(
        description="Decide and judge the pull-request binary build (#3071).",
    )
    parser.add_argument("command", choices=("classify", "verdict"))
    args = parser.parse_args(argv)
    if args.command == "classify":
        return _run_classify()
    return _run_verdict()


if __name__ == "__main__":
    sys.exit(main())
