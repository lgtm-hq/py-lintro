"""Companion npm packages installed with a tool (#3621).

``lintro install commitlint`` must pin ``@commitlint/config-conventional``
beside ``@commitlint/cli``, install both to the same target, keep a project's
own pin, and leave the working directory's ``package.json`` and lockfiles
alone under ``--global``.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.enums.install_context import InstallContext, PackageManager
from lintro.tools.core.install_context import RuntimeContext
from lintro.tools.core.install_strategies import InstallEnvironment, get_strategy
from lintro.tools.core.install_strategies.base import InstallStrategy
from lintro.tools.core.install_strategies.node_project import detect_node_project
from lintro.tools.core.manifest_models import (
    CompanionPackage,
    ManifestError,
    ManifestTool,
)
from lintro.tools.core.tool_installer import ToolInstaller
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


def test_a_declared_tool_is_restored_without_adding_companions(
    tmp_path: Path,
) -> None:
    """A project that declares the tool owns its dependency set.

    The declared-but-missing tool is restored from the lockfile with the
    manager's install-all command, which never rewrites a pin.

    Args:
        tmp_path: Temporary directory provided by pytest.
    """
    _write_project(tmp_path, dev_dependencies={"@commitlint/cli": "1.2.3"})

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
    """Renovate updates each companion together with the tool it serves."""
    rules = json.loads((_REPO_ROOT / "renovate.json").read_text())["packageRules"]
    linting = next(rule for rule in rules if rule.get("groupSlug") == "linting-tools")
    registry = ManifestRegistry.load()

    for tool in registry.all_tools():
        for companion in tool.companions:
            assert_that(linting["matchPackageNames"]).contains(
                tool.install_package,
                companion.package,
            )


# ---------------------------------------------------------------------------
# End to end: `lintro install commitlint --global`
# ---------------------------------------------------------------------------


def _write_executable(path: Path, body: str) -> None:
    """Write a POSIX shell script and mark it executable.

    Args:
        path: Script path.
        body: Script body, without the shebang line.
    """
    path.write_text(f"#!/bin/sh\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell stubs")
def test_global_install_leaves_the_project_files_untouched(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``--global`` installs both pinned packages and writes nothing to the repo.

    A stand-in ``npm`` records its argv and working directory, then installs a
    ``commitlint`` stub on PATH, as a real global install would.

    Args:
        tmp_path: Temporary directory provided by pytest.
        monkeypatch: Pytest monkeypatch fixture.
    """
    project = _write_project(tmp_path / "repo")
    (project / "bun.lock").write_text("lock\n", encoding="utf-8")
    before = {p.name: p.read_bytes() for p in project.iterdir()}
    registry = ManifestRegistry.load()
    tool = registry.get("commitlint")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "npm.log"
    _write_executable(
        bindir / "npm",
        f'pwd > "{log}"\nprintf "%s\\n" "$@" >> "{log}"\n'
        f"printf '#!/bin/sh\\necho {tool.version}\\n' > \"{bindir}/commitlint\"\n"
        f'chmod +x "{bindir}/commitlint"\n',
    )
    monkeypatch.setenv("PATH", os.pathsep.join([str(bindir), "/usr/bin", "/bin"]))
    monkeypatch.chdir(project)
    installer = ToolInstaller(
        registry,
        RuntimeContext(
            install_context=InstallContext.PIP,
            platform_label="test",
            environment=InstallEnvironment(
                install_context=InstallContext.PIP,
                available_managers=frozenset({PackageManager.NPM}),
                node_project=detect_node_project(project),
                explicit_node_manager=PackageManager.NPM,
                prefer_global=True,
            ),
            is_ci=False,
        ),
    )

    results = installer.execute(installer.plan(["commitlint"]))

    recorded = log.read_text(encoding="utf-8").splitlines()
    companion = tool.companions[0]
    assert_that([r.outcome.name for r in results]).is_equal_to(["SUCCESS"])
    assert_that(recorded[1:]).is_equal_to(
        [
            "install",
            "-g",
            f"@commitlint/cli@{tool.version}",
            f"{companion.package}@{companion.version}",
        ],
    )
    assert_that({p.name: p.read_bytes() for p in project.iterdir()}).is_equal_to(
        before,
    )
