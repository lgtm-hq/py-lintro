"""``lintro install`` replaces an installed known-bad release with the pin (#3567).

An installed release on a tool's known-bad list is refused by ``lintro
check``, so the installer plans a command that installs exactly the pinned
version, whether the refused release is older than the pin, a pre-release
of it, or newer than it, and with or without ``--upgrade``. After the
command runs, the installer re-reads the version and never reports success
while a refused release is still the one found.

Every version here is synthetic: the tool pins 1.2.0, its minimum is 1.0.0,
and each case lists the installed release as known-bad.
"""

from __future__ import annotations

import shlex
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli_utils.commands.install import install_command
from lintro.enums.install_context import InstallContext, PackageManager
from lintro.enums.install_outcome import InstallOutcome
from lintro.tools.core.install_context import RuntimeContext
from lintro.tools.core.install_hints import SCRIPT_REPLACEABLE_TOOLS
from lintro.tools.core.install_plan import InstallPlan
from lintro.tools.core.install_strategies import package_names
from lintro.tools.core.install_strategies.environment import InstallEnvironment
from lintro.tools.core.install_strategies.node_project import detect_node_project
from lintro.tools.core.manifest_models import KnownBadVersion, ManifestTool
from lintro.tools.core.tool_installer import (
    SCRIPT_EXIT_REFUSED,
    SCRIPT_PYTHON_ENV,
    SCRIPT_REPLACE_FLAG,
    ToolInstaller,
)

_PIN = "1.2.0"
_MINIMUM = "1.0.0"
_PACKAGE = "faketool-pkg"
_REFERENCE = "https://example.invalid/known-bad"
_REASON = "drops findings in nested files"

#: Installed known-bad releases relative to the pin.
_POSITIONS = {
    "below": "1.1.0",
    "at": "1.2.0rc1",
    "above": "1.3.0",
}

_ALL_MANAGERS = frozenset(
    {
        PackageManager.UV,
        PackageManager.PIP,
        PackageManager.NPM,
        PackageManager.CARGO,
        PackageManager.BREW,
    },
)


def _tool(install_type: str, bad: str, **overrides: object) -> ManifestTool:
    """Build a manifest tool whose installed release ``bad`` is known-bad.

    Args:
        install_type: pip, npm, cargo, binary or rustup.
        bad: The release the known-bad entry names.
        **overrides: Other ManifestTool fields.

    Returns:
        The tool.
    """
    fields: dict[str, object] = {
        "name": "faketool",
        "version": _PIN,
        "min_version": _MINIMUM,
        "install_type": install_type,
        "install_package": _PACKAGE,
        "version_command": ("faketool", "--version"),
        "known_bad_versions": (
            KnownBadVersion(versions=f"=={bad}", reason=_REASON, reference=_REFERENCE),
        ),
    }
    fields.update(overrides)
    return ManifestTool(**fields)  # type: ignore[arg-type]  # test factory with dynamic kwargs


def _context(
    managers: frozenset[PackageManager] = _ALL_MANAGERS,
    *,
    install_context: InstallContext = InstallContext.PIP,
    node_project_root: Path | None = None,
) -> RuntimeContext:
    """Build a runtime context with the given package managers.

    Args:
        managers: Package managers on PATH.
        install_context: How lintro itself was installed.
        node_project_root: Root of an enclosing Node project, if any.

    Returns:
        The context.
    """
    project = (
        detect_node_project(node_project_root)
        if node_project_root is not None
        else None
    )
    return RuntimeContext(
        install_context=install_context,
        platform_label="Linux x86_64",
        environment=InstallEnvironment(
            install_context=install_context,
            available_managers=managers,
            node_project=project,
        ),
        is_ci=False,
    )


def _plan(
    tool: ManifestTool,
    installed: str,
    *,
    context: RuntimeContext | None = None,
    upgrade: bool = False,
    script: bool = False,
) -> InstallPlan:
    """Plan ``tool`` with ``installed`` reported as its installed version.

    Args:
        tool: Tool to plan.
        installed: Version the probe reports.
        context: Runtime context; all managers by default.
        upgrade: Whether ``--upgrade`` was given.
        script: Whether ``install-tools.sh`` ships with this install; the
            synthetic tool is then one the script can replace.

    Returns:
        The plan.
    """
    installer = ToolInstaller(MagicMock(), context or _context())
    plan = InstallPlan()
    with (
        patch.object(installer, "_get_installed_version", return_value=installed),
        patch.object(ToolInstaller, "_has_install_script", return_value=script),
        patch(
            "lintro.tools.core.tool_installer.SCRIPT_REPLACEABLE_TOOLS",
            SCRIPT_REPLACEABLE_TOOLS | {"faketool"},
        ),
    ):
        installer._plan_tool(plan, tool, upgrade=upgrade)
    return plan


