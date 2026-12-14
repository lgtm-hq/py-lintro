"""``lintro install commitlint`` end to end, through the CLI (#3621).

A stand-in package manager (``npm`` or ``bun``) records each call's argv and
working directory, then behaves like the real one closely enough to be
checked: a global add writes the packages into that manager's global layout
and links the executable onto PATH; a project add writes them into
``node_modules``, links ``node_modules/.bin`` and records the specs as
devDependencies in ``package.json``; a bare restore installs what
``package.json`` declares. Every test drives the real ``install`` command,
including its ``--global`` and ``--upgrade`` flags.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess  # nosec B404 - runs the test's own stub with shell=False
import sys
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli_utils.commands.install import install_command
from lintro.tools.core.manifest_models import ManifestTool
from lintro.tools.core.tool_registry import ManifestRegistry

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="POSIX executables and symlinks",
)

_CLI = "@commitlint/cli"
_PRESET = "@commitlint/config-conventional"

_STUB = """
import json
import os
import sys
from pathlib import Path

manager = Path(sys.argv[0]).name
args = sys.argv[1:]
if args in (["root", "-g"], ["pm", "ls", "-g"]):
    with open(os.environ["STUB_LOG"] + ".queries", "a", encoding="utf-8") as log:
        log.write(json.dumps({"manager": manager, "argv": args}) + "\\n")
    if os.environ.get("STUB_NO_ROOT"):
        sys.exit(1)
    prefix = Path(os.environ["STUB_GLOBAL"])
    if manager == "bun":
        print(f"{prefix / 'install' / 'global'} node_modules (0 installed)")
    else:
        print(prefix / "lib" / "node_modules")
    sys.exit(0)
with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"manager": manager, "cwd": os.getcwd(), "argv": args}))
    log.write("\\n")
specs = [arg for arg in args[1:] if not arg.startswith("-")]
if "-g" in args:
    prefix = Path(os.environ["STUB_GLOBAL"])
    layout = "install/global/node_modules" if manager == "bun" else "lib/node_modules"
    modules = prefix / layout
    bindir = prefix / "bin"
else:
    project = Path.cwd()
    modules = project / "node_modules"
    bindir = modules / ".bin"
    manifest_path = project / "package.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    declared = dict(manifest.get("devDependencies", {}))
    if specs:
        for spec in specs:
            name, _, version = spec.rpartition("@")
            declared[name] = version
        manifest["devDependencies"] = declared
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    specs = [f"{name}@{spec.lstrip('^~')}" for name, spec in declared.items()]
for spec in specs:
    name, _, version = spec.rpartition("@")
    if name == os.environ.get("STUB_SKIP"):
        continue
    package = modules.joinpath(*name.split("/"))
    package.mkdir(parents=True, exist_ok=True)
    (package / "package.json").write_text(
        json.dumps({"name": name, "version": version}),
        encoding="utf-8",
    )
    binary = {
        "@commitlint/cli": "commitlint",
        "prettier": "prettier",
        "html-validate": "html-validate",
    }.get(name)
    if binary is not None:
        cli = package / "cli.js"
        cli.write_text(f"#!/bin/sh\\necho {version}\\n", encoding="utf-8")
        cli.chmod(0o755)
        bindir.mkdir(parents=True, exist_ok=True)
        link = bindir / binary
        if link.is_symlink() or link.exists():
            link.unlink()
        link.symlink_to(cli)
"""


@dataclass(frozen=True)
class _Sandbox:
    """A project, a fake global prefix and stub package managers.

    Attributes:
        project: Node project root (a git repository).
        workdir: Subdirectory of the project the CLI runs from.
        global_prefix: Directory the stubs treat as the global prefix.
        log: File the stubs append one JSON line per call to.
        tool: The shipped commitlint manifest entry.
    """

    project: Path
    workdir: Path
    global_prefix: Path
    log: Path
    tool: ManifestTool

    @property
    def cli_spec(self) -> str:
        """Return the pinned ``@commitlint/cli`` spec."""
        return f"{_CLI}@{self.tool.version}"

    @property
    def preset_spec(self) -> str:
        """Return the pinned preset spec."""
        return f"{_PRESET}@{self.preset_pin}"

    @property
    def preset_pin(self) -> str:
        """Return lintro's pin of the preset."""
        return next(c.version for c in self.tool.companions if c.package == _PRESET)

    def calls(self) -> list[dict[str, object]]:
        """Return the recorded package-manager calls, oldest first.

        Returns:
            One ``{"manager", "cwd", "argv"}`` mapping per call.
        """
        if not self.log.exists():
            return []
        lines = self.log.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    def root_queries(self) -> list[list[str]]:
        """Return the argv of every global-directory query, oldest first.

        Returns:
            One argv per ``npm root -g`` or ``bun pm ls -g`` call.
        """
        queries = self.log.with_name(f"{self.log.name}.queries")
        if not queries.exists():
            return []
        lines = queries.read_text(encoding="utf-8").splitlines()
        return [json.loads(line)["argv"] for line in lines]

    def run_manager(self, manager: str, *args: str) -> None:
        """Run a stub directly, to set up what is already installed.

        Args:
            manager: ``npm`` or ``bun``.
            *args: Arguments for the stub.
        """
        subprocess.run(  # nosec B603 - the test's own stub, fixed argv
            [str(self.global_prefix.parent / "stubs" / manager), *args],
            check=True,
            cwd=self.project,
        )
        self.log.unlink()

    def declare(self, dev_dependencies: dict[str, str]) -> None:
        """Write the project's devDependencies.

        Args:
            dev_dependencies: Package name to declared spec.
        """
        manifest = {"name": "demo", "devDependencies": dev_dependencies}
        (self.project / "package.json").write_text(
            json.dumps(manifest),
            encoding="utf-8",
        )

    def package_json(self) -> dict[str, object]:
        """Return the project's parsed package.json.

        Returns:
            The manifest.
        """
        data: dict[str, object] = json.loads(
            (self.project / "package.json").read_text(encoding="utf-8"),
        )
        return data


