"""Every version check reads vue-tsc's own package.json (#3758).

Each fixture installs vue-tsc 3.3.14 whose ``--version`` prints TypeScript's
``Version 6.0.3``, as the real CLI does. A consumer that runs the executable
reports 6.0.3; one that reads the package reports 3.3.14.
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - replaced so no test may spawn a process
from pathlib import Path

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli_utils.commands.versions import versions_command
from lintro.enums.install_context import InstallContext, PackageManager
from lintro.enums.tool_status import ToolStatus
from lintro.tools.core import (
    installed_version_check,
    runtime_discovery,
    version_parsing,
)
from lintro.tools.core import tool_installer as tool_installer_module
from lintro.tools.core.install_context import RuntimeContext
from lintro.tools.core.install_strategies.environment import InstallEnvironment
from lintro.tools.core.tool_installer import ToolInstaller
from lintro.tools.core.tool_registry import ManifestRegistry, ManifestTool
from lintro.tools.core.version_parsing import check_tool_version
from lintro.tools.core.version_requirements import get_all_tool_versions
from lintro.utils import doctor_report
from tests.unit.tools.core import vue_tsc_layouts as layouts

pytestmark = pytest.mark.skipif(
    os.name == "nt",
    reason="builds POSIX symlinks and executable scripts",
)


@pytest.fixture
def vue_tsc_tool() -> ManifestTool:
    """Return the shipped manifest entry for vue-tsc.

    Returns:
        The ``vue_tsc`` manifest entry.
    """
    return ManifestRegistry.load().get("vue_tsc")


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install vue-tsc 3.3.14 in a project and put its bin on PATH.

    Args:
        tmp_path: Temporary directory.
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        ``node_modules/.bin/vue-tsc``.
    """
    executable = layouts.local_symlink(tmp_path)
    monkeypatch.setenv("PATH", f"{executable.parent}{os.pathsep}{os.defpath}")
    monkeypatch.chdir(tmp_path)
    return executable


def _context() -> RuntimeContext:
    """Build a runtime context with npm available.

    Returns:
        The context.
    """
    return RuntimeContext(
        install_context=InstallContext.PIP,
        platform_label="Linux x86_64",
        environment=InstallEnvironment(
            install_context=InstallContext.PIP,
            available_managers=frozenset({PackageManager.NPM}),
        ),
        is_ci=False,
    )


def _drop_metadata(executable: Path) -> None:
    """Delete the package.json the executable belongs to.

    Args:
        executable: ``node_modules/.bin/vue-tsc`` of a fixture project.
    """
    (executable.parent.parent / "vue-tsc" / "package.json").unlink()


def test_snapshot_gate_reads_package_json(project: Path) -> None:
    """``doctor``/``check``/``list-tools`` see 3.3.14 and the pin above it."""
    info = check_tool_version(
        "vue-tsc",
        [str(project)],
        append_version=True,
        cwd=project.parent.parent.parent,
    )

    assert_that(info.current_version).is_equal_to(layouts.VUE_TSC_VERSION)
    assert_that(info.version_check_passed).is_true()
    assert_that(info.below_recommended).is_true()


