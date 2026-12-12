"""Companion npm packages installed with a tool (#3621).

``lintro install commitlint`` must pin ``@commitlint/config-conventional``
beside ``@commitlint/cli``, install both to the same target and keep a
project's own pin. These tests cover the planned commands, the manifest
parsing and the single version source; ``test_npm_companions_install.py``
runs the CLI end to end.
"""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404 - runs a fixed bash probe with shell=False
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.enums.install_context import InstallContext, PackageManager
from lintro.tools.core.install_strategies import InstallEnvironment, get_strategy
from lintro.tools.core.install_strategies.base import InstallStrategy
from lintro.tools.core.install_strategies.node_project import detect_node_project
from lintro.tools.core.install_strategies.npm_companions import global_node_modules
from lintro.tools.core.manifest_models import (
    CompanionPackage,
    ManifestError,
    ManifestTool,
)
from lintro.tools.core.tool_registry import ManifestRegistry

_REPO_ROOT = Path(__file__).resolve().parents[4]

_TOOL = ManifestTool(
    name="commitlint",
    version="1.2.3",
    min_version="1.2.3",
    install_type="npm",
    install_package="@commitlint/cli",
    companions=(
        CompanionPackage(package="@commitlint/config-conventional", version="4.5.6"),
    ),
)


def _npm_strategy() -> InstallStrategy:
    """Return the registered npm install strategy.

    Returns:
        The npm strategy instance.
    """
    strategy = get_strategy("npm")
    assert strategy is not None  # narrow type for mypy
    return strategy


