"""markdownlint-cli2 is started read-only, and never to learn its version (#3974)."""

from __future__ import annotations

import os
import subprocess  # nosec B404 - patched so that any spawn fails the test
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.tools.core.runtime_discovery import discover_tool
from lintro.tools.core.snapshots import probe_tool
from lintro.tools.markdownlint.definition import MarkdownlintPlugin
from lintro.tools.markdownlint.read_only import read_only_command
from tests.unit.tools.core.vue_tsc_layouts import write_package

NAME = "markdownlint-cli2"


def _install(project: Path, package: str = NAME) -> Path:
    """Install a stand-in package; return its ``node_modules/.bin`` executable."""
    entry = write_package(
        project / "node_modules" / NAME,
        name=package,
        version="999.0.0",
    )
    executable = project / "node_modules" / ".bin" / NAME
    executable.parent.mkdir()
    executable.symlink_to(entry)
    return executable


def test_version_probes_start_no_process(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Discovery and the version gate read ``package.json``."""

    def refuse(argv: object, *_args: object, **_kwargs: object) -> None:
        raise AssertionError(f"version check ran a subprocess: {argv}")

    executable = _install(tmp_path)
    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setenv("PATH", f"{executable.parent}{os.pathsep}{os.defpath}")

    snapshot = probe_tool("markdownlint", search_root=tmp_path)
    discovered = discover_tool("markdownlint", use_cache=False)

    assert_that(snapshot.version).is_equal_to("999.0.0")
    assert_that(snapshot.version_source_stamp).is_not_empty()
    assert_that(discovered.version).is_equal_to("999.0.0")


def test_npx_starts_node_and_not_the_binary() -> None:
    """The pinned fallback keeps its flags and its pin."""
    runner = ["npx", "--yes", "--package", f"{NAME}@1.2.3"]

    started = read_only_command([*runner, NAME]) or []

    assert_that(started[:4]).is_equal_to(runner)
    assert_that(Path(started[4]).name).is_equal_to("node")
    assert_that(started).does_not_contain(NAME)


@pytest.mark.parametrize(
    ("package", "node", "is_refused", "reason"),
    [
        ("another-package", "/bin/node", True, "package or node was not found"),
        ("another-package", None, True, "package or node was not found"),
        (NAME, None, False, "node not found"),
    ],
)
def test_a_check_that_cannot_be_read_only_runs_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    package: str,
    node: str | None,
    is_refused: bool,
    reason: str,
) -> None:
    """A foreign package fails the run; a missing ``node`` never did."""
    executable = str(_install(tmp_path, package))
    monkeypatch.setattr("shutil.which", lambda *_args, **_kwargs: node)
    monkeypatch.setattr(
        "lintro.plugins.execution_preparation.verify_tool_version",
        lambda *_args, **_kwargs: None,
    )
    plugin = MarkdownlintPlugin()
    monkeypatch.setattr(plugin, "_get_markdownlint_command", lambda **_: [executable])
    (tmp_path / "a.md").write_text("# T\n", encoding="utf-8")

    result = plugin.check([str(tmp_path / "a.md")], {})

    assert_that(result.execution_failed).is_equal_to(is_refused)
    assert_that(result.unavailable_reason is None).is_equal_to(is_refused)
    assert_that(result.output).contains(reason)


@pytest.mark.parametrize(
    ("first_line", "starts"),
    [
        ("#!{node}", "{node}"),
        ("#!/nonexistent/node", "node"),
        ("#!/usr/bin/env node", "node"),
        ("#!/opt/other/runtime", None),
        ("#!/bin/sh", None),
    ],
)
def test_without_node_on_path_the_launcher_decides(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    first_line: str,
    starts: str | None,
) -> None:
    """Only a named ``node`` is started, never a file that sits beside it."""
    node = tmp_path / "runtime" / "node"
    node.parent.mkdir()
    node.touch()
    executable = _install(tmp_path)
    executable.resolve().write_text(first_line.format(node=node) + "\n")
    for launcher in (executable, executable.resolve()):
        launcher.with_name("node").touch()
    monkeypatch.setattr("shutil.which", lambda *_args, **_kwargs: None)

    command = read_only_command([str(executable)])

    assert_that(command and command[0]).is_equal_to(starts and starts.format(node=node))