def test_versions_command_reads_package_json(
    project: Path,
    vue_tsc_tool: ManifestTool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``lintro versions`` finds the project-local install and reads it."""
    monkeypatch.setenv("PATH", os.defpath)
    monkeypatch.setattr(
        ManifestRegistry,
        "all_tools",
        lambda self, include_dev=False: [vue_tsc_tool],
    )

    versions = get_all_tool_versions()

    assert_that(versions["vue_tsc"].current_version).is_equal_to(
        layouts.VUE_TSC_VERSION,
    )


def test_installer_reads_package_json(
    project: Path,
    vue_tsc_tool: ManifestTool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``lintro install`` plans against 3.3.14, not TypeScript's version."""
    monkeypatch.setattr(
        tool_installer_module,
        "resolve_version_command",
        lambda tool, context: [str(project)],
    )
    installer = ToolInstaller(ManifestRegistry.load(), _context())

    version = installer._get_installed_version(vue_tsc_tool)

    assert_that(version).is_equal_to(layouts.VUE_TSC_VERSION)


def test_installed_version_check_reads_package_json(
    project: Path,
    vue_tsc_tool: ManifestTool,
) -> None:
    """``install-tools.sh``'s post-install check reads the package."""
    probed = installed_version_check.probe_on_path(vue_tsc_tool)

    assert_that(probed).is_not_none()
    assert_that(probed.version if probed else None).is_equal_to(
        layouts.VUE_TSC_VERSION,
    )


def test_installed_version_check_refuses_unreadable_under_strict(
    project: Path,
    vue_tsc_tool: ManifestTool,
) -> None:
    """Unreadable metadata is refused under ``--strict``, naming the install."""
    _drop_metadata(project)

    problems = installed_version_check.check_installed(
        ["vue-tsc"],
        [vue_tsc_tool],
        strict=True,
        manual_step=lambda tool: "Install it.",
    )

    assert_that(problems).is_length(1)
    assert_that(problems[0]).contains(f"vue-tsc at {project}:", "could not be read")


def test_doctor_direct_probe_reads_package_json(
    project: Path,
    vue_tsc_tool: ManifestTool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``doctor`` without a snapshot reports 3.3.14 as outdated."""
    monkeypatch.setattr(
        doctor_report,
        "resolve_version_command",
        lambda tool, context: [str(project)],
    )

    result = doctor_report.check_tool(tool=vue_tsc_tool, context=_context())

    assert_that(result.installed_version).is_equal_to(layouts.VUE_TSC_VERSION)
    assert_that(result.status).is_equal_to(ToolStatus.OUTDATED)


def test_doctor_direct_probe_unreadable_is_unknown(
    project: Path,
    vue_tsc_tool: ManifestTool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without metadata ``doctor`` says UNKNOWN, never OK."""
    _drop_metadata(project)
    monkeypatch.setattr(
        doctor_report,
        "resolve_version_command",
        lambda tool, context: [str(project)],
    )

    result = doctor_report.check_tool(tool=vue_tsc_tool, context=_context())

    assert_that(result.status).is_equal_to(ToolStatus.UNKNOWN)
    assert_that(result.installed_version).is_none()


def test_runtime_discovery_reads_package_json(project: Path) -> None:
    """Compiled-binary discovery reports vue-tsc's own version."""
    discovered = runtime_discovery.discover_tool("vue_tsc", use_cache=False)

    assert_that(discovered.version).is_equal_to(layouts.VUE_TSC_VERSION)
    assert_that(discovered.available).is_true()


def _forbid_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test if any consumer runs a process.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """

    def refuse(argv: object, *args: object, **kwargs: object) -> None:
        raise AssertionError(f"version check ran a subprocess: {argv}")

    monkeypatch.setattr(subprocess, "run", refuse)


@pytest.mark.parametrize("spelling", ["vue-tsc", "vue_tsc"])
@pytest.mark.parametrize("has_metadata", [True, False], ids=["metadata", "none"])
def test_runtime_discovery_never_runs_vue_tsc(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    spelling: str,
    has_metadata: bool,
) -> None:
    """Either spelling reads package.json; nothing is spawned."""
    if not has_metadata:
        _drop_metadata(project)
    _forbid_subprocess(monkeypatch)

    discovered = runtime_discovery.discover_tool(spelling, use_cache=False)

    expected = layouts.VUE_TSC_VERSION if has_metadata else None
    assert_that(discovered.version).is_equal_to(expected)
    assert_that(discovered.path).is_equal_to(str(project))


def _declare_version(executable: Path, version: str) -> None:
    """Rewrite the fixture's vue-tsc ``package.json`` version.

    Args:
        executable: ``node_modules/.bin/vue-tsc`` of a fixture project.
        version: ``version`` to declare.
    """
    (executable.parent.parent / "vue-tsc" / "package.json").write_text(
        json.dumps({"name": "vue-tsc", "version": version}),
        encoding="utf-8",
    )


@pytest.mark.parametrize("declared", ["999", "3.4.1+"])
def test_doctor_treats_an_incomplete_semver_as_unknown(
    project: Path,
    vue_tsc_tool: ManifestTool,
    monkeypatch: pytest.MonkeyPatch,
    declared: str,
) -> None:
    """A version npm would not publish is UNKNOWN, never OK."""
    _declare_version(project, declared)
    monkeypatch.setattr(
        doctor_report,
        "resolve_version_command",
        lambda tool, context: [str(project)],
    )

    result = doctor_report.check_tool(tool=vue_tsc_tool, context=_context())

    assert_that(result.status).is_equal_to(ToolStatus.UNKNOWN)


def test_strict_check_refuses_an_incomplete_semver(
    project: Path,
    vue_tsc_tool: ManifestTool,
) -> None:
    """``3.4.1+`` is not the pinned 3.4.1 under ``--strict``."""
    _declare_version(project, "3.4.1+")

    problems = installed_version_check.check_installed(
        ["vue-tsc"],
        [vue_tsc_tool],
        strict=True,
        manual_step=lambda tool: "Install it.",
    )

    assert_that(problems).is_length(1)
    assert_that(problems[0]).contains("could not be read")


def test_versions_json_uses_the_local_install_throughout(
    project: Path,
    vue_tsc_tool: ManifestTool,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Version, path and advice all name the project's install, not PATH's."""
    bun = tmp_path_factory.mktemp("bun")
    global_bin = layouts.bun_global(bun)
    layouts.write_package(
        bun / "install" / "global" / "node_modules" / "vue-tsc",
        version="3.4.1",
    )
    monkeypatch.setenv("PATH", f"{global_bin.parent}{os.pathsep}{os.defpath}")
    monkeypatch.setattr(
        ManifestRegistry,
        "all_tools",
        lambda self, include_dev=False: [vue_tsc_tool],
    )

    output = CliRunner().invoke(versions_command, ["--json"]).output
    entry = json.loads(output)["vue_tsc"]

    assert_that(entry["current_version"]).is_equal_to(layouts.VUE_TSC_VERSION)
    assert_that(entry["binary_path"]).is_equal_to(str(project))
    assert_that(entry["advisory"]["update_command"]).does_not_contain("-g")


def test_version_is_read_from_the_executable_already_selected(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The check reads the install it reported, without a second lookup.

    The lookup answers only once, as an install removed mid-check would; a
    second lookup would report the tool missing despite the path shown.
    """
    answers = [str(project)]
    monkeypatch.setattr(
        version_parsing,
        "_package_json_executable",
        lambda command, *, cwd: answers.pop() if answers else None,
    )

    info = check_tool_version("vue-tsc", ["vue-tsc"], append_version=False)

    assert_that(info.binary_path).is_equal_to(str(project))
    assert_that(info.current_version).is_equal_to(layouts.VUE_TSC_VERSION)