def _replacement_argv(plan: InstallPlan) -> list[str]:
    """Return the argv of the plan's one replacement.

    Args:
        plan: Plan holding exactly one replacement.

    Returns:
        The planned command split as the installer runs it.
    """
    assert_that(plan.to_upgrade).is_length(1)
    assert_that(plan.to_install).is_empty()
    assert_that(plan.manual).is_empty()
    _tool, _current, command = plan.to_upgrade[0]
    return shlex.split(command)


_EXPECTED_ARGV = {
    "pip": [
        "uv",
        "pip",
        "install",
        "--reinstall-package",
        _PACKAGE,
        f"{_PACKAGE}=={_PIN}",
    ],
    "npm": ["npm", "install", "-g", f"{_PACKAGE}@{_PIN}"],
    "cargo": ["cargo", "install", "--locked", "--force", "--version", _PIN, _PACKAGE],
}


@pytest.mark.parametrize("upgrade", [False, True], ids=["install", "upgrade"])
@pytest.mark.parametrize("position", list(_POSITIONS))
@pytest.mark.parametrize("install_type", list(_EXPECTED_ARGV))
def test_known_bad_release_is_replaced_with_the_exact_pin(
    install_type: str,
    position: str,
    upgrade: bool,
) -> None:
    """Every package-manager install type plans exactly the pinned version.

    Args:
        install_type: The tool's install type.
        position: Where the refused release sits relative to the pin.
        upgrade: Whether ``--upgrade`` was given; it changes nothing.
    """
    bad = _POSITIONS[position]
    plan = _plan(_tool(install_type, bad), bad, upgrade=upgrade)

    assert_that(_replacement_argv(plan)).is_equal_to(_EXPECTED_ARGV[install_type])
    assert_that(plan.already_ok).is_empty()
    assert_that(plan.outdated).is_empty()


@pytest.mark.parametrize("position", list(_POSITIONS))
def test_pip_without_uv_forces_the_reinstall(position: str) -> None:
    """Plain pip reinstalls the pin, so a newer or equal release is replaced.

    Args:
        position: Where the refused release sits relative to the pin.
    """
    bad = _POSITIONS[position]
    context = _context(frozenset({PackageManager.PIP}))

    plan = _plan(_tool("pip", bad), bad, context=context)

    assert_that(_replacement_argv(plan)).is_equal_to(
        ["pip", "install", "--force-reinstall", f"{_PACKAGE}=={_PIN}"],
    )


@pytest.mark.parametrize("position", list(_POSITIONS))
def test_binary_release_is_replaced_through_the_script(position: str) -> None:
    """A binary tool goes through ``install-tools.sh --replace``, not Homebrew.

    Args:
        position: Where the refused release sits relative to the pin.
    """
    bad = _POSITIONS[position]
    tool = _tool("binary", bad)

    plan = _plan(tool, bad, script=True)

    assert_that(plan.to_upgrade).is_equal_to(
        [(tool, bad, f"via install-tools.sh {SCRIPT_REPLACE_FLAG} (faketool)")],
    )
    assert_that(plan.replacement_notes).contains_key("faketool")


def test_script_replacement_runs_the_script_with_the_replace_flag(
    tmp_path: Path,
) -> None:
    """Execution passes ``--replace`` and lintro's Python to the script."""
    bad = _POSITIONS["above"]
    tool = _tool("binary", bad)
    plan = _plan(tool, bad, script=True)
    installer = ToolInstaller(MagicMock(), _context())
    script = tmp_path / "install-tools.sh"
    script.touch()

    with (
        patch(
            "lintro.tools.core.tool_installer.install_script_path",
            return_value=script,
        ),
        patch("lintro.tools.core.tool_installer.subprocess.run") as run,
        patch(
            "lintro.tools.core.tool_installer.shutil.which",
            return_value="/usr/local/bin/faketool",
        ),
        patch.object(installer, "_get_installed_version", return_value=_PIN),
    ):
        run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        (result,) = installer.execute(plan)

    assert_that(result.outcome).is_equal_to(InstallOutcome.SUCCESS)
    assert_that(shlex.split(result.command)).is_equal_to(
        ["bash", str(script), SCRIPT_REPLACE_FLAG, "--tools", "faketool"],
    )
    assert_that(run.call_args.kwargs["env"]).contains_entry(
        {SCRIPT_PYTHON_ENV: sys.executable},
    )


