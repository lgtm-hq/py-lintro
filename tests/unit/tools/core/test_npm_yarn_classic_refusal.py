"""No yarn command is planned where Yarn 1 would refuse to run it (#3539).

Yarn 1.22 checks the nearest ``packageManager`` field for a leading
``yarn@0.`` or ``yarn@1.`` before **every** command, so under ``yarn@^1.22.0``,
``yarn@>=1``, ``yarn@1`` or ``yarn@~1.22.0`` neither ``yarn add --dev`` nor
``yarn install`` can run, with or without ``--global``. Every place that
would plan or suggest a yarn command returns the manual hint instead: the
first install, the upgrade, a restore of the project's dependencies, the
companion repair and the replacement of a known-bad release. ``yarn@1.22.22``
and ``yarn@1.x`` stay accepted, and so does any other manager.

Every version here is synthetic: the tool pins 1.2.0, its minimum is 1.0.0
and its companion pins 2.0.0.
"""

from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock, patch

import pytest
from assertpy import assert_that

from lintro.enums.install_context import InstallContext, PackageManager
from lintro.tools.core.install_context import RuntimeContext
from lintro.tools.core.install_hints import is_manual_hint
from lintro.tools.core.install_plan import InstallPlan
from lintro.tools.core.install_strategies import node_project
from lintro.tools.core.install_strategies.environment import InstallEnvironment
from lintro.tools.core.install_strategies.node_project import (
    YARN_COREPACK_CHECK_SKIP_VARS,
    detect_node_project,
)
from lintro.tools.core.install_strategies.npm_strategy import (
    CompanionRepair,
    NpmStrategy,
    ProjectPin,
    known_bad_declared_hint,
    project_pin,
)
from lintro.tools.core.manifest_models import (
    CompanionPackage,
    KnownBadVersion,
    ManifestTool,
)
from lintro.tools.core.tool_installer import ToolInstaller

PM = PackageManager

_PIN = "1.2.0"
_MINIMUM = "1.0.0"
_PACKAGE = "faketool-pkg"
_COMPANION = "faketool-preset"
_COMPANION_PIN = "2.0.0"
_BAD = "1.1.0"

#: Fields under which Yarn 1 refuses every command.
_REFUSING = ("yarn@^1.22.0", "yarn@>=1", "yarn@1", "yarn@~1.22.0")
#: Fields Yarn 1 accepts; the planned yarn command is unchanged.
_ACCEPTED = ("yarn@1.22.22", "yarn@1.x")
_FIELDS = [
    *[pytest.param(field, True, id=f"refused{n}") for n, field in enumerate(_REFUSING)],
    *[
        pytest.param(field, False, id=f"accepted{n}")
        for n, field in enumerate(_ACCEPTED)
    ],
]

_YARN_COMMANDS = ("yarn add", "yarn install", "yarn global")


pytestmark = pytest.mark.usefixtures("isolated_yarn_check")


def _tool(**overrides: object) -> ManifestTool:
    """Build the synthetic npm tool, with one companion.

    Args:
        **overrides: ManifestTool fields to replace.

    Returns:
        The tool.
    """
    fields: dict[str, object] = {
        "name": "faketool",
        "version": _PIN,
        "min_version": _MINIMUM,
        "install_type": "npm",
        "install_package": _PACKAGE,
        "version_command": ("faketool", "--version"),
        "companions": (CompanionPackage(package=_COMPANION, version=_COMPANION_PIN),),
        "known_bad_versions": (
            KnownBadVersion(
                versions=f"=={_BAD}",
                reason="drops findings",
                reference="https://example.invalid/known-bad",
            ),
        ),
    }
    fields.update(overrides)
    return ManifestTool(**fields)  # type: ignore[arg-type]  # test factory with dynamic kwargs