@pytest.fixture
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Sandbox:
    """Build the sandbox and point PATH and HOME at it.

    Args:
        tmp_path: Temporary directory provided by pytest.
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The sandbox.
    """
    project = tmp_path / "repo"
    (project / ".git").mkdir(parents=True)
    (project / "package.json").write_text('{"name": "demo"}', encoding="utf-8")
    (project / "package-lock.json").write_text("{}\n", encoding="utf-8")
    (project / "bun.lock").write_text("lock\n", encoding="utf-8")
    workdir = project / "packages" / "app"
    workdir.mkdir(parents=True)
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    for manager in ("npm", "bun"):
        stub = stubs / manager
        stub.write_text(f"#!{sys.executable}\n{_STUB}", encoding="utf-8")
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    global_prefix = tmp_path / "global"
    log = tmp_path / "calls.jsonl"
    path = [str(global_prefix / "bin"), str(stubs), "/usr/bin", "/bin"]
    monkeypatch.setenv("PATH", os.pathsep.join(path))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("STUB_GLOBAL", str(global_prefix))
    monkeypatch.setenv("STUB_LOG", str(log))
    monkeypatch.chdir(workdir)
    return _Sandbox(
        project=project,
        workdir=workdir,
        global_prefix=global_prefix,
        log=log,
        tool=ManifestRegistry.load().get("commitlint"),
    )


def _install(manager: str, *flags: str) -> tuple[int, str]:
    """Run ``lintro install commitlint`` through the CLI.

    Args:
        manager: Node package manager to force.
        *flags: Extra flags such as ``--global`` or ``--upgrade``.

    Returns:
        The exit code and the output.
    """
    result = CliRunner().invoke(
        install_command,
        ["commitlint", "--yes", "--node-package-manager", manager, *flags],
    )
    return result.exit_code, result.output


def _global_modules(sandbox: _Sandbox, manager: str) -> Path:
    """Return the stub manager's global ``node_modules``.

    Args:
        sandbox: The sandbox.
        manager: ``npm`` or ``bun``.

    Returns:
        The directory.
    """
    layout = "install/global/node_modules" if manager == "bun" else "lib/node_modules"
    return sandbox.global_prefix / layout


def _installed(modules: Path, package: str) -> str | None:
    """Return the version of *package* installed under *modules*.

    Args:
        modules: A ``node_modules`` directory.
        package: Package name.

    Returns:
        The version, or None when the package is absent.
    """
    manifest = modules.joinpath(*package.split("/"), "package.json")
    if not manifest.exists():
        return None
    version: str = json.loads(manifest.read_text(encoding="utf-8"))["version"]
    return version


def _lower_minimum(
    monkeypatch: pytest.MonkeyPatch,
    minimum: str,
    tool_name: str = "commitlint",
) -> None:
    """Make the registry the CLI loads accept a tool from *minimum* up.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        minimum: The minimum version to set.
        tool_name: Manifest name of the tool.
    """
    real = ManifestRegistry.load()
    tools = {tool.name: tool for tool in real.all_tools(include_dev=True)}
    tools[tool_name] = replace(real.get(tool_name), min_version=minimum)
    patched = ManifestRegistry(
        tools=tools,
        language_map=real.language_map,
        profiles=real.profiles,
    )
    monkeypatch.setattr(ManifestRegistry, "load", classmethod(lambda _cls: patched))


def _set_installed(modules: Path, package: str, version: str) -> None:
    """Change the version a ``node_modules`` directory reports for *package*.

    Args:
        modules: A ``node_modules`` directory.
        package: Package name.
        version: Version to report.
    """
    manifest = modules.joinpath(*package.split("/"), "package.json")
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(
        json.dumps({"name": package, "version": version}),
        encoding="utf-8",
    )


_GLOBAL_ADD = {"npm": ["install", "-g"], "bun": ["add", "-g"]}
_DEV_ADD = {"npm": ["install", "-D"], "bun": ["add", "-D"]}

_MANAGERS = pytest.mark.parametrize("manager", ["npm", "bun"])


# ---------------------------------------------------------------------------
# Fresh install
# ---------------------------------------------------------------------------


@_MANAGERS
def test_global_flag_installs_both_pins_and_leaves_the_project_alone(
    sandbox: _Sandbox,
    manager: str,
) -> None:
    """``--global`` adds the CLI and preset globally and writes nothing local.

    Args:
        sandbox: The sandbox.
        manager: Package manager under test.
    """
    before = {p.name: p.read_bytes() for p in sandbox.project.iterdir() if p.is_file()}

    code, output = _install(manager, "--global")

    assert_that(code).described_as(output).is_equal_to(0)
    assert_that(sandbox.calls()).is_equal_to(
        [
            {
                "manager": manager,
                "cwd": str(sandbox.workdir),
                "argv": [*_GLOBAL_ADD[manager], sandbox.cli_spec, sandbox.preset_spec],
            },
        ],
    )
    modules = _global_modules(sandbox, manager)
    assert_that(_installed(modules, _PRESET)).is_equal_to(sandbox.preset_pin)
    after = {p.name: p.read_bytes() for p in sandbox.project.iterdir() if p.is_file()}
    assert_that(after).is_equal_to(before)
    assert_that((sandbox.project / "node_modules").exists()).is_false()


