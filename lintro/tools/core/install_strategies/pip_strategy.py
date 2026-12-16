"""Pip/uv install strategy."""

from __future__ import annotations

from typing import TYPE_CHECKING

from lintro.enums.install_context import InstallContext, PackageManager
from lintro.tools.core.install_hints import (
    isolated_install_hint,
    isolated_pinned_hint,
)
from lintro.tools.core.install_strategies.base import InstallStrategy
from lintro.tools.core.install_strategies.environment import InstallEnvironment
from lintro.tools.core.install_strategies.package_names import (
    BREW_FORMULA_NAMES,
    ecosystem_package_name,
)
from lintro.tools.core.install_strategies.registry import register_strategy

if TYPE_CHECKING:
    from lintro.tools.core.manifest_models import ManifestTool


class PipStrategy(InstallStrategy):
    """Install strategy for pip/uv-managed Python packages."""

    def install_type(self) -> str:
        """Return ``'pip'``."""
        return "pip"

    def is_available(self, env: InstallEnvironment) -> bool:
        """Available if uv, pip, or brew (for formula-mapped tools) exists."""
        return (
            env.has(PackageManager.UV)
            or env.has(PackageManager.PIP)
            or env.has(PackageManager.BREW)
        )

    def check_prerequisites(
        self,
        env: InstallEnvironment,
        tool_name: str,
    ) -> str | None:
        """Return skip reason if neither uv nor pip is available.

        Args:
            env: The current install environment.
            tool_name: Canonical tool name.

        Returns:
            Skip reason or None.
        """
        if env.has(PackageManager.UV) or env.has(PackageManager.PIP):
            return None
        if env.has(PackageManager.BREW) and tool_name in BREW_FORMULA_NAMES:
            return None
        return "uv/pip not available"

    def install_hint(
        self,
        env: InstallEnvironment,
        tool_name: str,
        tool_version: str,
        install_package: str | None,
        install_component: str | None,
    ) -> str:
        """Generate pip install hint.

        Args:
            env: The current install environment.
            tool_name: Canonical tool name.
            tool_version: Expected version.
            install_package: Package name override.
            install_component: Unused for pip.

        Returns:
            Shell command string.
        """
        isolated = isolated_install_hint(tool_name)
        if isolated is not None:
            return isolated
        pkg = ecosystem_package_name(tool_name, install_package)
        brew_pkg = BREW_FORMULA_NAMES.get(tool_name)
        if (
            brew_pkg
            and env.has(PackageManager.BREW)
            and (
                _is_homebrew_context(env)
                or not (env.has(PackageManager.UV) or env.has(PackageManager.PIP))
            )
        ):
            return f"brew install {brew_pkg}"
        if not (env.has(PackageManager.UV) or env.has(PackageManager.PIP)):
            return f"Install {tool_name} via pip/uv (neither found in PATH)"
        return f"{_pip_cmd(env)} '{pkg}>={tool_version}'"

    def upgrade_hint(
        self,
        env: InstallEnvironment,
        tool_name: str,
        tool_version: str,
        install_package: str | None,
        install_component: str | None,
    ) -> str:
        """Generate pip upgrade hint.

        Args:
            env: The current install environment.
            tool_name: Canonical tool name.
            tool_version: Expected version.
            install_package: Package name override.
            install_component: Unused for pip.

        Returns:
            Shell command string.
        """
        isolated = isolated_install_hint(tool_name)
        if isolated is not None:
            return isolated
        pkg = ecosystem_package_name(tool_name, install_package)
        brew_pkg = BREW_FORMULA_NAMES.get(tool_name)
        if (
            brew_pkg
            and env.has(PackageManager.BREW)
            and (
                _is_homebrew_context(env)
                or not (env.has(PackageManager.UV) or env.has(PackageManager.PIP))
            )
        ):
            return f"brew upgrade {brew_pkg}"
        if not (env.has(PackageManager.UV) or env.has(PackageManager.PIP)):
            return f"Upgrade {tool_name} via pip/uv (neither found in PATH)"
        return f"{_pip_cmd(env)} --upgrade '{pkg}>={tool_version}'"

    def pinned_hint(
        self,
        env: InstallEnvironment,
        tool: ManifestTool,
    ) -> str:
        """Generate a pip command that installs exactly the pinned version.

        The reinstall flag makes the command replace an installed release
        whether it is older, newer or the same version (#3567). Homebrew
        installs whatever its formula ships, so where Homebrew owns the tool
        the answer is a manual step that names the pinned pip command.

        Args:
            env: The current install environment.
            tool: Manifest entry of the tool.

        Returns:
            Shell command string, or a manual-action message.
        """
        pkg = ecosystem_package_name(tool.name, tool.install_package)
        spec = f"'{pkg}=={tool.version}'"
        isolated = isolated_pinned_hint(tool.name, pkg, tool.version)
        if isolated is not None:
            return isolated
        has_pip = env.has(PackageManager.UV) or env.has(PackageManager.PIP)
        brew_pkg = BREW_FORMULA_NAMES.get(tool.name)
        if (
            brew_pkg
            and env.has(PackageManager.BREW)
            and (_is_homebrew_context(env) or not has_pip)
        ):
            return (
                f"Install {pkg} {tool.version} by hand: Homebrew installs "
                f"whatever version its formula ships, so run "
                f"`brew uninstall {brew_pkg}`, then `python3 -m pip install "
                f"--force-reinstall {spec}`"
            )
        if not has_pip:
            return (
                f"Install {pkg} {tool.version} via pip/uv (neither found in "
                f"PATH): `python3 -m pip install --force-reinstall {spec}`"
            )
        if env.has(PackageManager.UV):
            return f"uv pip install --reinstall-package {pkg} {spec}"
        return f"pip install --force-reinstall {spec}"


def _pip_cmd(env: InstallEnvironment) -> str:
    """Return the preferred pip install command prefix."""
    return "uv pip install" if env.has(PackageManager.UV) else "pip install"


def _is_homebrew_context(env: InstallEnvironment) -> bool:
    """Check if the environment is a Homebrew install with brew available."""
    return env.has(PackageManager.BREW) and env.install_context in (
        InstallContext.HOMEBREW_FULL,
        InstallContext.HOMEBREW_BIN,
    )


register_strategy(PipStrategy())