def _project(
    root: Path,
    *,
    package_manager: str | None,
    declared: dict[str, str] | None = None,
) -> Path:
    """Write a git-rooted Node project that may declare packages.

    Args:
        root: Directory to write the project into.
        package_manager: ``packageManager`` field value, if any.
        declared: devDependencies to declare.

    Returns:
        The project root.
    """
    manifest: dict[str, object] = {"name": "demo"}
    if declared:
        manifest["devDependencies"] = declared
    if package_manager is not None:
        manifest["packageManager"] = package_manager
    (root / ".git").mkdir(exist_ok=True)
    (root / "package.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / "yarn.lock").write_text("", encoding="utf-8")
    return root


def _env(root: Path, *, explicit: PackageManager | None = None) -> InstallEnvironment:
    """Build a project-local install environment.

    Args:
        root: Directory to detect the Node project from.
        explicit: Manager the user named explicitly.

    Returns:
        The environment.
    """
    return InstallEnvironment(
        install_context=InstallContext.PIP,
        available_managers=frozenset({PM.NPM, PM.YARN, PM.PNPM}),
        node_project=detect_node_project(root),
        explicit_node_manager=explicit,
    )


def _assert_refused(hint: str, field: str) -> None:
    """Assert *hint* is the manual hint for a field Yarn 1 refuses.

    Args:
        hint: The planned hint.
        field: The ``packageManager`` field of the project.
    """
    assert_that(is_manual_hint(hint)).is_true()
    assert_that(hint).contains(
        f"`packageManager` field (`{field}`)",
        "does not name an exact Yarn 1 version",
        "exact version such as `yarn@1.22.22`",
    )
    for command in _YARN_COMMANDS:
        assert_that(hint).does_not_contain(command)


def _assert_command(hint: str, command: str) -> None:
    """Assert *hint* is the runnable yarn *command*, not a manual message.

    Args:
        hint: The planned hint.
        command: The command it must be.
    """
    assert_that(hint).is_equal_to(command)
    assert_that(is_manual_hint(hint)).is_false()
    assert_that(shlex.split(hint)[0]).is_equal_to("yarn")


@pytest.mark.parametrize(("field", "refused"), _FIELDS)
@pytest.mark.parametrize("upgrading", [False, True], ids=["install", "upgrade"])
def test_first_install_and_upgrade(
    field: str,
    refused: bool,
    upgrading: bool,
    tmp_path: Path,
) -> None:
    """A project-local add is planned only under a field Yarn 1 accepts.

    Args:
        field: ``packageManager`` field.
        refused: Whether Yarn 1 refuses that field.
        upgrading: Whether the upgrade path is planned.
        tmp_path: Temporary directory provided by pytest.
    """
    env = _env(_project(tmp_path, package_manager=field))
    strategy = NpmStrategy()
    hint_for = strategy.upgrade_hint if upgrading else strategy.install_hint

    hint = hint_for(env, "faketool", _PIN, _PACKAGE, None)

    if refused:
        _assert_refused(hint, field)
        assert_that(hint).starts_with("Upgrade " if upgrading else "Install ")
    else:
        _assert_command(hint, f"yarn add --dev {_PACKAGE}@{_PIN}")


@pytest.mark.parametrize(("field", "refused"), _FIELDS)
def test_restore_of_a_declared_range(
    field: str,
    refused: bool,
    tmp_path: Path,
) -> None:
    """A declared range restores through ``yarn install`` unless Yarn refuses.

    Args:
        field: ``packageManager`` field.
        refused: Whether Yarn 1 refuses that field.
        tmp_path: Temporary directory provided by pytest.
    """
    root = _project(tmp_path, package_manager=field, declared={_PACKAGE: f"^{_PIN}"})

    hint = NpmStrategy().install_hint(_env(root), "faketool", _PIN, _PACKAGE, None)

    if refused:
        _assert_refused(hint, field)
    else:
        _assert_command(hint, "yarn install")


@pytest.mark.parametrize(("field", "refused"), _FIELDS)
@pytest.mark.parametrize("upgrading", [False, True], ids=["install", "upgrade"])
def test_restore_with_undeclared_companions(
    field: str,
    refused: bool,
    upgrading: bool,
    tmp_path: Path,
) -> None:
    """A restore that adds the undeclared companion is planned only if accepted.

    Args:
        field: ``packageManager`` field.
        refused: Whether Yarn 1 refuses that field.
        upgrading: Whether the upgrade path is planned.
        tmp_path: Temporary directory provided by pytest.
    """
    root = _project(tmp_path, package_manager=field, declared={_PACKAGE: _PIN})
    tool = _tool()
    strategy = NpmStrategy()
    hint_for = strategy.upgrade_hint if upgrading else strategy.install_hint

    hint = hint_for(
        _env(root),
        "faketool",
        _PIN,
        _PACKAGE,
        None,
        companions=tool.companions,
    )

    if refused:
        _assert_refused(hint, field)
    else:
        _assert_command(hint, f"yarn add --dev {_COMPANION}@{_COMPANION_PIN}")


@pytest.mark.parametrize(("field", "refused"), _FIELDS)
@pytest.mark.parametrize(
    "declared_companion",
    [False, True],
    ids=["owned-companion", "declared-companion"],
)
def test_companion_repair(
    field: str,
    refused: bool,
    declared_companion: bool,
    tmp_path: Path,
) -> None:
    """The companion repair adds or restores through yarn only if Yarn accepts.

    Args:
        field: ``packageManager`` field.
        refused: Whether Yarn 1 refuses that field.
        declared_companion: Whether the project declares the companion (a
            restore) rather than leaving it to lintro (an add).
        tmp_path: Temporary directory provided by pytest.
    """
    declared = {_PACKAGE: _PIN}
    if declared_companion:
        declared[_COMPANION] = _COMPANION_PIN
    root = _project(tmp_path, package_manager=field, declared=declared)
    (root / "node_modules").mkdir()

    repair = NpmStrategy().companion_hint(
        _env(root),
        _tool(),
        root=root / "node_modules",
    )

    assert_that(repair).is_not_none()
    repair = cast("CompanionRepair", repair)
    if refused:
        _assert_refused(repair.command, field)
        for command in _YARN_COMMANDS:
            assert_that(repair.notes).does_not_contain(command)
    elif declared_companion:
        _assert_command(repair.command, "yarn install")
    else:
        _assert_command(repair.command, f"yarn add --dev {_COMPANION}@{_COMPANION_PIN}")


@pytest.mark.parametrize(("field", "refused"), _FIELDS)
@pytest.mark.parametrize("declared", [None, "^1.0.0", _MINIMUM, "<1.0.0"])
def test_pinned_replacement(
    field: str,
    refused: bool,
    declared: str | None,
    tmp_path: Path,
) -> None:
    """The exact-pin command and a declaration's conflict message name no refused yarn.

    Args:
        field: ``packageManager`` field.
        refused: Whether Yarn 1 refuses that field.
        declared: What the project declares for the tool, if anything.
        tmp_path: Temporary directory provided by pytest.
    """
    root = _project(
        tmp_path,
        package_manager=field,
        declared=None if declared is None else {_PACKAGE: declared},
    )

    hint = NpmStrategy().pinned_hint(_env(root), _tool())

    if refused:
        _assert_refused(hint, field)
    else:
        assert_that(hint).contains("yarn")


@pytest.mark.parametrize(("field", "refused"), _FIELDS)
def test_known_bad_release_the_declaration_allows(
    field: str,
    refused: bool,
    tmp_path: Path,
) -> None:
    """The step for a declaration that allows the refused release names no refused yarn.

    Args:
        field: ``packageManager`` field.
        refused: Whether Yarn 1 refuses that field.
        tmp_path: Temporary directory provided by pytest.
    """
    root = _project(tmp_path, package_manager=field, declared={_PACKAGE: f"^{_BAD}"})
    env = _env(root)
    tool = _tool()
    pin = project_pin(env, tool)
    assert_that(pin).is_not_none()
    pin = cast("ProjectPin", pin)

    hint = known_bad_declared_hint(env, tool, pin, _BAD)

    if refused:
        _assert_refused(hint, field)
        for command in _YARN_COMMANDS:
            assert_that(pin.note).does_not_contain(command)
    else:
        assert_that(hint).contains(f"yarn add --dev {_PACKAGE}@{_PIN}")
        assert_that(pin.note).contains("yarn add --dev")


def _plan(root: Path, tool: ManifestTool, installed: str) -> InstallPlan:
    """Plan *tool* in the project at *root* with *installed* found.

    Args:
        root: Node project root.
        tool: Tool to plan.
        installed: Version the probe reports.

    Returns:
        The plan.
    """
    env = _env(root)
    context = RuntimeContext(
        install_context=InstallContext.PIP,
        platform_label="Linux x86_64",
        environment=env,
        is_ci=False,
    )
    installer = ToolInstaller(MagicMock(), context)
    plan = InstallPlan()
    with (
        patch.object(installer, "_get_installed_version", return_value=installed),
        patch.object(installer, "_companion_root", return_value=root / "node_modules"),
    ):
        installer._plan_tool(plan, tool, upgrade=False)
    return plan


@pytest.mark.parametrize(("field", "refused"), _FIELDS)
@pytest.mark.parametrize("declared", [None, f"^{_BAD}"], ids=["undeclared", "declared"])
def test_known_bad_replacement_plan(
    field: str,
    refused: bool,
    declared: str | None,
    tmp_path: Path,
) -> None:
    """A refused release is replaced through yarn only under an accepted field.

    Args:
        field: ``packageManager`` field.
        refused: Whether Yarn 1 refuses that field.
        declared: What the project declares for the tool, if anything.
        tmp_path: Temporary directory provided by pytest.
    """
    root = _project(
        tmp_path,
        package_manager=field,
        declared=None if declared is None else {_PACKAGE: declared},
    )

    plan = _plan(root, _tool(), _BAD)

    if refused:
        assert_that(plan.to_install).is_empty()
        assert_that(plan.to_upgrade).is_empty()
        assert_that(plan.manual).is_length(1)
        hint = plan.manual[0][1]
        assert_that(hint).contains(f"`packageManager` field (`{field}`)")
        pin_note = plan.project_pin_notes.get("faketool", "")
        for command in _YARN_COMMANDS:
            assert_that(hint).does_not_contain(command)
            assert_that(pin_note).does_not_contain(command)
    elif declared is not None:
        # The declaration allows the refused release: a manual step that
        # still names lintro's adopt command under an accepted field.
        assert_that(plan.to_upgrade).is_empty()
        assert_that(plan.manual).is_length(1)
        assert_that(plan.manual[0][1]).contains(f"yarn add --dev {_PACKAGE}@{_PIN}")
    else:
        assert_that(plan.manual).is_empty()
        planned = [entry[-1] for entry in (*plan.to_install, *plan.to_upgrade)]
        assert_that(planned).is_length(1)
        assert_that(planned[0]).starts_with("yarn ")


@pytest.mark.parametrize("field", _REFUSING)
def test_global_install_is_still_refused(field: str, tmp_path: Path) -> None:
    """The global path keeps the same hint.

    Args:
        field: ``packageManager`` field Yarn 1 refuses.
        tmp_path: Temporary directory provided by pytest.
    """
    env = _env(_project(tmp_path, package_manager=field), explicit=PM.YARN)
    env = InstallEnvironment(
        install_context=env.install_context,
        available_managers=env.available_managers,
        node_project=env.node_project,
        explicit_node_manager=PM.YARN,
        prefer_global=True,
    )

    hint = NpmStrategy().install_hint(env, "faketool", _PIN, _PACKAGE, None)

    _assert_refused(hint, field)


@pytest.mark.parametrize("field", ["pnpm@^9.0.0", "npm@^10", "pnpm@9.1.0"])
def test_other_managers_are_unchanged(field: str, tmp_path: Path) -> None:
    """A project that does not use Yarn plans its own manager's command.

    Args:
        field: ``packageManager`` field naming another manager.
        tmp_path: Temporary directory provided by pytest.
    """
    env = _env(_project(tmp_path, package_manager=field))
    manager = field.split("@", 1)[0]

    hint = NpmStrategy().install_hint(env, "faketool", _PIN, _PACKAGE, None)

    assert_that(hint).starts_with(manager)
    assert_that(is_manual_hint(hint)).is_false()


def test_berry_project_still_adds_locally(tmp_path: Path) -> None:
    """Yarn Berry runs under Corepack, so its local add is not refused.

    Args:
        tmp_path: Temporary directory provided by pytest.
    """
    env = _env(_project(tmp_path, package_manager="yarn@4.5.0"))

    hint = NpmStrategy().install_hint(env, "faketool", _PIN, _PACKAGE, None)

    _assert_command(hint, f"yarn add --dev {_PACKAGE}@{_PIN}")


@pytest.mark.parametrize("variable", YARN_COREPACK_CHECK_SKIP_VARS)
def test_skip_variables_switch_the_refusal_off(
    variable: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Yarn 1 skips its check when either variable is set, so lintro plans yarn.

    Args:
        variable: Variable that makes Yarn skip its check.
        tmp_path: Temporary directory provided by pytest.
        monkeypatch: Pytest monkeypatch fixture.
    """
    env = _env(_project(tmp_path, package_manager="yarn@^1.22.0"))
    monkeypatch.setenv(variable, "1")

    hint = NpmStrategy().install_hint(env, "faketool", _PIN, _PACKAGE, None)

    _assert_command(hint, f"yarn add --dev {_PACKAGE}@{_PIN}")


@pytest.mark.parametrize("variable", YARN_COREPACK_CHECK_SKIP_VARS)
def test_empty_skip_variable_does_not_skip(
    variable: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Yarn tests the variables for truthiness, so an empty one skips nothing.

    Args:
        variable: Variable set to an empty string.
        tmp_path: Temporary directory provided by pytest.
        monkeypatch: Pytest monkeypatch fixture.
    """
    env = _env(_project(tmp_path, package_manager="yarn@^1.22.0"))
    monkeypatch.setenv(variable, "")

    hint = NpmStrategy().install_hint(env, "faketool", _PIN, _PACKAGE, None)

    _assert_refused(hint, "yarn@^1.22.0")


@pytest.mark.parametrize("field", _REFUSING)
def test_field_above_the_repository_boundary_still_refuses(
    field: str,
    tmp_path: Path,
) -> None:
    """Yarn walks to the filesystem root, past ``.git``, so the refusal does too.

    The nearest manifest without a ``packageManager`` string is skipped, as
    Yarn skips it.

    Args:
        field: ``packageManager`` field Yarn 1 refuses.
        tmp_path: Temporary directory provided by pytest.
    """
    (tmp_path / "package.json").write_text(
        json.dumps({"packageManager": field}),
        encoding="utf-8",
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    root = _project(repo, package_manager=None)

    env = _env(root, explicit=PM.YARN)
    hint = NpmStrategy().install_hint(env, "faketool", _PIN, _PACKAGE, None)

    _assert_refused(hint, field)


def test_nearest_field_decides(tmp_path: Path) -> None:
    """An accepted field nearer than a refused one wins, as in Yarn.

    Args:
        tmp_path: Temporary directory provided by pytest.
    """
    (tmp_path / "package.json").write_text(
        json.dumps({"packageManager": "yarn@^1.22.0"}),
        encoding="utf-8",
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    root = _project(repo, package_manager="yarn@1.22.22")

    hint = NpmStrategy().install_hint(_env(root), "faketool", _PIN, _PACKAGE, None)

    _assert_command(hint, f"yarn add --dev {_PACKAGE}@{_PIN}")


@pytest.mark.parametrize(("field", "refused"), _FIELDS)
def test_global_install_outside_a_node_project(
    field: str,
    refused: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A global add with no project still honours a field above the repository.

    The repository has only ``.git`` and no manifest, so no Node project is
    found, yet Yarn reads the field of an ancestor from the working directory.
    That ancestor never selects the manager here; the user named it.

    Args:
        field: ``packageManager`` field of the ancestor manifest.
        refused: Whether Yarn 1 refuses that field.
        tmp_path: Temporary directory provided by pytest.
        monkeypatch: Pytest monkeypatch fixture.
    """
    (tmp_path / "package.json").write_text(
        json.dumps({"packageManager": field}),
        encoding="utf-8",
    )
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.chdir(repo)
    env = _env(repo, explicit=PM.YARN)
    assert_that(env.node_project).is_none()

    hint = NpmStrategy().install_hint(env, "faketool", _PIN, _PACKAGE, None)

    if refused:
        _assert_refused(hint, field)
    else:
        _assert_command(hint, f"yarn global add {_PACKAGE}@{_PIN}")


def test_global_install_with_no_field_anywhere_is_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No project and no ancestor field: the global add is planned.

    Args:
        tmp_path: Temporary directory provided by pytest.
        monkeypatch: Pytest monkeypatch fixture.
    """
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)

    hint = NpmStrategy().install_hint(
        _env(tmp_path, explicit=PM.YARN),
        "faketool",
        _PIN,
        _PACKAGE,
        None,
    )

    _assert_command(hint, f"yarn global add {_PACKAGE}@{_PIN}")


def _unreadable_ancestor(tmp_path: Path) -> Path:
    """Build a repository below an ancestor manifest that cannot be opened.

    The ancestor ``package.json`` is a symlink into a directory with no
    permissions, so ``stat`` on it fails.

    Args:
        tmp_path: Temporary directory provided by pytest.

    Returns:
        The repository root, a git root with no ``packageManager`` field.
    """
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "package.json").write_text("{}", encoding="utf-8")
    (tmp_path / "package.json").symlink_to(locked / "package.json")
    locked.chmod(0)
    repo = tmp_path / "repo"
    repo.mkdir()
    return repo


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permissions that root ignores",
)
@pytest.mark.parametrize(
    ("lockfile", "command"),
    [
        ("package-lock.json", f"npm install -D {_PACKAGE}@{_PIN}"),
        ("yarn.lock", f"yarn add --dev {_PACKAGE}@{_PIN}"),
    ],
    ids=["npm", "yarn"],
)
def test_unreadable_ancestor_manifest_does_not_crash(
    lockfile: str,
    command: str,
    tmp_path: Path,
) -> None:
    """An ancestor manifest that cannot be stat-ed never raises.

    An npm project never looks above itself. Yarn skips a manifest it cannot
    read, so a yarn project plans its command, with the same view as Yarn.

    Args:
        lockfile: Lockfile that selects the manager.
        command: The command planned.
        tmp_path: Temporary directory provided by pytest.
    """
    repo = _unreadable_ancestor(tmp_path)
    try:
        _project(repo, package_manager=None)
        (repo / "yarn.lock").unlink()
        (repo / lockfile).write_text("", encoding="utf-8")

        hint = NpmStrategy().install_hint(_env(repo), "faketool", _PIN, _PACKAGE, None)
    finally:
        (tmp_path / "locked").chmod(0o700)

    assert_that(hint).is_equal_to(command)
    assert_that(is_manual_hint(hint)).is_false()


@pytest.mark.parametrize("field", _REFUSING)
@pytest.mark.parametrize(
    ("declared", "wording"),
    [
        (_PIN, "restoring"),
        (f"^{_BAD}", "allows the refused"),
    ],
    ids=["declared-pin", "declared-range"],
)
def test_known_bad_manual_step_keeps_the_warning_and_the_declaration(
    field: str,
    declared: str,
    wording: str,
    tmp_path: Path,
) -> None:
    """The manual step still says why the release is refused and what is declared.

    Only a runnable action shows the plan's replacement notes, so the manual
    step carries the known-bad reason, its reference and the declared version
    itself.

    Args:
        field: ``packageManager`` field Yarn 1 refuses.
        declared: What the project declares for the tool.
        wording: Text only this case's explanation contains.
        tmp_path: Temporary directory provided by pytest.
    """
    root = _project(tmp_path, package_manager=field, declared={_PACKAGE: declared})

    plan = _plan(root, _tool(), _BAD)

    assert_that(plan.to_install).is_empty()
    assert_that(plan.to_upgrade).is_empty()
    assert_that(plan.manual).is_length(1)
    hint = plan.manual[0][1]
    assert_that(hint).contains(
        f"`packageManager` field (`{field}`)",
        f"faketool {_BAD} is known to give wrong results: drops findings",
        "https://example.invalid/known-bad",
        f"package.json declares {declared}",
        wording if wording != "restoring" else "the version to restore",
    )
    for command in _YARN_COMMANDS:
        assert_that(hint).does_not_contain(command)


def test_project_that_does_not_use_yarn_never_walks_its_ancestors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The upward lookup is Yarn's alone; an npm project does not trigger it.

    Python 3.13 raises from ``Path.is_file`` on a symlink into an inaccessible
    directory, which would crash an npm install; the walk is skipped, so it
    cannot.

    Args:
        tmp_path: Temporary directory provided by pytest.
        monkeypatch: Pytest monkeypatch fixture.
    """

    def unreadable(_directory: Path) -> tuple[Path, ...]:
        raise PermissionError("ancestor manifest is not accessible")

    monkeypatch.setattr(node_project, "_yarn_search_dirs", unreadable)
    root = _project(tmp_path, package_manager=None)
    (root / "yarn.lock").unlink()
    (root / "package-lock.json").write_text("", encoding="utf-8")

    hint = NpmStrategy().install_hint(_env(root), "faketool", _PIN, _PACKAGE, None)

    assert_that(hint).is_equal_to(f"npm install -D {_PACKAGE}@{_PIN}")


def test_yarn_skips_an_ancestor_manifest_it_cannot_stat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A manifest whose stat fails is skipped and the walk goes on, as in Yarn.

    Args:
        tmp_path: Temporary directory provided by pytest.
        monkeypatch: Pytest monkeypatch fixture.
    """
    (tmp_path / "package.json").write_text(
        json.dumps({"packageManager": "yarn@^1.22.0"}),
        encoding="utf-8",
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    root = _project(repo, package_manager=None)
    (repo / "sub").mkdir()
    blocked = repo / "sub" / "package.json"
    is_file = Path.is_file

    def stat_fails(self: Path) -> bool:
        if self == blocked:
            raise PermissionError("not accessible")
        return is_file(self)

    monkeypatch.setattr(Path, "is_file", stat_fails)

    unreadable_start = node_project.yarn_refusing_field(repo / "sub")
    hint = NpmStrategy().install_hint(_env(root), "faketool", _PIN, _PACKAGE, None)

    assert_that(unreadable_start).is_equal_to("yarn@^1.22.0")
    _assert_refused(hint, "yarn@^1.22.0")