def test_binary_without_the_script_names_the_pinned_release_by_hand() -> None:
    """With only Homebrew available, the manual step names the pin, not brew."""
    bad = _POSITIONS["above"]

    plan = _plan(_tool("binary", bad), bad, script=False)

    assert_that(plan.to_upgrade).is_empty()
    assert_that(plan.manual).is_length(1)
    hint = plan.manual[0][1]
    assert_that(hint).starts_with(f"Install {_PACKAGE} {_PIN} from its release page")
    assert_that(hint).does_not_contain("brew upgrade")
    assert_that(hint).contains(f"{_PIN}", _REASON, _REFERENCE)


def test_homebrew_pip_tool_gets_a_pinned_manual_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Where Homebrew owns a pip tool, the step uninstalls it and pins pip."""
    monkeypatch.setitem(package_names.BREW_FORMULA_NAMES, "faketool", "faketool")
    bad = _POSITIONS["above"]
    context = _context(
        frozenset({PackageManager.BREW, PackageManager.UV}),
        install_context=InstallContext.HOMEBREW_FULL,
    )

    plan = _plan(_tool("pip", bad), bad, context=context)

    assert_that(plan.to_upgrade).is_empty()
    hint = plan.manual[0][1]
    assert_that(hint.split("`")[1::2]).is_equal_to(
        [
            "brew uninstall faketool",
            f"python3 -m pip install --force-reinstall '{_PACKAGE}=={_PIN}'",
        ],
    )
    # "Homebrew installs" in the explanation is not a brew command.
    assert_that(hint).does_not_match(r"\bbrew\s+(?:install|upgrade)\b")
    assert_that(hint).does_not_contain(">=")


def test_npm_without_a_node_manager_names_the_pinned_global_install() -> None:
    """Homebrew alone cannot pin an npm tool, so the step names npm and the pin."""
    bad = _POSITIONS["above"]
    context = _context(frozenset({PackageManager.BREW}))

    plan = _plan(_tool("npm", bad), bad, context=context)

    assert_that(plan.manual[0][1]).contains(f"npm install -g {_PACKAGE}@{_PIN}")
    assert_that(plan.manual[0][1]).does_not_contain("brew upgrade")


def test_missing_cargo_still_names_the_pinned_command() -> None:
    """A prerequisite failure leaves a manual step that pins the version."""
    bad = _POSITIONS["below"]
    context = _context(frozenset({PackageManager.UV}))

    plan = _plan(_tool("cargo", bad), bad, context=context)

    assert_that(plan.manual[0][1]).contains(
        f"`cargo install --locked --force --version {_PIN} {_PACKAGE}`",
        "cargo not available",
    )


def test_rustup_component_gets_a_manual_step_naming_the_pin() -> None:
    """A rustup component cannot be pinned alone, so it is left to the user."""
    bad = _POSITIONS["above"]

    plan = _plan(_tool("rustup", bad), bad)

    assert_that(plan.to_upgrade).is_empty()
    assert_that(plan.manual[0][1]).starts_with(f"Install faketool {_PIN} by hand")


def test_a_pin_on_its_own_known_bad_list_is_left_to_the_user() -> None:
    """When the pin itself is refused there is nothing to replace with."""
    bad = _POSITIONS["above"]
    tool = _tool(
        "pip",
        bad,
        known_bad_versions=(
            KnownBadVersion(versions=f">={_PIN}", reason=_REASON, reference=_REFERENCE),
        ),
    )

    plan = _plan(tool, bad)

    assert_that(plan.to_upgrade).is_empty()
    assert_that(plan.manual[0][1]).contains(f"lintro's pin {_PIN} is itself")


def test_project_declaration_allowing_the_refused_release_is_not_rewritten(
    tmp_path: Path,
) -> None:
    """A caret range that admits the refused release goes to the manual list."""
    (tmp_path / "package.json").write_text(
        f'{{"devDependencies": {{"{_PACKAGE}": "^{_PIN}"}}}}',
        encoding="utf-8",
    )
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    bad = _POSITIONS["above"]
    context = _context(node_project_root=tmp_path)

    plan = _plan(_tool("npm", bad), bad, context=context)

    assert_that(plan.to_upgrade).is_empty()
    assert_that(plan.to_install).is_empty()
    hint = plan.manual[0][1]
    assert_that(hint).contains(
        f"declares ^{_PIN}",
        f"npm install -D {_PACKAGE}@{_PIN}",
        "lintro does not rewrite",
    )


def test_tool_with_a_known_bad_list_installs_only_its_pin() -> None:
    """A fresh install of such a tool pins it too; a range could pick a bad one."""
    tool = _tool("pip", _POSITIONS["above"])
    installer = ToolInstaller(MagicMock(), _context())
    plan = InstallPlan()

    with patch.object(installer, "_get_installed_version", return_value=None):
        installer._plan_tool(plan, tool, upgrade=False)

    _tool_entry, command = plan.to_install[0]
    assert_that(shlex.split(command)).is_equal_to(_EXPECTED_ARGV["pip"])


def test_unlisted_release_above_the_pin_is_still_already_installed() -> None:
    """Only a listed release is replaced; a good newer one is kept."""
    plan = _plan(_tool("pip", _POSITIONS["above"]), "1.4.0")

    assert_that(plan.to_upgrade).is_empty()
    assert_that(plan.already_ok).is_length(1)


def _run_replacement(found_after: str | None) -> tuple[InstallOutcome, str]:
    """Run a planned pip replacement whose probe then reports ``found_after``.

    Args:
        found_after: Version the post-install probe reads, or None.

    Returns:
        The result's outcome and message.
    """
    bad = _POSITIONS["above"]
    tool = _tool("pip", bad)
    plan = _plan(tool, bad)
    installer = ToolInstaller(MagicMock(), _context())
    with (
        patch("lintro.tools.core.tool_installer.subprocess.run") as run,
        patch(
            "lintro.tools.core.tool_installer.shutil.which",
            return_value="/shadow/bin/faketool",
        ),
        patch.object(installer, "_get_installed_version", return_value=found_after),
    ):
        run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        (result,) = installer.execute(plan)
    return result.outcome, result.message


def test_replacement_that_leaves_the_refused_release_is_refused() -> None:
    """A shadowing install keeps the refused release first on PATH."""
    outcome, message = _run_replacement(_POSITIONS["above"])

    assert_that(outcome).is_equal_to(InstallOutcome.REFUSED)
    assert_that(message).contains(
        "at /shadow/bin/faketool",
        _REASON,
        f"`uv pip install --reinstall-package {_PACKAGE} '{_PACKAGE}=={_PIN}'`",
    )


def test_replacement_whose_version_cannot_be_read_is_refused() -> None:
    """An unreadable version cannot prove the refused release is gone."""
    outcome, message = _run_replacement(None)

    assert_that(outcome).is_equal_to(InstallOutcome.REFUSED)
    assert_that(message).contains("could not be read")


def test_replacement_that_installs_the_pin_succeeds() -> None:
    """The pinned version found afterwards is a success."""
    outcome, _message = _run_replacement(_PIN)

    assert_that(outcome).is_equal_to(InstallOutcome.SUCCESS)


def _invoke(args: list[str], *, found: list[str]) -> str:
    """Run ``lintro install`` for a pip tool with a known-bad release installed.

    Args:
        args: Command-line arguments after ``install``.
        found: Versions the probe reports, in call order.

    Returns:
        ``exit=<code>`` and the command's output, whitespace runs collapsed.
    """
    tool = _tool("pip", _POSITIONS["above"])
    registry = MagicMock()
    registry.__contains__ = lambda _self, name: name == "faketool"
    registry.get.return_value = tool
    with (
        patch(
            "lintro.cli_utils.commands.install.ManifestRegistry.load",
            return_value=registry,
        ),
        patch(
            "lintro.cli_utils.commands.install.RuntimeContext.detect",
            return_value=_context(),
        ),
        patch.object(ToolInstaller, "_get_installed_version", side_effect=found),
        patch("lintro.tools.core.tool_installer.subprocess.run") as run,
        patch(
            "lintro.tools.core.tool_installer.shutil.which",
            return_value="/shadow/bin/faketool",
        ),
    ):
        run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        result = CliRunner().invoke(install_command, args)
    return f"exit={result.exit_code} " + " ".join(result.output.split())


def test_dry_run_shows_the_replacement_and_why() -> None:
    """The dry run names the refused release, the pin, the command and reason."""
    output = _invoke(["faketool", "--dry-run"], found=[_POSITIONS["above"]])

    assert_that(output).starts_with("exit=0 ")
    assert_that(output).contains(
        "To replace a refused version (1):",
        f"{_POSITIONS['above']} → {_PIN}",
        f"uv pip install --reinstall-package {_PACKAGE} '{_PACKAGE}=={_PIN}'",
        _REASON,
        f"replacing it with {_PIN}",
    )


def test_install_exits_non_zero_while_the_refused_release_is_found() -> None:
    """``lintro install`` never reports success with the refused release found."""
    bad = _POSITIONS["above"]

    output = _invoke(["faketool"], found=[bad, bad])

    assert_that(output).starts_with("exit=1 ")
    assert_that(output).contains("REFUSED", "1 still a refused version")
    assert_that(output).does_not_contain("All 1 tools installed")


def test_replacement_that_leaves_another_allowed_release_is_refused() -> None:
    """An unlisted release other than the pin means the replacement failed."""
    outcome, message = _run_replacement("1.4.0")

    assert_that(outcome).is_equal_to(InstallOutcome.REFUSED)
    assert_that(message).contains(
        "faketool 1.4.0 is the version found at /shadow/bin/faketool",
        f"install exactly {_PIN}",
        "remove it",
    )


def test_cli_exits_non_zero_when_another_release_is_found() -> None:
    """``lintro install`` fails when an allowed but unpinned release remains."""
    output = _invoke(["faketool"], found=[_POSITIONS["above"], "1.4.0"])

    assert_that(output).starts_with("exit=1 ")
    assert_that(output).contains("REFUSED", "did not take effect")


def test_project_declared_version_is_accepted_after_a_restore(
    tmp_path: Path,
) -> None:
    """An npm project pin wins: its declared version, not lintro's, is the target."""
    (tmp_path / "package.json").write_text(
        f'{{"devDependencies": {{"{_PACKAGE}": "1.1.5"}}}}',
        encoding="utf-8",
    )
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    bad = _POSITIONS["above"]
    tool = _tool("npm", bad)
    context = _context(node_project_root=tmp_path)
    plan = _plan(tool, bad, context=context)
    installer = ToolInstaller(MagicMock(), context)

    with (
        patch("lintro.tools.core.tool_installer.subprocess.run") as run,
        patch(
            "lintro.tools.core.tool_installer.shutil.which",
            return_value="/project/node_modules/.bin/faketool",
        ),
        patch.object(installer, "_get_installed_version", return_value="1.1.5"),
    ):
        run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        (result,) = installer.execute(plan)

    assert_that(plan.to_install[0][1]).is_equal_to("npm install")
    assert_that(result.outcome).is_equal_to(InstallOutcome.SUCCESS)


