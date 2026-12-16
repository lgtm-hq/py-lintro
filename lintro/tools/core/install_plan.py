"""Data classes for tool installation planning and results."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from lintro.enums.install_outcome import InstallOutcome
from lintro.tools.core.manifest_models import ManifestTool


@dataclass
class InstallResult:
    """Result of installing a single tool.

    Attributes:
        tool: The manifest tool entry.
        outcome: Classified end state of the action.
        message: Human-readable result message.
        duration_seconds: How long the install took.
        command: The command that was attempted, for actionable reporting.
        step: 1-based position of this action within the executed batch.
        total_steps: Total number of actions in the executed batch.
    """

    tool: ManifestTool
    outcome: InstallOutcome
    message: str
    duration_seconds: float = 0.0
    command: str = ""
    step: int = 0
    total_steps: int = 0

    @property
    def success(self) -> bool:
        """Whether the tool ended up installed and discoverable.

        Returns:
            True only when the outcome is :attr:`InstallOutcome.SUCCESS`.
        """
        return self.outcome.is_success


@dataclass
class InstallPlan:
    """Planned installation actions.

    Attributes:
        to_install: Tools to install with their install command.
        to_upgrade: Tools to upgrade (tool, current version, upgrade command).
        already_ok: Tools already installed at correct version.
        outdated: Tools with outdated versions (not upgrading).
        skipped: Tools skipped (e.g., Rust tools when cargo unavailable).
        manual: Tools that require manual installation, with install hints.
        project_installs: Tool name to project root, for planned commands
            that install the whole project's dependencies (``npm install``)
            rather than the tool alone. The plan display announces these
            (#2045).
        package_json_additions: Tool name to the project root and the
            companion specs its planned command adds to that project's
            ``package.json`` as dev dependencies, so the plan can say the
            file changes (#3621).
        companion_notes: Tool name to why its companion command runs when
            that is not plain from the command: the package manager did not
            report its global directory, or a declared companion is
            installed at a version its declaration does not allow (#3644).
        project_pin_notes: Tool name to a note that the project pins the
            tool at another version than lintro's, which lintro keeps
            (#3644). The tool may be planned or already installed.
        replacement_notes: Tool name to why its planned command replaces an
            installed release: the release is on the tool's known-bad list
            (#3567). Execution passes ``--replace`` to ``install-tools.sh``
            for these tools and refuses to call them installed until the
            refused release is gone.
    """

    to_install: list[tuple[ManifestTool, str]] = field(default_factory=list)
    to_upgrade: list[tuple[ManifestTool, str, str]] = field(default_factory=list)
    already_ok: list[ManifestTool] = field(default_factory=list)
    outdated: list[tuple[ManifestTool, str]] = field(default_factory=list)
    skipped: list[tuple[ManifestTool, str]] = field(default_factory=list)
    manual: list[tuple[ManifestTool, str]] = field(default_factory=list)
    project_installs: dict[str, Path] = field(default_factory=dict)
    package_json_additions: dict[str, tuple[Path, tuple[str, ...]]] = field(
        default_factory=dict,
    )
    companion_notes: dict[str, str] = field(default_factory=dict)
    project_pin_notes: dict[str, str] = field(default_factory=dict)
    replacement_notes: dict[str, str] = field(default_factory=dict)

    @property
    def has_work(self) -> bool:
        """Whether there are tools to install or upgrade."""
        return bool(self.to_install or self.to_upgrade)

    @property
    def total_actions(self) -> int:
        """Total number of install/upgrade actions."""
        return len(self.to_install) + len(self.to_upgrade)