def _write_project(
    root: Path,
    *,
    dev_dependencies: dict[str, str] | None = None,
) -> Path:
    """Create an npm-locked Node project on disk.

    Args:
        root: Directory to write the project into.
        dev_dependencies: devDependencies table, if any.

    Returns:
        The project root.
    """
    root.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, object] = {"name": "demo"}
    if dev_dependencies is not None:
        manifest["devDependencies"] = dev_dependencies
    (root / "package.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / "package-lock.json").write_text('{"lockfileVersion": 3}\n')
    return root


def _env(root: Path | None, *, prefer_global: bool = False) -> InstallEnvironment:
    """Build an InstallEnvironment anchored on a directory.

    Args:
        root: Directory to detect a Node project from, or None for no project.
        prefer_global: Whether the user asked for global installs.

    Returns:
        An InstallEnvironment instance.
    """
    return InstallEnvironment(
        install_context=InstallContext.PIP,
        available_managers=frozenset({PackageManager.BUN, PackageManager.NPM}),
        node_project=detect_node_project(root) if root is not None else None,
        prefer_global=prefer_global,
    )


# ---------------------------------------------------------------------------
# Install hints
# ---------------------------------------------------------------------------


def test_global_install_adds_the_companion_at_its_pin(tmp_path: Path) -> None:
    """``--global`` installs the tool and its companion in one command.

    Args:
        tmp_path: Temporary directory provided by pytest.
    """
    _write_project(tmp_path)

    hint = _npm_strategy().tool_hint(
        _env(tmp_path, prefer_global=True),
        _TOOL,
        upgrade=False,
    )

    assert_that(hint).is_equal_to(
        "npm install -g @commitlint/cli@1.2.3 @commitlint/config-conventional@4.5.6",
    )


def test_without_a_project_the_default_target_stays_global() -> None:
    """With no project manifest the default stays a global install."""
    hint = _npm_strategy().tool_hint(_env(None), _TOOL, upgrade=False)

    assert_that(hint).is_equal_to(
        "bun add -g @commitlint/cli@1.2.3 @commitlint/config-conventional@4.5.6",
    )


def test_inside_a_project_the_default_target_stays_a_dev_dependency(
    tmp_path: Path,
) -> None:
    """Without ``--global`` both packages go to the project's devDependencies.

    Args:
        tmp_path: Temporary directory provided by pytest.
    """
    _write_project(tmp_path)

    hint = _npm_strategy().tool_hint(_env(tmp_path), _TOOL, upgrade=False)

    assert_that(hint).is_equal_to(
        "npm install -D @commitlint/cli@1.2.3 @commitlint/config-conventional@4.5.6",
    )


def test_a_companion_the_project_declares_keeps_its_pin(tmp_path: Path) -> None:
    """A companion already in ``package.json`` is left out of the add command.

    Args:
        tmp_path: Temporary directory provided by pytest.
    """
    _write_project(
        tmp_path,
        dev_dependencies={"@commitlint/config-conventional": "^19.0.0"},
    )

    install = _npm_strategy().tool_hint(_env(tmp_path), _TOOL, upgrade=False)
    upgrade = _npm_strategy().tool_hint(_env(tmp_path), _TOOL, upgrade=True)

    assert_that(install).is_equal_to("npm install -D @commitlint/cli@1.2.3")
    assert_that(upgrade).is_equal_to("npm install -D @commitlint/cli@1.2.3")


def test_a_declared_tool_gets_its_undeclared_companion_added(
    tmp_path: Path,
) -> None:
    """A declared tool's restore still adds the companion the project lacks.

    ``npm install`` alone installs only what the project declares, so the
    companion is added at its pin instead; the add restores the declared tool
    in the same run.

    Args:
        tmp_path: Temporary directory provided by pytest.
    """
    _write_project(tmp_path, dev_dependencies={"@commitlint/cli": "1.2.3"})

    hint = _npm_strategy().tool_hint(_env(tmp_path), _TOOL, upgrade=False)

    assert_that(hint).is_equal_to(
        "npm install -D @commitlint/config-conventional@4.5.6",
    )


def test_a_project_declaring_tool_and_companion_is_only_restored(
    tmp_path: Path,
) -> None:
    """When the project declares both packages, lintro adds nothing.

    Args:
        tmp_path: Temporary directory provided by pytest.
    """
    _write_project(
        tmp_path,
        dev_dependencies={
            "@commitlint/cli": "1.2.3",
            "@commitlint/config-conventional": "^19.0.0",
        },
    )

    hint = _npm_strategy().tool_hint(_env(tmp_path), _TOOL, upgrade=False)

    assert_that(hint).is_equal_to("npm install")


def test_global_install_ignores_the_project_declarations(tmp_path: Path) -> None:
    """``--global`` pins every companion: the project does not own the prefix.

    Args:
        tmp_path: Temporary directory provided by pytest.
    """
    _write_project(
        tmp_path,
        dev_dependencies={"@commitlint/config-conventional": "^19.0.0"},
    )

    hint = _npm_strategy().tool_hint(
        _env(tmp_path, prefer_global=True),
        _TOOL,
        upgrade=True,
    )

    assert_that(hint).ends_with("@commitlint/config-conventional@4.5.6")


@pytest.mark.parametrize(
    ("declared", "local"),
    [
        (
            {"@commitlint/config-conventional": "^19.0.0"},
            "yarn add --dev @commitlint/cli@1.2.3",
        ),
        (
            {"@commitlint/cli": "1.0.0", "@commitlint/config-conventional": "^19.0.0"},
            "yarn install",
        ),
    ],
    ids=["preset-declared", "both-declared"],
)
def test_berry_global_hint_keeps_the_project_pins(
    tmp_path: Path,
    declared: dict[str, str],
    local: str,
) -> None:
    """The project-local command a Yarn Berry hint suggests skips declared pins.

    Yarn Berry has no global install, so ``--global`` there becomes a manual
    hint naming a project-local ``yarn add``. That command must not
    overwrite a package the project already declares.

    Args:
        tmp_path: Temporary directory provided by pytest.
        declared: devDependencies the project declares.
        local: The project-local command the hint must suggest.
    """
    root = tmp_path / "berry"
    root.mkdir()
    manifest = {
        "name": "demo",
        "packageManager": "yarn@4.5.0",
        "devDependencies": declared,
    }
    (root / "package.json").write_text(json.dumps(manifest), encoding="utf-8")
    env = InstallEnvironment(
        install_context=InstallContext.PIP,
        available_managers=frozenset({PackageManager.YARN}),
        node_project=detect_node_project(root),
        prefer_global=True,
    )

    hints = [
        _npm_strategy().tool_hint(env, _TOOL, upgrade=upgrade)
        for upgrade in (False, True)
    ]

    for hint in hints:
        assert_that(hint).contains(f"Run `{local}` to add it")
        assert_that(hint).does_not_contain("config-conventional@4.5.6`")


# ---------------------------------------------------------------------------
# Manifest parsing
# ---------------------------------------------------------------------------


def _registry_with(entry: dict[str, object], tmp_path: Path) -> ManifestRegistry:
    """Load a registry from a one-tool manifest.

    Args:
        entry: The tool entry.
        tmp_path: Directory to write the manifest into.

    Returns:
        The loaded registry.
    """
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"version": 2, "tools": [entry]}), encoding="utf-8")
    return ManifestRegistry._load_from_path(path)