@_MANAGERS
def test_project_install_adds_both_pins_from_the_project_root(
    sandbox: _Sandbox,
    manager: str,
) -> None:
    """Without ``--global`` both pins become devDependencies of the project.

    The command runs in the detected project root, not the nested directory
    lintro was started from, and the plan names what it adds.

    Args:
        sandbox: The sandbox.
        manager: Package manager under test.
    """
    code, output = _install(manager)

    assert_that(code).described_as(output).is_equal_to(0)
    assert_that(sandbox.calls()).is_equal_to(
        [
            {
                "manager": manager,
                "cwd": str(sandbox.project),
                "argv": [*_DEV_ADD[manager], sandbox.cli_spec, sandbox.preset_spec],
            },
        ],
    )
    assert_that(sandbox.package_json()["devDependencies"]).is_equal_to(
        {_CLI: sandbox.tool.version, _PRESET: sandbox.preset_pin},
    )
    assert_that(output).contains(f"adds {sandbox.preset_spec} to devDependencies")


# ---------------------------------------------------------------------------
# The CLI is installed, the preset is not (or is at another version)
# ---------------------------------------------------------------------------


@_MANAGERS
@pytest.mark.parametrize("flags", [(), ("--upgrade",)], ids=["install", "upgrade"])
@pytest.mark.parametrize("preset", [None, "1.0.0"], ids=["missing", "other-version"])
def test_global_cli_at_pin_still_brings_the_preset_to_pin(
    sandbox: _Sandbox,
    manager: str,
    flags: tuple[str, ...],
    preset: str | None,
) -> None:
    """An installed CLI does not hide a missing or outdated global preset.

    Args:
        sandbox: The sandbox.
        manager: Package manager under test.
        flags: Extra CLI flags.
        preset: Preset version installed beforehand, or None for none.
    """
    sandbox.run_manager(manager, *_GLOBAL_ADD[manager], sandbox.cli_spec)
    if preset is not None:
        sandbox.run_manager(manager, *_GLOBAL_ADD[manager], f"{_PRESET}@{preset}")

    code, output = _install(manager, "--global", *flags)

    assert_that(code).described_as(output).is_equal_to(0)
    assert_that(output).does_not_contain("already installed")
    assert_that([call["argv"] for call in sandbox.calls()]).is_equal_to(
        [[*_GLOBAL_ADD[manager], sandbox.preset_spec]],
    )
    modules = _global_modules(sandbox, manager)
    assert_that(_installed(modules, _PRESET)).is_equal_to(sandbox.preset_pin)
    rerun_code, rerun = _install(manager, "--global", *flags)
    assert_that(rerun_code).is_equal_to(0)
    assert_that(rerun).contains("All tools are already installed")


@pytest.mark.parametrize("flags", [(), ("--upgrade",)], ids=["install", "upgrade"])
def test_project_cli_at_pin_adds_the_missing_preset(
    sandbox: _Sandbox,
    flags: tuple[str, ...],
) -> None:
    """A project that has the CLI but not the preset gets the preset added.

    Args:
        sandbox: The sandbox.
        flags: Extra CLI flags.
    """
    sandbox.run_manager("npm", *_DEV_ADD["npm"], sandbox.cli_spec)

    code, output = _install("npm", *flags)

    assert_that(code).described_as(output).is_equal_to(0)
    assert_that(sandbox.calls()).is_equal_to(
        [
            {
                "manager": "npm",
                "cwd": str(sandbox.project),
                "argv": [*_DEV_ADD["npm"], sandbox.preset_spec],
            },
        ],
    )
    assert_that(output).contains(f"adds {sandbox.preset_spec} to devDependencies")
    modules = sandbox.project / "node_modules"
    assert_that(_installed(modules, _PRESET)).is_equal_to(sandbox.preset_pin)


# ---------------------------------------------------------------------------
# The project declares the CLI but not the preset
# ---------------------------------------------------------------------------


@_MANAGERS
@pytest.mark.parametrize("flags", [(), ("--upgrade",)], ids=["install", "upgrade"])
@pytest.mark.parametrize("cli_installed", [False, True], ids=["fresh", "restored"])
def test_declared_cli_gets_the_undeclared_preset_added(
    sandbox: _Sandbox,
    manager: str,
    flags: tuple[str, ...],
    cli_installed: bool,
) -> None:
    """The preset is added at its pin; the CLI declaration is left alone.

    Install and ``--upgrade`` plan the same command, whether or not the
    declared CLI is already installed: the add also restores the declared
    dependencies.

    Args:
        sandbox: The sandbox.
        manager: Package manager under test.
        flags: Extra CLI flags.
        cli_installed: Whether the declared CLI was restored beforehand.
    """
    sandbox.declare({_CLI: sandbox.tool.version})
    if cli_installed:
        sandbox.run_manager(manager, "install")

    code, output = _install(manager, *flags)

    assert_that(code).described_as(output).is_equal_to(0)
    assert_that(sandbox.calls()).is_equal_to(
        [
            {
                "manager": manager,
                "cwd": str(sandbox.project),
                "argv": [*_DEV_ADD[manager], sandbox.preset_spec],
            },
        ],
    )
    assert_that(output).contains(f"adds {sandbox.preset_spec} to devDependencies")
    assert_that(sandbox.package_json()["devDependencies"]).is_equal_to(
        {_CLI: sandbox.tool.version, _PRESET: sandbox.preset_pin},
    )


@pytest.mark.parametrize("flags", [(), ("--upgrade",)], ids=["install", "upgrade"])
def test_declared_preset_keeps_the_project_pin(
    sandbox: _Sandbox,
    flags: tuple[str, ...],
) -> None:
    """A preset the project declares is restored at its own pin, never re-pinned.

    Args:
        sandbox: The sandbox.
        flags: Extra CLI flags.
    """
    sandbox.declare({_CLI: sandbox.tool.version, _PRESET: "1.0.0"})
    before = (sandbox.project / "package.json").read_bytes()

    code, output = _install("npm", *flags)

    assert_that(code).described_as(output).is_equal_to(0)
    assert_that([call["argv"] for call in sandbox.calls()]).is_equal_to([["install"]])
    assert_that((sandbox.project / "package.json").read_bytes()).is_equal_to(before)
    modules = sandbox.project / "node_modules"
    assert_that(_installed(modules, _PRESET)).is_equal_to("1.0.0")
    assert_that(output).does_not_contain("to devDependencies")