def _run_script(
    tmp_path: Path,
    *,
    returncode: int,
    found_after: str | None,
) -> tuple[InstallOutcome, str]:
    """Run a planned script replacement that exits with ``returncode``.

    Args:
        tmp_path: Per-test temporary directory.
        returncode: The script's exit status.
        found_after: Version lintro's own probe reads afterwards.

    Returns:
        The result's outcome and message.
    """
    bad = _POSITIONS["above"]
    tool = _tool("binary", bad)
    plan = _plan(tool, bad, script=True)
    installer = ToolInstaller(MagicMock(), _context())
    script = tmp_path / "install-tools.sh"
    script.touch()
    stderr = (
        "faketool at /shadow/bin/faketool: Version 1.3.0 is refused because it "
        "is known to give wrong results\n"
        "✗ lintro refuses the version found on PATH.\n"
    )
    with (
        patch(
            "lintro.tools.core.tool_installer.install_script_path",
            return_value=script,
        ),
        patch("lintro.tools.core.tool_installer.subprocess.run") as run,
        patch(
            "lintro.tools.core.tool_installer.shutil.which",
            return_value="/shadow/bin/faketool",
        ),
        patch.object(installer, "_get_installed_version", return_value=found_after),
    ):
        run.return_value = MagicMock(returncode=returncode, stdout="", stderr=stderr)
        (result,) = installer.execute(plan)
    return result.outcome, result.message