def test_registry_reads_companions(tmp_path: Path) -> None:
    """A rendered companion object becomes a ``CompanionPackage``.

    Args:
        tmp_path: Temporary directory provided by pytest.
    """
    registry = _registry_with(
        {
            "name": "commitlint",
            "version": "1.2.3",
            "install": {
                "type": "npm",
                "package": "@commitlint/cli",
                "companions": [{"package": "preset", "version": "4.5.6"}],
            },
        },
        tmp_path,
    )

    assert_that(registry.get("commitlint").companions).is_equal_to(
        (CompanionPackage(package="preset", version="4.5.6"),),
    )


@pytest.mark.parametrize(
    ("install", "message"),
    [
        (
            {"type": "npm", "package": "a", "companions": ["preset"]},
            "non-empty string keys",
        ),
        (
            {"type": "npm", "package": "a", "companions": [{"package": "preset"}]},
            "non-empty string keys",
        ),
        (
            {"type": "npm", "package": "a", "companions": {"package": "p"}},
            "must be a list",
        ),
        (
            {
                "type": "pip",
                "package": "a",
                "companions": [{"package": "p", "version": "1"}],
            },
            "only supported for npm",
        ),
    ],
    ids=["bare-name", "no-version", "not-a-list", "not-npm"],
)
def test_registry_rejects_malformed_companions(
    tmp_path: Path,
    install: dict[str, object],
    message: str,
) -> None:
    """A malformed companion fails the load rather than being dropped.

    Args:
        tmp_path: Temporary directory provided by pytest.
        install: The install block under test.
        message: Expected fragment of the error.
    """
    entry = {"name": "commitlint", "version": "1.2.3", "install": install}

    assert_that(_registry_with).raises(ManifestError).when_called_with(
        entry,
        tmp_path,
    ).contains(message)


# ---------------------------------------------------------------------------
# Single source of truth
# ---------------------------------------------------------------------------


def test_shipped_companion_pins_come_from_package_json() -> None:
    """Every rendered companion pin equals the package.json devDependency.

    package.json is what Renovate's npm manager updates, so a companion pin
    read from it is tracked like every other npm pin.
    """
    dev_deps = json.loads((_REPO_ROOT / "package.json").read_text())["devDependencies"]

    pins = {
        companion.package: companion.version
        for tool in ManifestRegistry.load().all_tools()
        for companion in tool.companions
    }

    assert_that(pins).contains_key("@commitlint/config-conventional")
    assert_that(pins).is_equal_to({pkg: dev_deps[pkg] for pkg in pins})