# ---------------------------------------------------------------------------
# Companion state is read from the requested target only
# ---------------------------------------------------------------------------


@_MANAGERS
def test_project_packages_do_not_satisfy_a_global_install(
    sandbox: _Sandbox,
    manager: str,
) -> None:
    """``--global`` with both pins only in the project still fills the global root.

    Only the preset's placement is asserted: which CLI the version probe
    finds under ``--global`` is outside this check.

    Args:
        sandbox: The sandbox.
        manager: Package manager under test.
    """
    sandbox.run_manager(manager, *_DEV_ADD[manager], sandbox.cli_spec)
    sandbox.run_manager(manager, *_DEV_ADD[manager], sandbox.preset_spec)

    code, output = _install(manager, "--global")

    assert_that(code).described_as(output).is_equal_to(0)
    assert_that(output).does_not_contain("already installed")
    calls = sandbox.calls()
    assert_that(calls).is_length(1)
    assert_that(calls[0]["argv"]).starts_with(_GLOBAL_ADD[manager][0])
    assert_that(calls[0]["argv"]).contains(_GLOBAL_ADD[manager][1])
    assert_that(calls[0]["argv"]).contains(sandbox.preset_spec)
    modules = _global_modules(sandbox, manager)
    assert_that(_installed(modules, _PRESET)).is_equal_to(sandbox.preset_pin)


@_MANAGERS
def test_global_packages_do_not_satisfy_a_project_install(
    sandbox: _Sandbox,
    manager: str,
) -> None:
    """A project install with both pins only in the global root adds the preset.

    Args:
        sandbox: The sandbox.
        manager: Package manager under test.
    """
    sandbox.run_manager(
        manager,
        *_GLOBAL_ADD[manager],
        sandbox.cli_spec,
        sandbox.preset_spec,
    )

    code, output = _install(manager)

    assert_that(code).described_as(output).is_equal_to(0)
    assert_that(output).does_not_contain("already installed")
    assert_that(sandbox.calls()).is_equal_to(
        [
            {
                "manager": manager,
                "cwd": str(sandbox.project),
                "argv": [*_DEV_ADD[manager], sandbox.preset_spec],
            },
        ],
    )
    modules = sandbox.project / "node_modules"
    assert_that(_installed(modules, _PRESET)).is_equal_to(sandbox.preset_pin)