def test_script_refusal_is_reported_as_refused_with_the_path(tmp_path: Path) -> None:
    """Exit 42 from the script is REFUSED, not FAILED, and names the path."""
    outcome, message = _run_script(
        tmp_path,
        returncode=SCRIPT_EXIT_REFUSED,
        found_after=_POSITIONS["above"],
    )

    assert_that(outcome).is_equal_to(InstallOutcome.REFUSED)
    assert_that(message).contains(
        "at /shadow/bin/faketool",
        _REASON,
        f"Install {_PACKAGE} {_PIN} from its release page",
    )


def test_script_refusal_stands_when_lintro_probe_disagrees(tmp_path: Path) -> None:
    """The script's refusal is kept, with its check output, if lintro sees the pin."""
    outcome, message = _run_script(
        tmp_path,
        returncode=SCRIPT_EXIT_REFUSED,
        found_after=_PIN,
    )

    assert_that(outcome).is_equal_to(InstallOutcome.REFUSED)
    assert_that(message).contains("faketool at /shadow/bin/faketool: Version 1.3.0")
    assert_that(message).does_not_contain("lintro refuses the version found")


def test_script_failure_stays_failed(tmp_path: Path) -> None:
    """A download or checksum failure (exit 1) is FAILED, not REFUSED."""
    outcome, _message = _run_script(tmp_path, returncode=1, found_after=None)

    assert_that(outcome).is_equal_to(InstallOutcome.FAILED)