def test_renovate_groups_every_companion_with_the_linting_tools() -> None:
    """Renovate groups each companion with the tool it serves.

    This checks group membership only. The guard that a companion pin is
    the one Renovate updates is
    :func:`test_shipped_companion_pins_come_from_package_json`.
    """
    rules = json.loads((_REPO_ROOT / "renovate.json").read_text())["packageRules"]
    linting = next(rule for rule in rules if rule.get("groupSlug") == "linting-tools")
    registry = ManifestRegistry.load()

    for tool in registry.all_tools():
        for companion in tool.companions:
            assert_that(linting["matchPackageNames"]).contains(
                tool.install_package,
                companion.package,
            )


def _shell_function(name: str) -> str:
    """Return one function's source from ``scripts/utils/install-tools.sh``.

    Args:
        name: Function name.

    Returns:
        The definition, from its name through its closing brace.
    """
    script = _REPO_ROOT / "scripts" / "utils" / "install-tools.sh"
    lines = script.read_text(encoding="utf-8").splitlines()
    start = lines.index(f"{name}() {{")
    end = lines.index("}", start)
    return "\n".join(lines[start : end + 1])


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is required")
def test_shell_installer_reads_companions_from_the_manifest() -> None:
    """``install-tools.sh`` installs exactly the manifest's companions.

    The image installer and ``lintro install`` read one list of companion
    names, so no command in the script may name a companion itself; the
    commitlint block takes its packages from ``get_companion_specs``.
    """
    bash = shutil.which("bash")
    assert bash is not None  # narrow type for mypy
    script = "\n".join(
        [
            "set -euo pipefail",
            f"PROJECT_ROOT={_REPO_ROOT}",
            _shell_function("get_companion_specs"),
            "get_companion_specs commitlint",
        ],
    )
    result = subprocess.run(  # nosec B603 - fixed argv
        [bash, "-c", script],
        capture_output=True,
        check=True,
        text=True,
    )
    tool = ManifestRegistry.load().get("commitlint")
    installer = (_REPO_ROOT / "scripts" / "utils" / "install-tools.sh").read_text(
        encoding="utf-8",
    )
    code = [
        line for line in installer.splitlines() if not line.lstrip().startswith("#")
    ]

    assert_that(result.stdout.split()).is_equal_to(
        [f"{c.package}@{c.version}" for c in tool.companions],
    )
    for companion in tool.companions:
        naming = [line for line in code if companion.package in line]
        assert_that(naming).described_as(companion.package).is_empty()


@pytest.mark.skipif(not Path("/bin/sh").exists(), reason="needs /bin/sh")
@pytest.mark.parametrize(
    ("manager", "answer", "expected"),
    [
        (PackageManager.NPM, "{dir}/lib/node_modules", "{dir}/lib/node_modules"),
        (
            PackageManager.PNPM,
            "{dir}/pnpm/global/5/node_modules",
            "{dir}/pnpm/global/5/node_modules",
        ),
        (PackageManager.YARN, "{dir}/yarn/global", "{dir}/yarn/global/node_modules"),
        (
            PackageManager.BUN,
            "{dir}/bun/install/global node_modules (3 installed)\n└── x@1.0.0",
            "{dir}/bun/install/global/node_modules",
        ),
        (PackageManager.NPM, "relative/node_modules", None),
        (PackageManager.BUN, "no tree here", None),
    ],
    ids=["npm", "pnpm", "yarn", "bun", "npm-relative", "bun-unreadable"],
)
def test_global_node_modules_reads_each_managers_answer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    manager: PackageManager,
    answer: str,
    expected: str | None,
) -> None:
    """Each manager's global directory is read from its own answer.

    Args:
        tmp_path: Temporary directory provided by pytest.
        monkeypatch: Pytest monkeypatch fixture.
        manager: Package manager whose answer is stubbed.
        answer: What the stub prints, with ``{dir}`` for *tmp_path*.
        expected: The directory lintro should read, or None.
    """
    stub = tmp_path / str(manager)
    stub.write_text(
        f"#!/bin/sh\nprintf '%s\\n' '{answer.format(dir=tmp_path)}'\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))

    found = global_node_modules(manager)

    want = Path(expected.format(dir=tmp_path)) if expected is not None else None
    assert_that(found).is_equal_to(want)
