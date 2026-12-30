"""Tool installation planning and execution.

Handles installing, upgrading, and managing external tools used by lintro.
Delegates to the appropriate package manager (pip, npm, cargo, rustup, or
install-tools.sh for binary downloads) based on the tool's install type.

Usage:
    from lintro.tools.core.tool_installer import ToolInstaller
    from lintro.tools.core.tool_registry import ManifestRegistry
    from lintro.tools.core.install_context import RuntimeContext

    registry = ManifestRegistry.load()
    context = RuntimeContext.detect()
    installer = ToolInstaller(registry, context)

    plan = installer.plan(tools=["hadolint", "gitleaks"])
    results = installer.execute(plan)
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess  # nosec B404 - subprocess is the core mechanism for invoking external tools; all invocations use shell=False
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from loguru import logger

from lintro.enums.install_context import PackageManager
from lintro.enums.install_outcome import InstallOutcome
from lintro.tools.core.install_context import RuntimeContext
from lintro.tools.core.install_destination import (
    InstallDestination,
    clear_probe_cache,
    has_control_characters,
    install_destination,
    path_export_line,
)
from lintro.tools.core.install_hints import (
    SCRIPT_HINT_PREFIX,
    SCRIPT_REPLACEABLE_TOOLS,
    has_install_script,
    install_script_path,
    is_brew_managed,
    is_manual_hint,
)
from lintro.tools.core.install_plan import InstallPlan, InstallResult
from lintro.tools.core.install_strategies import get_strategy
from lintro.tools.core.install_strategies.npm_companions import (
    global_node_modules,
    package_json_additions,
)
from lintro.tools.core.install_strategies.npm_strategy import (
    NpmStrategy,
    ProjectPin,
    known_bad_declared_hint,
    project_pin,
    refused_declaration,
    whole_project_install_root,
)
from lintro.tools.core.install_strategies.package_names import script_tool_name
from lintro.tools.core.manifest_models import KnownBadVersion
from lintro.tools.core.node_fallback import REGISTRY_RUNNERS
from lintro.tools.core.npm_package_version import (
    package_json_source,
    package_json_version,
)
from lintro.tools.core.tool_registry import ManifestRegistry, ManifestTool
from lintro.tools.core.update_channels import WRAPPER_PROBE_NAMES
from lintro.tools.core.version_checking import version_probe_answered
from lintro.tools.core.version_parsing import (
    compare_versions,
    extract_version_from_output,
    find_known_bad_version,
    version_refusal,
)

#: ``install-tools.sh`` flag that replaces an executable already on PATH
#: instead of keeping it (#3567).
SCRIPT_REPLACE_FLAG = "--replace"

#: Environment variable telling ``install-tools.sh`` which Python runs its
#: post-install version check, so the check reads the same lintro.
SCRIPT_PYTHON_ENV = "LINTRO_PYTHON"

#: Exit status ``install-tools.sh`` and its post-install check use for "the
#: install ran, but the version found on PATH is refused". Every other
#: non-zero status is a failed install (download, checksum, usage). An
#: unusual value, so a stray command status under ``set -e`` is unlikely to
#: be read as a refusal.
SCRIPT_EXIT_REFUSED = 42


def tool_executable(command: Sequence[str]) -> str | None:
    """Return the executable a version command probes, if it names one.

    ``cargo audit --version`` runs ``cargo-audit``, so that is the binary to
    find; ``sh``/``bash`` wrappers and a bare ``cargo`` name no tool binary.

    Args:
        command: A tool's version command, as resolved for this run.

    Returns:
        The tool's own executable name or path, or None when only a wrapper
        is known.
    """
    if not command:
        return None
    main = command[0]
    if main == "cargo":
        if len(command) > 1 and not command[1].startswith("-"):
            return f"cargo-{command[1]}"
        return None
    if main in _INDIRECT_PROBE_COMMANDS:
        return None
    return main


def versions_equal(left: str, right: str) -> bool:
    """Report whether two version strings name the same release.

    Args:
        left: One version.
        right: The other.

    Returns:
        True when they compare equal; False when they differ or cannot be
        compared.
    """
    try:
        return compare_versions(left, right) == 0
    except ValueError:
        return False


#: Version-probe entrypoints that run a wrapper or host binary rather than the
#: tool's own executable, so they cannot prove the tool is on PATH.
_INDIRECT_PROBE_COMMANDS = WRAPPER_PROBE_NAMES

# Re-export so existing ``from lintro.tools.core.tool_installer import InstallPlan``
# continues to work.
__all__ = [
    "InstallPlan",
    "InstallResult",
    "ToolInstaller",
    "has_path_separator",
    "is_resolved_command_discoverable",
    "package_json_source",
    "package_json_version",
    "resolve_version_command",
]


def _script_env() -> dict[str, str]:
    """Return the environment ``install-tools.sh`` runs with.

    The script's post-install check runs under the Python running lintro,
    so it reads the same manifest; a frozen build has no such interpreter
    and the script falls back to its own lookup.

    Returns:
        A copy of the process environment.
    """
    env = dict(os.environ)
    if not getattr(sys, "frozen", False):
        env[SCRIPT_PYTHON_ENV] = sys.executable
    return env


def has_path_separator(argv0: str) -> bool:
    """Return whether *argv0* names a path rather than a bare command.

    Uses the platform's own separators so the answer agrees with
    :meth:`pathlib.Path.is_absolute` (a backslash counts on Windows only).

    Args:
        argv0: First element of a command argv.

    Returns:
        True when *argv0* contains a path separator.
    """
    return any(sep is not None and sep in argv0 for sep in (os.sep, os.altsep))


def _is_wrapper_probe(command: Sequence[str]) -> bool:
    """Return whether *command* probes a wrapper or host binary, not the tool.

    Args:
        command: Version-command argv (manifest or resolved).

    Returns:
        True when argv[0] is ``sh``/``bash``/``cargo`` or contains a path
        separator.
    """
    if not command:
        return False
    main_cmd = command[0]
    return main_cmd in _INDIRECT_PROBE_COMMANDS or has_path_separator(main_cmd)


def _is_node_modules_bin(path: Path) -> bool:
    """Return whether *path* is an executable under ``node_modules/.bin``.

    Args:
        path: Candidate executable path.

    Returns:
        True when the immediate parent directory is ``node_modules/.bin``.
    """
    return path.parent.name == ".bin" and path.parent.parent.name == "node_modules"


def resolve_version_command(
    tool: ManifestTool,
    *,
    context: RuntimeContext,
) -> list[str]:
    """Resolve a tool's version command the way a run will resolve it.

    For npm-installed tools the manifest's ``version_command`` names a bare
    binary, which only ever finds a global install. Since #1811 a run
    resolves ``node_modules/.bin`` first, so planning, post-install
    verification, and doctor must share this helper rather than each calling
    ``shutil.which`` on PATH. The Node chain is
    :func:`lintro.plugins.execution_preparation.get_executable_command`;
    ``bunx``/``npx`` is the registry fallback, not an install, so this helper
    returns the original manifest command in that case (the caller must not
    treat the runner as evidence the tool is installed).

    Under ``--global`` inside a Node project the requested target is the
    global one, so the project's ``node_modules/.bin`` is not consulted: the
    tool resolves from ``PATH`` without any ``node_modules/.bin`` directory
    on it, as a run outside the project would resolve it (#3644). When it is
    not there the manifest command is returned and
    :func:`probes_global_target` tells callers to treat it as absent.

    Args:
        tool: Tool whose version command is being resolved.
        context: Runtime context supplying the detected Node project root.

    Returns:
        Argv list to run for the version probe.
    """
    command = list(tool.version_command)
    if tool.install_type != "npm":
        return command
    # Wrapper probes cannot answer whether the tool itself is discoverable
    # (`sh`/`bash`/`cargo`, or an argv[0] containing `/`). Leave them as
    # the manifest wrote them — the same set `_verify_discoverable` used
    # before this helper existed — instead of splicing the Node chain on.
    if _is_wrapper_probe(command):
        return command
    if probes_global_target(tool, context=context):
        project = context.environment.node_project
        found = _which_outside_node_modules(
            command[0],
            project_root=project.root if project is not None else None,
        )
        return [found, *command[1:]] if found is not None else command

    from lintro.plugins.execution_preparation import get_executable_command

    project = context.environment.node_project
    resolved = get_executable_command(
        tool.name,
        cwd=project.root if project is not None else None,
    )
    # bunx/npx is the registry fallback, not an install. Treating it as
    # already_ok would skip the project-local add this path exists to make.
    if not resolved or resolved[0] in REGISTRY_RUNNERS:
        return command
    return [*resolved, *command[1:]]


def probes_global_target(tool: ManifestTool, *, context: RuntimeContext) -> bool:
    """Report whether *tool* must be found in the global target, not the project.

    True for an npm tool, outside the wrapper probes, when ``--global`` is
    requested inside a Node project. :func:`resolve_version_command` then
    returns an absolute path only when the tool is installed outside any
    ``node_modules/.bin``; a bare command means it is not (#3644).

    Args:
        tool: Tool being probed.
        context: Runtime context supplying the install environment.

    Returns:
        True when only a global install counts.
    """
    env = context.environment
    return (
        tool.install_type == "npm"
        and env.prefer_global
        and env.node_project is not None
        and not _is_wrapper_probe(list(tool.version_command))
    )


def _which_outside_node_modules(
    binary: str,
    *,
    project_root: Path | None,
) -> str | None:
    """Find *binary* on PATH, skipping every ``node_modules/.bin`` directory.

    No Node package manager installs globally into a ``node_modules/.bin``
    (npm uses ``<prefix>/bin``, bun ``~/.bun/bin``, pnpm ``PNPM_HOME``,
    yarn its own bin directory). Such a directory is on PATH only inside a
    package script, where it is the project's. A PATH entry is skipped when
    either its spelling or the directory it resolves to is one, so a
    symlinked alias of the project's ``node_modules/.bin`` does not count
    (#3644). An executable that resolves into the project's own
    ``node_modules`` is skipped too, whichever directory links to it. The
    search goes on through later entries, so a global install behind a
    skipped one is still found; a global executable that is itself a
    symlink into the global package directory, a Homebrew formula or a
    launcher script outside the project all count.

    Args:
        binary: Executable name.
        project_root: Root of the enclosing Node project, when there is one.

    Returns:
        The executable's path, or None when nothing outside the project's
        ``node_modules`` has it.
    """
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry or _is_node_modules_bin_dir(Path(entry)):
            continue
        canonical = _canonical(Path(entry))
        if canonical is None or _is_node_modules_bin_dir(canonical):
            continue
        found = shutil.which(binary, path=entry)
        if found is None:
            continue
        target = _canonical(Path(found))
        if target is None or _inside_project_node_modules(target, project_root):
            continue
        # A relative PATH entry gives a relative path, which callers would
        # take for "not a global install"; keep the link's own name.
        return os.path.abspath(found)
    return None


def _canonical(path: Path) -> Path | None:
    """Resolve every symlink in *path*.

    Args:
        path: A PATH entry or an executable found in one.

    Returns:
        The canonical path, or None when it cannot be resolved: a broken
        link, a symlink loop, or a component that cannot be read. Nothing
        runs from such an entry, so callers skip it.
    """
    try:
        return path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None


def _is_node_modules_bin_dir(path: Path) -> bool:
    """Return whether a directory is a ``node_modules/.bin`` directory.

    Args:
        path: A PATH entry, as written or resolved.

    Returns:
        True when the path ends in ``node_modules/.bin``.
    """
    return path.name == ".bin" and path.parent.name == "node_modules"


def _inside_project_node_modules(target: Path, project_root: Path | None) -> bool:
    """Return whether a resolved executable lives in the project's packages.

    Args:
        target: Canonical path of an executable.
        project_root: Root of the enclosing Node project, or None.

    Returns:
        True when *target* is under a ``node_modules`` directory inside the
        project, including a nested workspace package's.
    """
    root = _canonical(project_root) if project_root is not None else None
    if root is None:
        return False
    try:
        relative = target.relative_to(root)
    except ValueError:
        return False
    return "node_modules" in relative.parts


def is_resolved_command_discoverable(command: Sequence[str]) -> bool:
    """Report whether a resolved version-command argv shows the tool is installed.

    Planning, post-install verification, and doctor share this probe so they
    cannot disagree about a project-local ``node_modules/.bin`` binary.

    * An argv whose first element is ``bunx``/``npx`` is the registry
      fallback, not an install — not discoverable.
    * An absolute path under ``node_modules/.bin`` that exists is
      discoverable even when that directory is not on PATH.
    * Any other argv[0] that names a path (relative or absolute) is
      discoverable exactly when that file exists: a missing file cannot run.
    * Wrapper probes (``sh``/``bash``/``cargo``) cannot answer whether the
      tool itself is discoverable, so they count as discoverable.
    * Anything else is discoverable only when ``shutil.which`` finds it.

    Args:
        command: Argv returned by :func:`resolve_version_command`.

    Returns:
        False only when the tool's own executable is provably absent; True
        when it resolves or when no on-PATH probe applies.
    """
    if not command:
        return True

    main_cmd = command[0]
    if main_cmd in REGISTRY_RUNNERS:
        return False

    main_path = Path(main_cmd)
    if main_path.is_absolute() and _is_node_modules_bin(main_path):
        return main_path.exists()

    if has_path_separator(main_cmd):
        return main_path.exists()

    if _is_wrapper_probe(command):
        return True

    return shutil.which(main_cmd) is not None


class ToolInstaller:
    """Plans and executes tool installations.

    Uses the RuntimeContext to generate appropriate install commands for the
    current platform and installation method.
    """

    def __init__(
        self,
        registry: ManifestRegistry,
        context: RuntimeContext,
    ) -> None:
        """Initialize the installer with registry and context."""
        self._registry = registry
        self._context = context
        self._global_roots: dict[PackageManager, Path | None] = {}

    def plan(
        self,
        tools: list[str] | None = None,
        *,
        profile: str | None = None,
        upgrade: bool = False,
        detected_langs: list[str] | None = None,
    ) -> InstallPlan:
        """Create an installation plan.

        Args:
            tools: Specific tool names to install. If None, uses profile.
            profile: Profile name to resolve tools from.
            upgrade: If True, upgrade already-installed tools.
            detected_langs: Detected languages for profile resolution.

        Returns:
            InstallPlan describing what will happen.
        """
        plan = InstallPlan()
        # A package manager's global directory is asked for once per plan.
        self._global_roots.clear()

        # Determine which tools to consider
        if tools is not None:
            tools = list(dict.fromkeys(tools))  # deduplicate, preserve order
            unknown = [n for n in tools if n not in self._registry]
            if unknown:
                logger.warning(
                    "Unknown tools (not in registry): {}",
                    ", ".join(unknown),
                )
            tool_list = [self._registry.get(n) for n in tools if n in self._registry]
        elif profile:
            tool_list = self._registry.tools_for_profile(
                profile,
                detected_langs,
            )
        else:
            tool_list = self._registry.all_tools()

        for tool in tool_list:
            self._plan_tool(plan, tool, upgrade=upgrade)

        return plan

    @staticmethod
    def _is_manual_hint(hint: str) -> bool:
        """Check if an install hint is a human-only message, not an executable command.

        Args:
            hint: Install/upgrade command string.

        Returns:
            True if the hint requires manual action.
        """
        return is_manual_hint(hint)

    def _plan_tool(
        self,
        plan: InstallPlan,
        tool: ManifestTool,
        *,
        upgrade: bool,
    ) -> None:
        """Plan installation for a single tool.

        Args:
            plan: Plan to add to.
            tool: Tool to plan for.
            upgrade: Whether to upgrade if already installed.
        """
        # Check current installation status first — tool may already be on PATH
        # even if its package manager isn't available
        installed_version = self._get_installed_version(tool)

        if installed_version:
            self._plan_installed_tool(
                plan,
                tool,
                installed_version,
                upgrade=upgrade,
            )
            return

        # Missing prerequisites → manual install (not a hard skip)
        skip_reason = self._check_prerequisites(tool)
        if skip_reason:
            plan.manual.append((tool, skip_reason))
            return

        hint = self._get_install_command(tool)
        if self._is_manual_hint(hint):
            if self._has_install_script(tool):
                hint = f"{SCRIPT_HINT_PREFIX} ({tool.name})"
            else:
                plan.manual.append((tool, hint))
                return
        plan.to_install.append((tool, hint))
        self._note_project_install(plan, tool, hint)

    def _plan_installed_tool(
        self,
        plan: InstallPlan,
        tool: ManifestTool,
        installed_version: str,
        *,
        upgrade: bool,
    ) -> None:
        """Plan a tool that is already installed.

        Args:
            plan: Plan to add to.
            tool: Tool to plan for.
            installed_version: The tool's installed version.
            upgrade: Whether to upgrade if below the recommended version.
        """
        # A refused release is replaced whatever its version and whether or
        # not --upgrade was given: `lintro check` will not run it (#3567).
        entry = find_known_bad_version(installed_version, tool.known_bad_versions)
        if entry is not None:
            self._plan_known_bad(plan, tool, installed_version, entry)
            return
        # The project's own pin is checked before lintro's recommendation: an
        # installed version above the recommendation can still be outside
        # what the project declares (#3644).
        env = self._context.environment
        pin = project_pin(env, tool)
        if pin is not None:
            self._plan_project_pinned(plan, tool, installed_version, pin)
            return
        # A declaration lintro refuses to restore (below the minimum, or a
        # range that cannot reach it) stops an installed tool exactly as it
        # stops a missing one, and nothing is planned for its companions.
        refusal = refused_declaration(env, tool)
        if refusal is not None:
            plan.manual.append((tool, refusal))
            return
        meets_min = self._version_meets_minimum(installed_version, tool.min_version)
        if self._version_meets_minimum(installed_version, tool.version):
            if not self._plan_companions(plan, tool, installed_version):
                plan.already_ok.append(tool)
            return
        if not upgrade and (meets_min or tool.min_version == tool.version):
            plan.outdated.append((tool, installed_version))
            return
        skip_reason = self._check_prerequisites(tool)
        if skip_reason:
            plan.manual.append((tool, skip_reason))
            return
        hint = self._get_install_command(tool, upgrade=True)
        if self._is_manual_hint(hint):
            if not self._has_install_script(tool):
                plan.manual.append((tool, hint))
                return
            hint = f"{SCRIPT_HINT_PREFIX} ({tool.name})"
        plan.to_upgrade.append((tool, installed_version, hint))
        self._note_project_install(plan, tool, hint)

    def _plan_known_bad(
        self,
        plan: InstallPlan,
        tool: ManifestTool,
        installed_version: str,
        entry: KnownBadVersion,
    ) -> None:
        """Plan replacing an installed known-bad release with the pinned one.

        The release is replaced whether it is older, the same as or newer
        than the pin, for every install type, with a command that installs
        exactly ``tool.version`` (#3567). Where no such command can run here
        the tool goes to the manual list with a step that names the pinned
        version. A project pin of an npm tool still wins (#3644): when it
        allows the refused release lintro does not rewrite it, and otherwise
        the project's declared version is restored.

        Args:
            plan: Plan to add to.
            tool: Installed tool.
            installed_version: The installed, refused version.
            entry: The known-bad entry that names it.
        """
        why = (
            f"{tool.name} {installed_version} is known to give wrong results: "
            f"{entry.reason} (see {entry.reference})"
        )
        own_entry = find_known_bad_version(tool.version, tool.known_bad_versions)
        if own_entry is not None:
            plan.manual.append(
                (
                    tool,
                    f"Install {tool.name} by hand at a release lintro does not "
                    f"refuse: lintro's pin {tool.version} is itself on the "
                    f"known-bad list ({own_entry.versions}), so lintro has no "
                    f"version to replace {installed_version} with\n{why}",
                ),
            )
            return
        env = self._context.environment
        pin = project_pin(env, tool)
        if pin is not None:
            if pin.admits(installed_version):
                hint = known_bad_declared_hint(env, tool, pin, installed_version)
                plan.manual.append((tool, f"{hint}\n{why}"))
                return
            plan.replacement_notes[tool.name] = (
                f"{why}; restoring the version package.json declares"
            )
            self._plan_project_pinned(
                plan,
                tool,
                installed_version,
                pin,
                manual_context=(
                    f"{why}; package.json declares {pin.declared}, which is "
                    f"the version to restore"
                ),
            )
            return
        refusal = refused_declaration(env, tool)
        if refusal is not None:
            plan.manual.append((tool, f"{refusal}\n{why}"))
            return
        command = self._replacement_command(tool)
        skip_reason = (
            None
            if command.startswith(SCRIPT_HINT_PREFIX)
            else self._check_prerequisites(tool)
        )
        if skip_reason is not None or self._is_manual_hint(command):
            plan.manual.append(
                (tool, f"{self.manual_pinned_step(tool, skip_reason)}\n{why}"),
            )
            return
        plan.to_upgrade.append((tool, installed_version, command))
        plan.replacement_notes[tool.name] = f"{why}; replacing it with {tool.version}"
        self._note_project_install(plan, tool, command)

    def _replacement_command(self, tool: ManifestTool) -> str:
        """Return the command that replaces an installed release with the pin.

        A binary tool goes through ``install-tools.sh --replace`` when the
        script ships with this install and can install exactly the pin there
        (:data:`SCRIPT_REPLACEABLE_TOOLS`; not cppcheck, which comes from
        brew or apt): it downloads the pinned release, checksum-verified
        where the release publishes checksums, where Homebrew would install
        whatever its formula ships.

        Args:
            tool: Tool to replace.

        Returns:
            The command, the script marker, or a manual-action message.
        """
        if (
            tool.install_type == "binary"
            and script_tool_name(tool.name) in SCRIPT_REPLACEABLE_TOOLS
            and self._has_install_script(tool)
        ):
            return f"{SCRIPT_HINT_PREFIX} {SCRIPT_REPLACE_FLAG} ({tool.name})"
        return self._pinned_hint(tool)

    def _pinned_hint(self, tool: ManifestTool) -> str:
        """Return the strategy's command that installs exactly ``tool.version``.

        Args:
            tool: Tool to install.

        Returns:
            Shell command string, or a manual-action message.
        """
        strategy = get_strategy(tool.install_type)
        if strategy is None:
            return f"Install {tool.name} {tool.version} manually"
        return strategy.pinned_hint(self._context.environment, tool)

    def manual_pinned_step(
        self,
        tool: ManifestTool,
        skip_reason: str | None = None,
    ) -> str:
        """Say how to install exactly ``tool.version`` by hand.

        Args:
            tool: Tool to install.
            skip_reason: Why lintro cannot run the command here, if it can't.

        Returns:
            A manual-action message that names the pinned version.
        """
        hint = self._pinned_hint(tool)
        if self._is_manual_hint(hint):
            return hint if skip_reason is None else f"{hint} ({skip_reason})"
        because = f" ({skip_reason})" if skip_reason is not None else ""
        return f"Install {tool.name} {tool.version} by hand{because}: `{hint}`"

    def _plan_project_pinned(
        self,
        plan: InstallPlan,
        tool: ManifestTool,
        installed_version: str,
        pin: ProjectPin,
        *,
        manual_context: str | None = None,
    ) -> None:
        """Plan an installed tool whose project pin wins over lintro's.

        When the installed version is one the declaration allows, the tool
        counts as installed and its companions are still brought into place.
        Otherwise, whether the installed version is newer or older than the
        pin, the project's dependencies are restored exactly as for a
        declared tool that is missing, with each undeclared companion added
        at lintro's pin (#3644). This holds when the pin names lintro's own
        version too; only a pin naming another version gets the note about
        the difference. ``lintro install`` and ``--upgrade`` plan it alike.

        A restore that cannot run (Yarn 1 refuses it, #3539) goes to the
        manual list, where the plan's notes are not shown, so the reason it
        was wanted and the declared version are part of the manual step.

        Args:
            plan: Plan to add to.
            tool: Installed tool.
            installed_version: The tool's installed version.
            pin: The project's pin of the tool.
            manual_context: Why the restore is wanted, for a manual step;
                defaults to the installed version differing from the
                declaration.
        """
        if pin.note is not None:
            plan.project_pin_notes[tool.name] = pin.note
        if pin.admits(installed_version):
            if not self._plan_companions(plan, tool, installed_version):
                plan.already_ok.append(tool)
            return
        skip_reason = self._check_prerequisites(tool)
        if skip_reason:
            plan.manual.append((tool, skip_reason))
            return
        hint = self._get_install_command(tool)
        if self._is_manual_hint(hint):
            context = manual_context or (
                f"{pin.package} {installed_version} is installed but "
                f"package.json declares {pin.declared}"
            )
            plan.manual.append((tool, f"{hint}\n{context}"))
            return
        plan.to_install.append((tool, hint))
        self._note_project_install(plan, tool, hint)
        drift = (
            f"{pin.package} {installed_version} is installed but package.json "
            f"declares {pin.declared}; `{hint}` restores the declared version"
        )
        plan.project_pin_notes[tool.name] = (
            drift if pin.note is None else f"{drift}, and {pin.note}"
        )

    def _plan_companions(
        self,
        plan: InstallPlan,
        tool: ManifestTool,
        installed_version: str,
    ) -> bool:
        """Plan the companions of a tool that is already at lintro's version.

        The tool's own version says nothing about its companions: a preset
        can be missing, or a lintro upgrade can move only the preset's pin.
        Companion state is read from the ``node_modules`` of the requested
        target only (#3621); see :meth:`_companion_root`.

        Args:
            plan: Plan to add to.
            tool: Installed tool, already at or above its recommended version.
            installed_version: The tool's installed version.

        Returns:
            True when a companion action (or a manual hint for one) was
            planned, so the tool is not reported as already installed.
        """
        strategy = get_strategy(tool.install_type)
        if not tool.companions or not isinstance(strategy, NpmStrategy):
            return False
        env = self._context.environment
        root = self._companion_root()
        repair = strategy.companion_hint(env, tool, root=root)
        if repair is None:
            return False
        command = repair.command
        if self._is_manual_hint(command):
            plan.manual.append((tool, command))
        elif repair.upgrading:
            plan.to_upgrade.append((tool, installed_version, command))
        else:
            plan.to_install.append((tool, command))
        notes = list(repair.notes)
        if root is None:
            manager, _source = env.node_manager()
            notes.append(
                f"{manager} did not report its global package directory, so "
                f"lintro cannot tell which companions are installed there and "
                f"installs them at their pins again",
            )
        if notes:
            plan.companion_notes[tool.name] = "; ".join(notes)
        self._note_project_install(plan, tool, command)
        return True

    def _pending_companion_command(self, tool: ManifestTool) -> str | None:
        """Return the companion command still needed after an install ran.

        Re-reads the requested target the way planning does, so a command
        that exited zero without bringing every companion into place is not
        reported as a success. When the target's directory is unknown the
        plan already said so and nothing can be checked.

        Args:
            tool: Tool whose install command exited zero.

        Returns:
            The command planning would emit now, or None when every
            companion is in place or the target cannot be read.
        """
        strategy = get_strategy(tool.install_type)
        if not tool.companions or not isinstance(strategy, NpmStrategy):
            return None
        root = self._companion_root()
        if root is None:
            return None
        repair = strategy.companion_hint(self._context.environment, tool, root=root)
        return repair.command if repair is not None else None

    def _companion_root(self) -> Path | None:
        """Return the ``node_modules`` of the target this install writes to.

        A project install reads the project's own ``node_modules``. A global
        install asks the package manager for its global directory, once per
        plan, and only when a tool with companions needs it; where the tool's
        executable lives is not evidence, since it may be a wrapper or belong
        to another target.

        Returns:
            The directory, or None when the global directory could not be
            determined.
        """
        env = self._context.environment
        project = env.node_project
        if project is not None and not env.installs_globally():
            return project.root / "node_modules"
        manager, _source = env.node_manager()
        if manager not in self._global_roots:
            self._global_roots[manager] = global_node_modules(manager)
        return self._global_roots[manager]

    def _note_project_install(
        self,
        plan: InstallPlan,
        tool: ManifestTool,
        command: str,
    ) -> None:
        """Record what a planned npm command does to the Node project.

        Notes a command that installs the whole project, the companion
        packages a command adds to the project's ``package.json``, and a
        project pin of the tool that the command keeps (#3644).

        Args:
            plan: Plan to annotate.
            tool: Tool the command was planned for.
            command: The planned install command.
        """
        if tool.install_type != "npm":
            return
        env = self._context.environment
        root = whole_project_install_root(env, command)
        if root is not None:
            plan.project_installs[tool.name] = root
        added = package_json_additions(env, tool, command)
        if added and env.node_project is not None:
            plan.package_json_additions[tool.name] = (env.node_project.root, added)
        if root is not None or added:
            pin = project_pin(env, tool)
            if pin is not None and pin.note is not None:
                plan.project_pin_notes[tool.name] = pin.note

    def _check_prerequisites(self, tool: ManifestTool) -> str | None:
        """Check if prerequisites for installing a tool are met.

        Delegates to the install strategy for the tool's install_type.

        Args:
            tool: Tool to check.

        Returns:
            Skip reason string, or None if prerequisites are met.
        """
        strategy = get_strategy(tool.install_type)
        if strategy is None:
            return None
        return strategy.check_prerequisites(self._context.environment, tool.name)

    def _get_installed_version(self, tool: ManifestTool) -> str | None:
        """Get the currently installed version of a tool.

        Args:
            tool: Tool to check.

        Returns:
            Version string or None if not installed.
        """
        if not tool.version_command:
            return None

        command = self._resolved_version_command(tool)
        main_cmd = command[0]
        if main_cmd in REGISTRY_RUNNERS:
            return None
        if self._absent_from_global_target(tool, command):
            return None
        if (
            main_cmd not in _INDIRECT_PROBE_COMMANDS
            and not Path(main_cmd).is_absolute()
            and not shutil.which(main_cmd)
        ):
            return None
        if package_json_source(tool) is not None:
            # Read from the tool's own package.json, never run (#3758).
            return package_json_version(tool, command)

        try:
            result = subprocess.run(  # nosec B603 - argv is an internally-built list run with shell=False; binary resolved from a known command, no user shell input
                command,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            output = result.stdout + result.stderr
            if not version_probe_answered(command, result.returncode, output):
                return None
            return extract_version_from_output(output, tool.name)
        except (subprocess.TimeoutExpired, OSError):
            return None
        except ValueError as exc:
            # Unknown/unparseable tool output must not abort an install batch.
            logger.debug(f"Version probe failed for {tool.name}: {exc}")
            return None

    def _resolved_version_command(self, tool: ManifestTool) -> list[str]:
        """Resolve a tool's version command the way the run will resolve it.

        Delegates to :func:`resolve_version_command` so planning, post-install
        verification, and doctor share one Node resolution path.

        Args:
            tool: Tool whose version command is being resolved.

        Returns:
            Argv list to run for the version probe.
        """
        return resolve_version_command(tool, context=self._context)

    @staticmethod
    def _version_meets_minimum(installed: str, minimum: str) -> bool:
        """Check if installed version meets the minimum requirement.

        Delegates to version_parsing.compare_versions which uses the
        packaging library for robust PEP 440 version comparison.

        Args:
            installed: Installed version string.
            minimum: Minimum required version string.

        Returns:
            True if installed >= minimum.
        """
        try:
            return compare_versions(installed, minimum) >= 0
        except ValueError as exc:
            logger.debug(
                f"Version comparison failed for {installed!r} vs {minimum!r}: {exc}",
            )
            return False

    def _get_install_command(
        self,
        tool: ManifestTool,
        *,
        upgrade: bool = False,
    ) -> str:
        """Get the install command string for a tool.

        Delegates to the install strategy for the tool's install_type.

        Args:
            tool: Tool to generate command for.
            upgrade: If True, generate an upgrade command.

        Returns:
            Shell command string.
        """
        strategy = get_strategy(tool.install_type)
        env = self._context.environment
        if strategy is None:
            return (
                f"Upgrade {tool.name} manually"
                if upgrade
                else f"Install {tool.name} manually"
            )
        if tool.known_bad_versions:
            # A range, "latest" or a Homebrew formula can resolve to a refused
            # release, so a tool with a known-bad list installs only its pin
            # (#3567). npm commands already name the pin, and also restore a
            # project's own declaration, so only their Homebrew form changes.
            hint = strategy.tool_hint(env, tool, upgrade=upgrade)
            if tool.install_type == "npm" and not hint.startswith("brew "):
                return hint
            return strategy.pinned_hint(env, tool)
        if upgrade:
            hint = strategy.tool_hint(env, tool, upgrade=True)
            # For brew upgrades, validate that brew actually manages this
            # package — if not, use the non-brew install command instead
            # (strategies may prefer brew when available, so we can't just
            # call install_hint which might also suggest brew).
            if hint.startswith("brew upgrade"):
                brew_pkg = hint.split()[-1] if hint.split() else tool.name
                if not self._is_brew_managed(brew_pkg):
                    pkg = tool.install_package or tool.name
                    hint = f"Upgrade {pkg} manually (not managed by Homebrew)"
            return hint
        return strategy.tool_hint(env, tool, upgrade=False)

    def _install_cwd(self, tool: ManifestTool) -> Path | None:
        """Return the directory an install command should run from.

        Args:
            tool: Tool being installed.

        Returns:
            The detected Node project root for a project-local npm install, or
            None to use the process working directory.
        """
        env = self._context.environment
        if tool.install_type != "npm" or env.installs_globally():
            return None
        return env.node_project.root if env.node_project is not None else None

    @staticmethod
    def _is_brew_managed(package: str) -> bool:
        """Check if a package is installed via Homebrew.

        Args:
            package: Homebrew formula name.

        Returns:
            True if brew manages this package.
        """
        return is_brew_managed(package)

    def execute(self, plan: InstallPlan) -> list[InstallResult]:
        """Execute an installation plan.

        Every planned action is attempted, in order. A non-zero exit or a
        timeout for one tool never aborts the batch: the failure is recorded
        and the next action still runs, so the returned list always has one
        entry per planned action.

        Args:
            plan: The plan to execute.

        Returns:
            List of results for each install/upgrade action, in plan order.
        """
        # Package-manager answers are reused within this batch only; a later
        # batch in the same process (watch, MCP) asks again (#2042).
        clear_probe_cache()
        results: list[InstallResult] = []
        actions: list[tuple[ManifestTool, str]] = [
            *plan.to_install,
            *[(tool, command) for tool, _current_ver, command in plan.to_upgrade],
        ]
        total = len(actions)

        for index, (tool, command) in enumerate(actions, start=1):
            logger.info(f"[{index}/{total}] {tool.name}: {command}")
            result = self._run_install(
                tool,
                command,
                replacing=tool.name in plan.replacement_notes,
            )
            result.step = index
            result.total_steps = total
            logger.info(
                f"[{index}/{total}] {tool.name}: "
                f"{result.outcome.label} — {result.message}",
            )
            results.append(result)

        return results

    def _verify_discoverable(self, tool: ManifestTool) -> bool:
        """Check whether a tool is discoverable after a successful install.

        Reuses :meth:`_resolved_version_command` so a project-local
        ``node_modules/.bin`` binary counts as discoverable even when that
        directory is not on PATH. Only the executable lookup is used as
        evidence. A version probe can fail for reasons that have nothing to
        do with discoverability — a repo-relative wrapper script
        (``bash scripts/...``), a subcommand of another binary
        (``cargo audit``), unparseable output, or a transient error — and
        reporting those as NOT_DISCOVERABLE would mark a genuinely successful
        install as failed and suppress the tool from later quick fixes.

        Args:
            tool: Tool that was just installed.

        Returns:
            False only when the tool's own executable is provably absent;
            True when it resolves or when no on-PATH probe applies.
        """
        if not tool.version_command:
            # Nothing to probe with — trust the exit code.
            return True

        command = self._resolved_version_command(tool)
        if self._absent_from_global_target(tool, command):
            return False
        return is_resolved_command_discoverable(command)

    def _absent_from_global_target(
        self,
        tool: ManifestTool,
        command: Sequence[str],
    ) -> bool:
        """Report whether a ``--global`` probe found no global install.

        Under ``--global`` in a Node project :func:`resolve_version_command`
        answers with an absolute path for a global install and with the
        bare manifest command otherwise. Running that bare command would
        find the project's ``node_modules/.bin`` when a package script put
        it on PATH, so it is not evidence of a global install (#3644).

        Args:
            tool: Tool being probed.
            command: Its resolved version command.

        Returns:
            True when the tool must count as not installed in the target.
        """
        return (
            probes_global_target(
                tool,
                context=self._context,
            )
            and not Path(command[0]).is_absolute()
        )

    _INSTALL_TIMEOUT_SECONDS = 300

    def _run_install(
        self,
        tool: ManifestTool,
        command: str,
        *,
        replacing: bool = False,
    ) -> InstallResult:
        """Run an install command for a tool and classify the outcome.

        Args:
            tool: Tool being installed.
            command: Shell command string.
            replacing: Whether the command replaces an installed known-bad
                release (#3567). The script then runs with ``--replace``,
                and a version that cannot be read afterwards is not a
                success, since the refused release may still be there.

        Returns:
            InstallResult carrying a classified :class:`InstallOutcome`; this
            method never raises, so the caller can continue with the next tool.
        """
        start = time.monotonic()

        try:
            # Script-backed installs: the planner sets the script hint prefix
            # when a helper script is available for binary tools
            if command.startswith(SCRIPT_HINT_PREFIX):
                result = self._install_via_script(tool, replace=replacing)
                if result:
                    return result
                return InstallResult(
                    tool=tool,
                    outcome=InstallOutcome.MANUAL_BLOCKED,
                    message="install-tools.sh not found",
                    duration_seconds=time.monotonic() - start,
                    command=command,
                )

            # Non-executable hints: try install script for binary tools,
            # otherwise report as manual
            if is_manual_hint(command):
                if tool.install_type == "binary":
                    result = self._install_via_script(tool)
                    if result:
                        return result
                return InstallResult(
                    tool=tool,
                    outcome=InstallOutcome.MANUAL_BLOCKED,
                    message=f"Manual install required: {command}",
                    duration_seconds=0.0,
                    command=command,
                )

            # Otherwise run the command directly. Node package managers walk up
            # to the nearest package.json, but running from the project root
            # lintro actually detected removes the ambiguity — a nested cwd must
            # not add a dependency to a manifest lintro never looked at (#2005).
            proc = subprocess.run(  # nosec B603 - argv is an internally-built list run with shell=False; binary resolved from a known command, no user shell input
                shlex.split(command),
                capture_output=True,
                text=True,
                timeout=self._INSTALL_TIMEOUT_SECONDS,
                check=False,
                cwd=self._install_cwd(tool),
            )
            duration = time.monotonic() - start

            if proc.returncode == 0:
                return self._verified_result(
                    tool=tool,
                    command=command,
                    message="Installed successfully",
                    duration=duration,
                    replacing=replacing,
                )
            return InstallResult(
                tool=tool,
                outcome=InstallOutcome.FAILED,
                message=f"Command failed (exit {proc.returncode}): {proc.stderr[:200]}",
                duration_seconds=duration,
                command=command,
            )
        except subprocess.TimeoutExpired:
            minutes = self._INSTALL_TIMEOUT_SECONDS // 60
            return InstallResult(
                tool=tool,
                outcome=InstallOutcome.TIMED_OUT,
                message=f"Installation timed out ({minutes} min)",
                duration_seconds=time.monotonic() - start,
                command=command,
            )
        except OSError as e:
            return InstallResult(
                tool=tool,
                outcome=InstallOutcome.FAILED,
                message=f"OS error: {e}",
                duration_seconds=time.monotonic() - start,
                command=command,
            )

    def _not_discoverable_message(self, tool: ManifestTool, command: str) -> str:
        """Explain a successful command that left the tool undiscoverable.

        Args:
            tool: Tool whose binary could not be found after install.
            command: Install command that ran and exited zero.

        Returns:
            Message naming the directory *command* installed into and the
            PATH remedy, or saying plainly that the directory is unknown,
            rather than a generic "needs manual action".
        """
        destination = self._install_destination(tool, command)
        bin_dir = destination.directory
        # install_destination already refuses such paths; this guard keeps a
        # control character from ever reaching a line meant to be pasted.
        if bin_dir is None or has_control_characters(str(bin_dir)):
            where = (
                f"where {destination.manager} installed it"
                if destination.manager
                else "where it was installed"
            )
            return (
                f"Install command succeeded but {tool.name} is still not "
                f"discoverable, and lintro could not determine {where}; "
                f"find the directory that holds {tool.name} and add it to PATH"
            )
        message = (
            f"Install command succeeded but {tool.name} is still not "
            f"discoverable. It was expected under {bin_dir}, where "
            f"{destination.manager} installs it, and was not found; inspect "
            f"that directory, or add it to PATH"
        )
        export_line = path_export_line(bin_dir)
        if export_line is None:
            return message
        return f"{message}, for example: {export_line}"

    def _install_destination(
        self,
        tool: ManifestTool,
        command: str,
    ) -> InstallDestination:
        """Return where the executed *command* put *tool*'s executable.

        Derived from the command that ran, never from ``install_type``: a
        ``binary`` or ``pip`` tool may have gone through ``brew install``.

        Args:
            tool: Tool whose binary could not be found after install.
            command: Install command that ran.

        Returns:
            Manager name and destination directory (None when unknown).
        """
        return install_destination(command, cwd=self._install_cwd(tool))

    def _verified_result(
        self,
        *,
        tool: ManifestTool,
        command: str,
        message: str,
        duration: float,
        replacing: bool = False,
    ) -> InstallResult:
        """Build the result for a command that exited zero.

        After discoverability, the same local-first probe is re-run for
        version. Exit 0 with a version still below ``min_version`` is
        :attr:`InstallOutcome.STILL_OUTDATED`, not success, so the identical
        command is never re-suggested within this process. A version still
        on the tool's known-bad list is :attr:`InstallOutcome.REFUSED`, and
        so is an unreadable version after a replacement: lintro never
        reports success while a refused release is the one found (#3567).

        Args:
            tool: Tool that was installed.
            command: Command that was run.
            message: Success message to use when the tool is discoverable
                and meets ``min_version``.
            duration: Elapsed seconds for the install.
            replacing: Whether the command replaced a known-bad release.

        Returns:
            InstallResult with SUCCESS, NOT_DISCOVERABLE, REFUSED,
            STILL_OUTDATED, or INCOMPLETE when a companion is still not in
            place or the tool is still outside the project's pin (#3644).
        """
        if not self._verify_discoverable(tool):
            return InstallResult(
                tool=tool,
                outcome=InstallOutcome.NOT_DISCOVERABLE,
                message=self._not_discoverable_message(tool, command),
                duration_seconds=duration,
                command=command,
            )

        installed = self._get_installed_version(tool)
        refused = self._still_refused_message(tool, installed, replacing=replacing)
        if refused is not None:
            return InstallResult(
                tool=tool,
                outcome=InstallOutcome.REFUSED,
                message=refused,
                duration_seconds=duration,
                command=command,
            )
        if (
            installed is not None
            and tool.min_version
            and not self._version_meets_minimum(installed, tool.min_version)
        ):
            return InstallResult(
                tool=tool,
                outcome=InstallOutcome.STILL_OUTDATED,
                message=(
                    f"Install command succeeded but {tool.name} {installed} "
                    f"is still below minimum {tool.min_version}"
                ),
                duration_seconds=duration,
                command=command,
            )

        pin = project_pin(self._context.environment, tool)
        if pin is not None and installed is not None and not pin.admits(installed):
            return InstallResult(
                tool=tool,
                outcome=InstallOutcome.INCOMPLETE,
                message=(
                    f"Install command succeeded but {tool.name} {installed} "
                    f"is still outside the project's declaration "
                    f"{pin.declared}"
                ),
                duration_seconds=duration,
                command=command,
            )

        pending = self._pending_companion_command(tool)
        if pending is not None:
            return InstallResult(
                tool=tool,
                outcome=InstallOutcome.INCOMPLETE,
                message=(
                    f"Install command succeeded but the companion packages of "
                    f"{tool.name} are still not in place; lintro would next "
                    f"run `{pending}`"
                ),
                duration_seconds=duration,
                command=command,
            )

        return InstallResult(
            tool=tool,
            outcome=InstallOutcome.SUCCESS,
            message=message,
            duration_seconds=duration,
            command=command,
        )

    def _still_refused_message(
        self,
        tool: ManifestTool,
        installed: str | None,
        *,
        replacing: bool,
    ) -> str | None:
        """Explain why an install that exited zero did not leave what it should.

        Any install fails when the version found is on the known-bad list. A
        replacement must also leave exactly the pinned version: another
        release, even an allowed one, means the command did not take effect
        (a shadowing install, a resolver that kept a newer release), and an
        unreadable version cannot be confirmed. A replacement that restores
        an npm project's own declaration is checked against that
        declaration instead (#3644).

        Args:
            tool: Tool that was installed.
            installed: The version the post-install probe read, or None.
            replacing: Whether the install replaced a known-bad release.

        Returns:
            The message naming the executable found and the pinned manual
            step, or None when the result is accepted.
        """
        if installed is None:
            if not replacing:
                return None
            state = f"{tool.name} is installed"
            refusal = (
                "its version could not be read, so lintro cannot confirm the "
                "known-bad release is gone"
            )
        elif find_known_bad_version(installed, tool.known_bad_versions) is not None:
            state = f"{tool.name} {installed} is still the version found"
            refusal = (
                version_refusal(
                    installed,
                    minimum=tool.min_version,
                    known_bad=tool.known_bad_versions,
                )
                or ""
            )
        elif (
            replacing
            and project_pin(self._context.environment, tool) is None
            and not versions_equal(installed, tool.version)
        ):
            state = f"{tool.name} {installed} is the version found"
            refusal = (
                f"the replacement was to install exactly {tool.version}, so "
                f"it did not take effect"
            )
        else:
            return None
        return self._refusal_message(tool, state, refusal)

    def _refusal_message(self, tool: ManifestTool, state: str, refusal: str) -> str:
        """Word a refused install result with where the tool was found.

        Args:
            tool: Tool that was installed.
            state: What was found, e.g. ``"ruff 0.1.0 is the version found"``.
            refusal: Why that is refused.

        Returns:
            The message. It names the executable and advises removing a
            shadowing install only when the tool's own executable is known,
            never a wrapper such as ``cargo``.
        """
        executable = tool_executable(self._resolved_version_command(tool))
        found = shutil.which(executable) if executable is not None else None
        step = self.manual_pinned_step(tool)
        if found is None:
            return f"Install command succeeded but {state}: {refusal}. {step}"
        return (
            f"Install command succeeded but {state} at {found}: {refusal}. "
            f"Another install may come first on PATH; remove it. {step}"
        )

    def _script_refusal(
        self,
        tool: ManifestTool,
        proc_stderr: str,
        *,
        command: str,
        duration: float,
        replacing: bool,
    ) -> InstallResult:
        """Classify ``install-tools.sh`` exiting with :data:`SCRIPT_EXIT_REFUSED`.

        The script installed, then its check refused the version on PATH.
        The result is re-derived here so it names the path and the pinned
        step; when lintro's own probe would accept it, the script's refusal
        still stands and its check output is the message.

        Args:
            tool: Tool the script installed.
            proc_stderr: The script's stderr.
            command: The script command that ran.
            duration: Elapsed seconds.
            replacing: Whether the run replaced a known-bad release.

        Returns:
            A non-success result: REFUSED unless lintro's probe found a more
            specific problem (not discoverable, below the minimum).
        """
        result = self._verified_result(
            tool=tool,
            command=command,
            message="Installed via install-tools.sh",
            duration=duration,
            replacing=replacing,
        )
        if not result.success:
            return result
        lines = [line for line in proc_stderr.splitlines() if " at " in line]
        detail = "; ".join(lines) or "install-tools.sh refused the version found"
        return InstallResult(
            tool=tool,
            outcome=InstallOutcome.REFUSED,
            message=f"{detail}. {self.manual_pinned_step(tool)}",
            duration_seconds=duration,
            command=command,
        )

    @staticmethod
    def _has_install_script(tool: ManifestTool) -> bool:
        """Check if an install script exists for a binary tool.

        Args:
            tool: Tool to check.

        Returns:
            True if a script can handle this tool.
        """
        return has_install_script(tool)

    def _install_via_script(
        self,
        tool: ManifestTool,
        *,
        replace: bool = False,
    ) -> InstallResult | None:
        """Try to install a binary tool via install-tools.sh.

        The script checks the installed version against the minimum and the
        known-bad list after it installs, with the Python running lintro, so
        it reads the same manifest.

        Args:
            tool: Binary tool to install.
            replace: Run the script with ``--replace``, so an executable
                already on PATH is replaced with the pinned release (#3567).

        Returns:
            InstallResult if script was found and executed, None otherwise.
        """
        script = install_script_path()
        if not script:
            logger.debug(
                "install-tools.sh not found for binary install "
                "(only available in dev/Homebrew installs, not pip)",
            )
            return None

        tool_arg = script_tool_name(tool.name)
        flags = [SCRIPT_REPLACE_FLAG] if replace else []
        cmd = ["bash", str(script), *flags, "--tools", tool_arg]
        command = shlex.join(cmd)

        start = time.monotonic()
        try:
            proc = subprocess.run(  # nosec B603 - argv is an internally-built list run with shell=False; binary resolved from a known command, no user shell input
                cmd,
                capture_output=True,
                text=True,
                check=False,
                timeout=self._INSTALL_TIMEOUT_SECONDS,
                env=_script_env(),
            )
            duration = time.monotonic() - start

            if proc.returncode == 0:
                return self._verified_result(
                    tool=tool,
                    command=command,
                    message="Installed via install-tools.sh",
                    duration=duration,
                    replacing=replace,
                )
            if proc.returncode == SCRIPT_EXIT_REFUSED:
                return self._script_refusal(
                    tool,
                    proc.stderr,
                    command=command,
                    duration=duration,
                    replacing=replace,
                )
            message = f"install-tools.sh failed: {proc.stderr[:200]}"
            if replace:
                # The script's own refusal can be longer than the excerpt,
                # so the pinned manual step is always stated here.
                message = f"{message}. {self.manual_pinned_step(tool)}"
            return InstallResult(
                tool=tool,
                outcome=InstallOutcome.FAILED,
                message=message,
                duration_seconds=duration,
                command=command,
            )
        except subprocess.TimeoutExpired:
            minutes = self._INSTALL_TIMEOUT_SECONDS // 60
            return InstallResult(
                tool=tool,
                outcome=InstallOutcome.TIMED_OUT,
                message=f"install-tools.sh timed out ({minutes} min)",
                duration_seconds=time.monotonic() - start,
                command=command,
            )
        except OSError as exc:
            return InstallResult(
                tool=tool,
                outcome=InstallOutcome.FAILED,
                message=f"install-tools.sh execution failed: {exc}",
                duration_seconds=time.monotonic() - start,
                command=command,
            )