@_MANAGERS
def test_wrapper_outside_node_modules_reads_the_global_root(
    sandbox: _Sandbox,
    manager: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A launcher outside any ``node_modules`` does not hide the global pins.

    The Docker image runs commitlint through such a launcher. Both packages
    are at their pins in the global root, so two runs in a row report
    everything installed, and each plan asks the manager for its global
    directory once.

    Args:
        sandbox: The sandbox.
        manager: Package manager under test.
        tmp_path: Temporary directory provided by pytest.
        monkeypatch: Pytest monkeypatch fixture.
    """
    sandbox.run_manager(
        manager,
        *_GLOBAL_ADD[manager],
        sandbox.cli_spec,
        sandbox.preset_spec,
    )
    launchers = tmp_path / "launchers"
    launchers.mkdir()
    launcher = launchers / "commitlint"
    launcher.write_text(f"#!/bin/sh\necho {sandbox.tool.version}\n", encoding="utf-8")
    launcher.chmod(0o755)
    monkeypatch.setenv("PATH", f"{launchers}{os.pathsep}{os.environ['PATH']}")

    outputs = [_install(manager, "--global") for _ in range(2)]

    for code, output in outputs:
        assert_that(code).described_as(output).is_equal_to(0)
        assert_that(output).contains("All tools are already installed")
    assert_that(sandbox.calls()).is_empty()
    query = ["root", "-g"] if manager == "npm" else ["pm", "ls", "-g"]
    assert_that(sandbox.root_queries()).is_equal_to([query, query])


@_MANAGERS
def test_unknown_global_root_plans_the_companions_and_says_why(
    sandbox: _Sandbox,
    manager: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the manager cannot name its global root the preset is planned anyway.

    Args:
        sandbox: The sandbox.
        manager: Package manager under test.
        monkeypatch: Pytest monkeypatch fixture.
    """
    sandbox.run_manager(
        manager,
        *_GLOBAL_ADD[manager],
        sandbox.cli_spec,
        sandbox.preset_spec,
    )
    monkeypatch.setenv("STUB_NO_ROOT", "1")

    code, output = _install(manager, "--global")

    assert_that(code).described_as(output).is_equal_to(0)
    assert_that(output).contains(
        f"{manager} did not report its global package directory",
    )
    assert_that(sandbox.calls()).is_equal_to(
        [
            {
                "manager": manager,
                "cwd": str(sandbox.workdir),
                "argv": [*_GLOBAL_ADD[manager], sandbox.preset_spec],
            },
        ],
    )


# ---------------------------------------------------------------------------
# A declared CLI is never re-added at lintro's pin
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("flags", [(), ("--upgrade",)], ids=["install", "upgrade"])
def test_stale_declared_cli_is_restored_not_repinned(
    sandbox: _Sandbox,
    monkeypatch: pytest.MonkeyPatch,
    flags: tuple[str, ...],
) -> None:
    """A stale CLI declared at ``^<pin>`` keeps its declaration; the preset is added.

    The install case drops lintro's minimum above the stale version, so a
    plain install plans the same upgrade ``--upgrade`` does.

    Args:
        sandbox: The sandbox.
        monkeypatch: Pytest monkeypatch fixture.
        flags: Extra CLI flags.
    """
    sandbox.run_manager("npm", *_DEV_ADD["npm"], f"{_CLI}@1.0.0")
    sandbox.declare({_CLI: f"^{sandbox.tool.version}"})
    _lower_minimum(monkeypatch, "2.0.0")

    code, output = _install("npm", *flags)

    assert_that(code).described_as(output).is_equal_to(0)
    assert_that(sandbox.calls()).is_equal_to(
        [
            {
                "manager": "npm",
                "cwd": str(sandbox.project),
                "argv": [*_DEV_ADD["npm"], sandbox.preset_spec],
            },
        ],
    )
    assert_that(sandbox.package_json()["devDependencies"]).is_equal_to(
        {_CLI: f"^{sandbox.tool.version}", _PRESET: sandbox.preset_pin},
    )


# ---------------------------------------------------------------------------
# Known limits closed by #3644
# ---------------------------------------------------------------------------


def _flat(output: str) -> str:
    """Collapse the console's line wrapping so phrases can be matched.

    Args:
        output: CLI output.

    Returns:
        The output with every run of whitespace replaced by one space.
    """
    return " ".join(output.split())


@_MANAGERS
@pytest.mark.parametrize("flags", [(), ("--upgrade",)], ids=["install", "upgrade"])
def test_declared_preset_outside_its_declaration_is_restored(
    sandbox: _Sandbox,
    manager: str,
    flags: tuple[str, ...],
) -> None:
    """A declared preset at a version its declaration rejects is restored.

    The restore is the manager's own install, so the declaration is kept and
    the plan says why it runs.

    Args:
        sandbox: The sandbox.
        manager: Package manager under test.
        flags: Extra CLI flags.
    """
    sandbox.declare({_CLI: sandbox.tool.version, _PRESET: "1.0.0"})
    sandbox.run_manager(manager, "install")
    modules = sandbox.project / "node_modules"
    _set_installed(modules, _PRESET, "2.0.0")
    before = (sandbox.project / "package.json").read_bytes()

    code, output = _install(manager, *flags)

    assert_that(code).described_as(output).is_equal_to(0)
    assert_that(sandbox.calls()).is_equal_to(
        [{"manager": manager, "cwd": str(sandbox.project), "argv": ["install"]}],
    )
    assert_that(_flat(output)).contains(
        f"{_PRESET} 2.0.0 is installed but package.json declares 1.0.0",
    )
    assert_that(_installed(modules, _PRESET)).is_equal_to("1.0.0")
    assert_that((sandbox.project / "package.json").read_bytes()).is_equal_to(before)
    rerun_code, rerun = _install(manager, *flags)
    assert_that(rerun_code).is_equal_to(0)
    assert_that(rerun).contains("All tools are already installed")


@pytest.mark.parametrize("flags", [(), ("--upgrade",)], ids=["install", "upgrade"])
def test_declared_preset_inside_its_range_is_left_alone(
    sandbox: _Sandbox,
    flags: tuple[str, ...],
) -> None:
    """A declared preset the declaration admits needs no restore.

    Args:
        sandbox: The sandbox.
        flags: Extra CLI flags.
    """
    sandbox.declare({_CLI: sandbox.tool.version, _PRESET: "^1.0.0"})
    sandbox.run_manager("npm", "install")
    _set_installed(sandbox.project / "node_modules", _PRESET, "1.4.0")

    code, output = _install("npm", *flags)

    assert_that(code).described_as(output).is_equal_to(0)
    assert_that(output).contains("All tools are already installed")
    assert_that(sandbox.calls()).is_empty()


@_MANAGERS
@pytest.mark.parametrize("flags", [(), ("--upgrade",)], ids=["install", "upgrade"])
@pytest.mark.parametrize("cli_installed", [False, True], ids=["fresh", "restored"])
def test_cli_declared_at_another_version_keeps_it_and_gets_the_preset(
    sandbox: _Sandbox,
    monkeypatch: pytest.MonkeyPatch,
    manager: str,
    flags: tuple[str, ...],
    cli_installed: bool,
) -> None:
    """The project's CLI pin wins; the undeclared preset is added at lintro's pin.

    The declared version is above lintro's minimum and below its
    recommendation, so the difference is a note, not a failure, and a second
    run reports everything installed.

    Args:
        sandbox: The sandbox.
        monkeypatch: Pytest monkeypatch fixture.
        manager: Package manager under test.
        flags: Extra CLI flags.
        cli_installed: Whether the declared CLI was restored beforehand.
    """
    _lower_minimum(monkeypatch, "1.0.0")
    sandbox.declare({_CLI: "2.0.0"})
    if cli_installed:
        sandbox.run_manager(manager, "install")

    code, output = _install(manager, *flags)

    assert_that(code).described_as(output).is_equal_to(0)
    assert_that(sandbox.calls()).is_equal_to(
        [
            {
                "manager": manager,
                "cwd": str(sandbox.project),
                "argv": [*_DEV_ADD[manager], sandbox.preset_spec],
            },
        ],
    )
    assert_that(sandbox.package_json()["devDependencies"]).is_equal_to(
        {_CLI: "2.0.0", _PRESET: sandbox.preset_pin},
    )
    assert_that(_flat(output)).contains(
        f"this project declares {_CLI} 2.0.0 in package.json and lintro "
        f"recommends {sandbox.tool.version}; the project's pin is kept",
    )
    modules = sandbox.project / "node_modules"
    assert_that(_installed(modules, _CLI)).is_equal_to("2.0.0")
    rerun_code, rerun = _install(manager, *flags)
    assert_that(rerun_code).described_as(rerun).is_equal_to(0)
    assert_that(rerun).contains("All tools are already installed")
    assert_that(_flat(rerun)).contains("the project's pin is kept")


@pytest.mark.parametrize("flags", [(), ("--upgrade",)], ids=["install", "upgrade"])
def test_cli_declared_below_the_minimum_still_stops(
    sandbox: _Sandbox,
    flags: tuple[str, ...],
) -> None:
    """A declared CLI below lintro's minimum stops the run before any install.

    Restoring it would only end with a version lintro refuses to run, so
    nothing runs; the adopt command the hint offers brings the preset too.

    Args:
        sandbox: The sandbox.
        flags: Extra CLI flags.
    """
    sandbox.declare({_CLI: "1.0.0"})

    code, output = _install("npm", *flags)

    assert_that(code).is_equal_to(1)
    assert_that(sandbox.calls()).is_empty()
    assert_that(_flat(output)).contains(
        "declares 1.0.0 in package.json",
        f"npm install -D {sandbox.cli_spec} {sandbox.preset_spec}",
    )


@_MANAGERS
@pytest.mark.parametrize("flags", [(), ("--upgrade",)], ids=["install", "upgrade"])
def test_global_flag_installs_a_cli_only_the_project_has(
    sandbox: _Sandbox,
    manager: str,
    flags: tuple[str, ...],
) -> None:
    """A CLI found only in the project is missing from the global target.

    Args:
        sandbox: The sandbox.
        manager: Package manager under test.
        flags: Extra CLI flags.
    """
    sandbox.run_manager(manager, *_DEV_ADD[manager], sandbox.cli_spec)
    sandbox.run_manager(manager, *_DEV_ADD[manager], sandbox.preset_spec)

    code, output = _install(manager, "--global", *flags)

    assert_that(code).described_as(output).is_equal_to(0)
    assert_that(sandbox.calls()).is_equal_to(
        [
            {
                "manager": manager,
                "cwd": str(sandbox.workdir),
                "argv": [*_GLOBAL_ADD[manager], sandbox.cli_spec, sandbox.preset_spec],
            },
        ],
    )
    modules = _global_modules(sandbox, manager)
    assert_that(_installed(modules, _CLI)).is_equal_to(sandbox.tool.version)
    assert_that(_installed(modules, _PRESET)).is_equal_to(sandbox.preset_pin)
    rerun_code, rerun = _install(manager, "--global", *flags)
    assert_that(rerun_code).is_equal_to(0)
    assert_that(rerun).contains("All tools are already installed")


@_MANAGERS
def test_global_flag_installs_a_tool_without_companions_only_the_project_has(
    sandbox: _Sandbox,
    manager: str,
) -> None:
    """Prettier in the project only is installed globally, with no root query.

    A tool without companions never needs the manager's global directory.

    Args:
        sandbox: The sandbox.
        manager: Package manager under test.
    """
    pin = ManifestRegistry.load().get("prettier").version
    sandbox.run_manager(manager, *_DEV_ADD[manager], f"prettier@{pin}")

    result = CliRunner().invoke(
        install_command,
        ["prettier", "--yes", "--node-package-manager", manager, "--global"],
    )

    assert_that(result.exit_code).described_as(result.output).is_equal_to(0)
    assert_that([call["argv"] for call in sandbox.calls()]).is_equal_to(
        [[*_GLOBAL_ADD[manager], f"prettier@{pin}"]],
    )
    assert_that(sandbox.root_queries()).is_empty()


@_MANAGERS
def test_install_that_leaves_the_preset_out_is_reported_partial(
    sandbox: _Sandbox,
    manager: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A command that exits zero without the preset is not a success.

    Args:
        sandbox: The sandbox.
        manager: Package manager under test.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setenv("STUB_SKIP", _PRESET)

    code, output = _install(manager)

    assert_that(code).is_equal_to(1)
    assert_that(_flat(output)).contains(
        "PARTIAL",
        "the companion packages of commitlint are still not in place",
        f"{_DEV_ADD[manager][0]} {_DEV_ADD[manager][1]} {sandbox.preset_spec}",
    )
    assert_that(output).does_not_contain("All 1 tools installed")


# ---------------------------------------------------------------------------
# Review round 2 of PR #3721
# ---------------------------------------------------------------------------


_DRIFT = pytest.mark.parametrize(
    "drift",
    ["newer", "older"],
    ids=["installed-newer", "installed-older"],
)


@_MANAGERS
@pytest.mark.parametrize("flags", [(), ("--upgrade",)], ids=["install", "upgrade"])
@_DRIFT
def test_cli_installed_outside_the_project_pin_is_restored(
    sandbox: _Sandbox,
    monkeypatch: pytest.MonkeyPatch,
    manager: str,
    flags: tuple[str, ...],
    drift: str,
) -> None:
    """A CLI newer or older than the project's pin is restored to the pin.

    The newer case is the CLI and preset at lintro's own pins, which used to
    count as installed although the project declares another version.

    Args:
        sandbox: The sandbox.
        monkeypatch: Pytest monkeypatch fixture.
        manager: Package manager under test.
        flags: Extra CLI flags.
        drift: Whether the installed CLI is newer or older than the pin.
    """
    _lower_minimum(monkeypatch, "1.0.0")
    installed = sandbox.tool.version if drift == "newer" else "1.5.0"
    sandbox.run_manager(
        manager,
        *_DEV_ADD[manager],
        f"{_CLI}@{installed}",
        sandbox.preset_spec,
    )
    sandbox.declare({_CLI: "2.0.0"})

    code, output = _install(manager, *flags)

    assert_that(code).described_as(output).is_equal_to(0)
    assert_that(sandbox.calls()).is_equal_to(
        [
            {
                "manager": manager,
                "cwd": str(sandbox.project),
                "argv": [*_DEV_ADD[manager], sandbox.preset_spec],
            },
        ],
    )
    assert_that(_flat(output)).contains(
        f"{_CLI} {installed} is installed but package.json declares 2.0.0",
        "the project's pin is kept",
    )
    modules = sandbox.project / "node_modules"
    assert_that(_installed(modules, _CLI)).is_equal_to("2.0.0")
    assert_that(sandbox.package_json()["devDependencies"]).is_equal_to(
        {_CLI: "2.0.0", _PRESET: sandbox.preset_pin},
    )
    rerun_code, rerun = _install(manager, *flags)
    assert_that(rerun_code).described_as(rerun).is_equal_to(0)
    assert_that(rerun).contains("All tools are already installed")


@pytest.mark.parametrize("flags", [(), ("--upgrade",)], ids=["install", "upgrade"])
@_DRIFT
def test_tool_without_companions_outside_the_project_pin_is_restored(
    sandbox: _Sandbox,
    monkeypatch: pytest.MonkeyPatch,
    flags: tuple[str, ...],
    drift: str,
) -> None:
    """html-validate drifted either way from its declaration gets ``npm install``.

    Args:
        sandbox: The sandbox.
        monkeypatch: Pytest monkeypatch fixture.
        flags: Extra CLI flags.
        drift: Whether the installed version is newer or older than the pin.
    """
    _lower_minimum(monkeypatch, "1.0.0", tool_name="html_validate")
    pin = ManifestRegistry.load().get("html_validate").version
    installed = pin if drift == "newer" else "1.5.0"
    sandbox.run_manager("npm", *_DEV_ADD["npm"], f"html-validate@{installed}")
    sandbox.declare({"html-validate": "2.0.0"})

    result = CliRunner().invoke(
        install_command,
        ["html_validate", "--yes", "--node-package-manager", "npm", *flags],
    )

    assert_that(result.exit_code).described_as(result.output).is_equal_to(0)
    assert_that(sandbox.calls()).is_equal_to(
        [{"manager": "npm", "cwd": str(sandbox.project), "argv": ["install"]}],
    )
    modules = sandbox.project / "node_modules"
    assert_that(_installed(modules, "html-validate")).is_equal_to("2.0.0")
    assert_that(_flat(result.output)).contains(
        f"html-validate {installed} is installed but package.json declares 2.0.0",
    )


def _prepend_path(monkeypatch: pytest.MonkeyPatch, *entries: Path) -> None:
    """Put *entries* in front of PATH.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        *entries: Directories to search first.
    """
    path = os.pathsep.join([*map(str, entries), os.environ["PATH"]])
    monkeypatch.setenv("PATH", path)


@_MANAGERS
@pytest.mark.parametrize("flags", [(), ("--upgrade",)], ids=["install", "upgrade"])
def test_symlinked_alias_of_the_project_bin_is_not_a_global_install(
    sandbox: _Sandbox,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    manager: str,
    flags: tuple[str, ...],
) -> None:
    """A PATH alias of ``node_modules/.bin`` does not hide a missing global CLI.

    A broken link and a symlink loop ahead of it are skipped, not fatal.

    Args:
        sandbox: The sandbox.
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Temporary directory provided by pytest.
        manager: Package manager under test.
        flags: Extra CLI flags.
    """
    sandbox.run_manager(
        manager,
        *_DEV_ADD[manager],
        sandbox.cli_spec,
        sandbox.preset_spec,
    )
    alias = sandbox.project / "tools"
    alias.symlink_to(sandbox.project / "node_modules" / ".bin")
    broken = tmp_path / "broken"
    broken.symlink_to(tmp_path / "nowhere")
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    _prepend_path(monkeypatch, broken, loop, alias)

    code, output = _install(manager, "--global", *flags)

    assert_that(code).described_as(output).is_equal_to(0)
    assert_that(sandbox.calls()).is_equal_to(
        [
            {
                "manager": manager,
                "cwd": str(sandbox.workdir),
                "argv": [*_GLOBAL_ADD[manager], sandbox.cli_spec, sandbox.preset_spec],
            },
        ],
    )
    modules = _global_modules(sandbox, manager)
    assert_that(_installed(modules, _CLI)).is_equal_to(sandbox.tool.version)


@_MANAGERS
def test_global_cli_behind_a_symlinked_alias_still_counts(
    sandbox: _Sandbox,
    monkeypatch: pytest.MonkeyPatch,
    manager: str,
) -> None:
    """The search goes past the alias and finds the real global install.

    The global executable is itself a symlink into the global package
    directory, as npm and bun write it, and that still counts.

    Args:
        sandbox: The sandbox.
        monkeypatch: Pytest monkeypatch fixture.
        manager: Package manager under test.
    """
    sandbox.run_manager(manager, *_DEV_ADD[manager], sandbox.cli_spec)
    sandbox.run_manager(
        manager,
        *_GLOBAL_ADD[manager],
        sandbox.cli_spec,
        sandbox.preset_spec,
    )
    alias = sandbox.project / "tools"
    alias.symlink_to(sandbox.project / "node_modules" / ".bin")
    _prepend_path(monkeypatch, alias)

    code, output = _install(manager, "--global")

    assert_that(code).described_as(output).is_equal_to(0)
    assert_that(output).contains("All tools are already installed")
    assert_that(sandbox.calls()).is_empty()


def test_executable_linked_into_the_project_is_not_a_global_install(
    sandbox: _Sandbox,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A PATH executable that resolves into the project's packages is local.

    Args:
        sandbox: The sandbox.
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Temporary directory provided by pytest.
    """
    sandbox.run_manager("npm", *_DEV_ADD["npm"], sandbox.cli_spec)
    links = tmp_path / "links"
    links.mkdir()
    (links / "commitlint").symlink_to(
        sandbox.project / "node_modules" / ".bin" / "commitlint",
    )
    _prepend_path(monkeypatch, links)

    code, output = _install("npm", "--global")

    assert_that(code).described_as(output).is_equal_to(0)
    assert_that([call["argv"] for call in sandbox.calls()]).is_equal_to(
        [[*_GLOBAL_ADD["npm"], sandbox.cli_spec, sandbox.preset_spec]],
    )


# ---------------------------------------------------------------------------
# Review round 3 of PR #3721
# ---------------------------------------------------------------------------


def test_global_cli_on_a_relative_path_entry_counts(
    sandbox: _Sandbox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A global install found through a relative PATH entry is installed.

    Args:
        sandbox: The sandbox.
        monkeypatch: Pytest monkeypatch fixture.
    """
    sandbox.run_manager(
        "npm",
        *_GLOBAL_ADD["npm"],
        sandbox.cli_spec,
        sandbox.preset_spec,
    )
    relative = os.path.relpath(sandbox.global_prefix / "bin", sandbox.workdir)
    entries = os.environ["PATH"].split(os.pathsep)
    absolute = str(sandbox.global_prefix / "bin")
    monkeypatch.setenv(
        "PATH",
        os.pathsep.join(relative if e == absolute else e for e in entries),
    )

    code, output = _install("npm", "--global")

    assert_that(os.path.isabs(relative)).is_false()
    assert_that(code).described_as(output).is_equal_to(0)
    assert_that(output).contains("All tools are already installed")
    assert_that(sandbox.calls()).is_empty()


def _prettier_pinned_project(sandbox: _Sandbox) -> tuple[str, str]:
    """Declare prettier at lintro's own version with a newer one installed.

    Args:
        sandbox: The sandbox.

    Returns:
        lintro's prettier version and the newer installed version.
    """
    pin = ManifestRegistry.load().get("prettier").version
    newer = f"{int(pin.split('.')[0]) + 1}.0.0"
    sandbox.run_manager("npm", *_DEV_ADD["npm"], f"prettier@{newer}")
    sandbox.declare({"prettier": pin})
    return pin, newer


def _install_prettier(*flags: str) -> tuple[int, str]:
    """Run ``lintro install prettier`` with npm through the CLI.

    Args:
        *flags: Extra flags such as ``--upgrade``.

    Returns:
        The exit code and the output.
    """
    result = CliRunner().invoke(
        install_command,
        ["prettier", "--yes", "--node-package-manager", "npm", *flags],
    )
    return result.exit_code, result.output


@pytest.mark.parametrize("flags", [(), ("--upgrade",)], ids=["install", "upgrade"])
def test_newer_tool_than_a_pin_at_lintros_version_is_restored(
    sandbox: _Sandbox,
    flags: tuple[str, ...],
) -> None:
    """A pin naming lintro's own version is still checked against what is installed.

    Args:
        sandbox: The sandbox.
        flags: Extra CLI flags.
    """
    pin, newer = _prettier_pinned_project(sandbox)

    code, output = _install_prettier(*flags)

    assert_that(code).described_as(output).is_equal_to(0)
    assert_that(sandbox.calls()).is_equal_to(
        [{"manager": "npm", "cwd": str(sandbox.project), "argv": ["install"]}],
    )
    flat = _flat(output)
    assert_that(flat).contains(
        f"prettier {newer} is installed but package.json declares {pin}",
    )
    assert_that(flat).does_not_contain("the project's pin is kept")
    modules = sandbox.project / "node_modules"
    assert_that(_installed(modules, "prettier")).is_equal_to(pin)
    rerun_code, rerun = _install_prettier(*flags)
    assert_that(rerun_code).described_as(rerun).is_equal_to(0)
    assert_that(rerun).contains("All tools are already installed")


def test_restore_that_leaves_the_tool_off_its_pin_is_reported_partial(
    sandbox: _Sandbox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verification checks the declaration even when it names lintro's version.

    Args:
        sandbox: The sandbox.
        monkeypatch: Pytest monkeypatch fixture.
    """
    pin, newer = _prettier_pinned_project(sandbox)
    monkeypatch.setenv("STUB_SKIP", "prettier")

    code, output = _install_prettier()

    assert_that(code).is_equal_to(1)
    assert_that(_flat(output)).contains(
        "PARTIAL",
        f"prettier {newer} is still outside the project's declaration {pin}",
    )


# ---------------------------------------------------------------------------
# Review round 4 of PR #3721
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("flags", [(), ("--upgrade",)], ids=["install", "upgrade"])
@pytest.mark.parametrize("declared", ["1.0.0", "1.x"], ids=["exact", "range"])
@pytest.mark.parametrize(
    "preset",
    [False, True],
    ids=["preset-missing", "preset-present"],
)
def test_installed_cli_does_not_bypass_a_declaration_below_the_minimum(
    sandbox: _Sandbox,
    flags: tuple[str, ...],
    declared: str,
    preset: bool,
) -> None:
    """A refused declaration stops the run even with lintro's CLI installed.

    The outcome matches a missing CLI under the same declaration: the hint
    is reported, nothing runs, and no companion is added to the project.

    Args:
        sandbox: The sandbox.
        flags: Extra CLI flags.
        declared: The project's declaration, below lintro's minimum.
        preset: Whether the preset is installed beforehand.
    """
    specs = [sandbox.cli_spec, sandbox.preset_spec] if preset else [sandbox.cli_spec]
    sandbox.run_manager("npm", *_DEV_ADD["npm"], *specs)
    sandbox.declare({_CLI: declared})
    before = (sandbox.project / "package.json").read_bytes()

    code, output = _install("npm", *flags)

    assert_that(code).is_equal_to(1)
    assert_that(sandbox.calls()).is_empty()
    assert_that(output).does_not_contain("already installed")
    assert_that(_flat(output)).contains(
        "Manual installation required",
        f"`{declared}`" if declared == "1.x" else f"declares {declared}",
        f"npm install -D {sandbox.cli_spec} {sandbox.preset_spec}",
    )
    assert_that((sandbox.project / "package.json").read_bytes()).is_equal_to(before)
    modules = sandbox.project / "node_modules"
    assert_that(_installed(modules, _PRESET)).is_equal_to(
        sandbox.preset_pin if preset else None,
    )
