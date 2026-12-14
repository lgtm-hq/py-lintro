"""Check installed tools after ``install-tools.sh`` runs (#3567).

``install-tools.sh`` runs this module after a ``--tools`` run, so the script
never finishes green while ``lintro check`` would refuse what it left on
``PATH``:

    python -m lintro.tools.core.installed_version_check [--strict] TOOL...

Each ``TOOL`` is a name ``install-tools.sh --tools`` accepts. A tool whose
executable is not on ``PATH`` is left to the script's own availability
report. A version below the manifest minimum or on the tool's known-bad list
is refused (see :func:`~lintro.tools.core.version_parsing.version_refusal`),
and so, with ``--strict``, is a version that cannot be read. Each refusal is
printed with the step that installs the pinned version by hand.

Exit status: 0 when nothing is refused, :data:`EXIT_REFUSED` when something
is, and anything else when the check itself could not run, so the script can
tell a refusal from a missing manifest or interpreter.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess  # nosec B404 - runs a manifest version command with shell=False
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from lintro.tools.core.install_context import RuntimeContext
from lintro.tools.core.install_strategies.package_names import script_tool_name
from lintro.tools.core.manifest_models import ManifestTool
from lintro.tools.core.tool_installer import ToolInstaller
from lintro.tools.core.tool_registry import ManifestRegistry
from lintro.tools.core.update_channels import WRAPPER_PROBE_NAMES
from lintro.tools.core.version_parsing import (
    extract_version_from_output,
    version_refusal,
)

#: Exit status for "a tool found on PATH is refused".
EXIT_REFUSED = 3

#: Seconds a version command may take before it counts as unreadable.
_PROBE_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class ProbedVersion:
    """What a tool's version command found on ``PATH``.

    Attributes:
        path: The executable the command resolved to.
        version: The version it reported, or None when unreadable.
    """

    path: str
    version: str | None


def probe_on_path(tool: ManifestTool) -> ProbedVersion | None:
    """Run the tool's manifest version command against ``PATH``.

    Args:
        tool: Manifest entry of the tool.

    Returns:
        None when the tool's executable is not on ``PATH``; otherwise where
        it was found and the version it reported.
    """
    command = list(tool.version_command)
    if not command:
        return None
    found = shutil.which(command[0])
    if found is None:
        return None
    try:
        result = subprocess.run(  # nosec B603 - manifest argv, shell=False
            command,
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ProbedVersion(path=found, version=None)
    if result.returncode != 0:
        return ProbedVersion(path=found, version=None)
    try:
        version = extract_version_from_output(result.stdout + result.stderr, tool.name)
    except ValueError:
        version = None
    return ProbedVersion(path=found, version=version)


def manifest_tool_for(name: str, tools: Sequence[ManifestTool]) -> ManifestTool | None:
    """Find the manifest entry for a name ``install-tools.sh`` uses.

    The script names a tool by its hyphenated name (``osv-scanner``) or by
    its executable (``markdownlint-cli2``, ``lint-imports``).

    Args:
        name: Tool name as the script knows it.
        tools: Manifest entries to search.

    Returns:
        The entry, or None when no entry has that name or executable.
    """
    for tool in tools:
        if name in (tool.name, script_tool_name(tool.name)):
            return tool
    for tool in tools:
        command = tool.version_command
        if command and command[0] == name and command[0] not in WRAPPER_PROBE_NAMES:
            return tool
    return None


def check_installed(
    names: Sequence[str],
    tools: Sequence[ManifestTool],
    *,
    strict: bool,
    manual_step: Callable[[ManifestTool], str],
) -> list[str]:
    """Check each named tool found on ``PATH`` against its refusal rules.

    Args:
        names: Tool names as ``install-tools.sh`` knows them.
        tools: Manifest entries.
        strict: Also refuse a tool whose version cannot be read, which a
            replacement cannot confirm.
        manual_step: Returns the step that installs a tool's pinned
            version by hand.

    Returns:
        One message per refused tool, naming the executable found and the
        pinned manual step.
    """
    problems: list[str] = []
    for name in names:
        tool = manifest_tool_for(name, tools)
        if tool is None:
            continue
        probed = probe_on_path(tool)
        if probed is None:
            continue
        if probed.version is None:
            if not strict:
                continue
            refusal = (
                f"its version could not be read, so lintro cannot confirm it "
                f"is {tool.version}"
            )
        else:
            found = version_refusal(
                probed.version,
                minimum=tool.min_version,
                known_bad=tool.known_bad_versions,
            )
            if found is None:
                continue
            refusal = found
        problems.append(
            f"{name} at {probed.path}: {refusal}. {manual_step(tool)}",
        )
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    """Check installed tools and print each refusal to stderr.

    Args:
        argv: Command-line arguments; defaults to ``sys.argv[1:]``.

    Returns:
        :data:`EXIT_REFUSED` when a tool is refused, 0 otherwise.
    """
    parser = argparse.ArgumentParser(
        prog="python -m lintro.tools.core.installed_version_check",
        description="Refuse an installed tool version lintro check refuses.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Also refuse a tool whose version cannot be read.",
    )
    parser.add_argument("tools", nargs="+", help="Tool names as install-tools.sh")
    args = parser.parse_args(argv)
    registry = ManifestRegistry.load()
    installers: list[ToolInstaller] = []

    def manual_step(tool: ManifestTool) -> str:
        # Detecting the install environment is only worth it for a refusal.
        if not installers:
            installers.append(ToolInstaller(registry, RuntimeContext.detect()))
        return installers[0].manual_pinned_step(tool)

    problems = check_installed(
        args.tools,
        registry.all_tools(include_dev=True),
        strict=args.strict,
        manual_step=manual_step,
    )
    for problem in problems:
        sys.stderr.write(f"{problem}\n")
    return EXIT_REFUSED if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