@pytest.mark.parametrize(
    ("version_command", "found", "absent"),
    [
        (
            ("cargo", "audit", "--version"),
            "at /home/u/.cargo/bin/cargo-audit",
            "/usr/bin/cargo:",
        ),
        (("bash", "scripts/tool-version.sh"), None, "remove it"),
    ],
    ids=["cargo-subcommand", "wrapper"],
)
def test_removal_advice_names_the_tool_binary_never_a_wrapper(
    version_command: tuple[str, ...],
    found: str | None,
    absent: str,
) -> None:
    """``cargo audit`` resolves to cargo-audit; a bash wrapper names no path.

    Args:
        version_command: The tool's version command.
        found: Fragment naming the executable, or None when none is named.
        absent: Fragment that must not appear.
    """
    bad = _POSITIONS["above"]
    tool = _tool("cargo", bad, version_command=version_command)
    plan = _plan(tool, bad)
    installer = ToolInstaller(MagicMock(), _context())
    paths = {
        "cargo-audit": "/home/u/.cargo/bin/cargo-audit",
        "cargo": "/usr/bin/cargo",
        "bash": "/bin/bash",
    }
    with (
        patch("lintro.tools.core.tool_installer.subprocess.run") as run,
        patch(
            "lintro.tools.core.tool_installer.shutil.which",
            side_effect=paths.get,
        ),
        patch.object(installer, "_get_installed_version", return_value=bad),
    ):
        run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        (result,) = installer.execute(plan)

    assert_that(result.outcome).is_equal_to(InstallOutcome.REFUSED)
    if found is not None:
        assert_that(result.message).contains(found)
    assert_that(result.message).does_not_contain(absent)
    assert_that(result.message).contains(f"--version {_PIN} {_PACKAGE}")


def test_cppcheck_is_a_manual_step_not_a_script_replacement() -> None:
    """The script cannot pin cppcheck, so the plan does not promise it."""
    bad = _POSITIONS["above"]
    tool = _tool("binary", bad, name="cppcheck", install_package="cppcheck")

    plan = _plan(tool, bad, script=True)

    assert_that(plan.to_upgrade).is_empty()
    assert_that(plan.manual[0][1]).starts_with(f"Install cppcheck {_PIN}")
    assert_that(plan.manual[0][1]).does_not_contain("install-tools.sh")
