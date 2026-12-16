"""How a ``--pr`` run keeps the agent CLI from the PR head's config (#3759).

Decided before any provider is built or called, from facts collection already
has: the provider, the effective transport, whether the head worktree was
masked, where the pull request comes from, and which agent configuration
files it adds or changes. The result is printed before the review and stamped
on its metadata:

* ``cli-enforced`` -- the CLI itself was told to ignore project
  configuration (Claude's ``--setting-sources user --strict-mcp-config``,
  #2925); the masked worktree is a second layer.
* ``workspace-masked`` -- the CLI has no complete switch of its own (Codex,
  Cursor), and the head was checked out with its agent configuration left
  off disk (:mod:`lintro.ai.review.pr_head_mask`).
* ``unisolated`` -- neither: masking failed and the user passed
  ``--allow-unisolated-cli``.

Cursor offers no way to switch project hooks off, so for the Cursor CLI the
mask is the only layer, and it is a list of known paths. That is enough only
for a head positively known to come from the base repository itself: a fork,
or a head whose repository GitHub did not name, is refused before any of its
files are written unless ``--allow-unisolated-cli`` was given. The flag
exists only on the command line, never in configuration a pull request could
change. Cursor's API transport runs inference only, in an empty directory,
and is not gated.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from lintro.ai.enums import AITransport
from lintro.ai.provider_enum import AIProvider
from lintro.ai.registry import metadata_for
from lintro.ai.review.enums.review_checkout import ReviewCheckout
from lintro.ai.review.enums.review_context_error_code import ReviewContextErrorCode
from lintro.ai.review.exceptions import ReviewContextError

if TYPE_CHECKING:
    from lintro.ai.config import AIConfig
    from lintro.ai.review.models.pr_metadata import PRMetadata
    from lintro.ai.review.models.review_context import ReviewContext

__all__ = [
    "ALLOW_UNISOLATED_FLAG",
    "CliIsolation",
    "PrHeadAssessment",
    "PrOrigin",
    "assess_pr_head",
    "effective_transport",
    "pr_origin",
    "require_isolable_origin",
]

#: The command-line flag that accepts a run without full isolation.
ALLOW_UNISOLATED_FLAG = "--allow-unisolated-cli"

_SHOWN_PATHS = 5


class CliIsolation(StrEnum):
    """Which layer kept the agent CLI from the PR head's configuration.

    Attributes:
        CLI_ENFORCED: The CLI ran with its own project-config switches off.
        WORKSPACE_MASKED: The head's agent configuration was not on disk.
        UNISOLATED: Neither; accepted with ``--allow-unisolated-cli``.
    """

    CLI_ENFORCED = "cli-enforced"
    WORKSPACE_MASKED = "workspace-masked"
    UNISOLATED = "unisolated"


class PrOrigin(StrEnum):
    """Where the pull request's head comes from.

    Attributes:
        SAME_REPOSITORY: GitHub named the head repository and it is the base
            repository the caller named.
        FORK: GitHub named a different head repository.
        UNKNOWN: The head repository was missing, malformed, or there was no
            independently known base to compare it with.
    """

    SAME_REPOSITORY = "same-repository"
    FORK = "fork"
    UNKNOWN = "unknown"


def _well_formed(name: str | None) -> bool:
    """Tell whether *name* is a complete ``owner/name`` repository.

    Args:
        name: The repository name, or ``None``.

    Returns:
        True for exactly two non-empty, slash-separated parts.
    """
    if not name:
        return False
    parts = name.strip().split("/")
    return len(parts) == 2 and all(part.strip() for part in parts)


def pr_origin(metadata: PRMetadata | None) -> PrOrigin:
    """Classify the pull request's head by positive evidence only.

    Args:
        metadata: The pull request's metadata.

    Returns:
        ``SAME_REPOSITORY`` only for a well-formed head repository equal
        (case-insensitively) to an independently known, well-formed base.
    """
    if (
        metadata is None
        or not metadata.base_repo_known
        or not _well_formed(metadata.repo)
        or not _well_formed(metadata.head_repo)
    ):
        return PrOrigin.UNKNOWN
    same = (
        metadata.head_repo or ""
    ).strip().casefold() == metadata.repo.strip().casefold()
    return PrOrigin.SAME_REPOSITORY if same else PrOrigin.FORK


def effective_transport(ai_config: AIConfig) -> AITransport | None:
    """Return the transport the run's provider will use.

    Args:
        ai_config: The effective AI configuration.

    Returns:
        The configured transport, else the provider's documented default;
        ``None`` without a provider.
    """
    if ai_config.transport is not None:
        return ai_config.transport
    if ai_config.provider is None:
        return None
    return metadata_for(ai_config.provider).default_transport


def _cursor_cli(ai_config: AIConfig) -> bool:
    """Tell whether the run starts the Cursor ``agent`` CLI.

    Args:
        ai_config: The effective AI configuration.

    Returns:
        True for the Cursor provider on the CLI transport.
    """
    return (
        ai_config.provider is AIProvider.CURSOR
        and effective_transport(ai_config) is AITransport.CLI
    )


def require_isolable_origin(
    *,
    context: ReviewContext,
    ai_config: AIConfig,
    allow_unisolated_cli: bool,
) -> None:
    """Refuse a Cursor CLI run on a head not known to be the base repository's.

    Args:
        context: The collected ``--pr`` context.
        ai_config: The effective AI configuration.
        allow_unisolated_cli: Whether ``--allow-unisolated-cli`` was passed.

    Raises:
        ReviewContextError: For the Cursor CLI on a fork or unknown-origin
            head without the flag.
    """
    if allow_unisolated_cli or not _cursor_cli(ai_config):
        return
    origin = pr_origin(context.pr_metadata)
    if origin is PrOrigin.SAME_REPOSITORY:
        return
    what = (
        "a fork pull request"
        if origin is PrOrigin.FORK
        else (
            "a pull request of unknown origin (GitHub did not name its head "
            "repository as the base repository)"
        )
    )
    raise ReviewContextError(
        f"Refusing to review {what} with the Cursor CLI: Cursor cannot switch "
        "the workspace's project hooks off, so the masked PR head is the only "
        "protection, and it is a list of known paths. Use the Claude or Codex "
        f"CLI, or re-run with {ALLOW_UNISOLATED_FLAG} to accept that risk.",
        code=ReviewContextErrorCode.PR_HEAD_UNISOLATED,
    )


@dataclass(frozen=True, slots=True)
class PrHeadAssessment:
    """What a ``--pr`` run knows about the head before any model runs.

    Attributes:
        isolation: The run's isolation, or ``None`` when no agent CLI reads a
            head tree (API transport, or no tree was checked out).
        masked: Whether the head tree the agent reads was masked; ``None``
            when there is no head tree.
        config_changes: Agent configuration files the pull request adds or
            changes, from its full file list.
        unreviewed_changes: Those of them a path filter or
            ``ai.exclude_paths`` kept out of this review.
        masked_count: How many index paths the mask kept off disk.
        origin: Where the head comes from.
        cursor_opt_in: The Cursor CLI on a fork or unknown-origin head, let
            through by ``--allow-unisolated-cli``.
    """

    isolation: CliIsolation | None
    masked: bool | None = None
    config_changes: tuple[str, ...] = ()
    unreviewed_changes: tuple[str, ...] = ()
    masked_count: int = 0
    origin: PrOrigin = PrOrigin.UNKNOWN
    cursor_opt_in: bool = False

    def _status_line(self) -> tuple[bool, str] | None:
        """Return the isolation status line.

        Returns:
            ``(is_warning, text)``, or ``None`` without an isolation.
        """
        if self.isolation is None:
            return None
        if self.isolation is CliIsolation.UNISOLATED or not self.masked:
            detail = (
                "the head could not be masked: its agent configuration is on "
                f"disk ({ALLOW_UNISOLATED_FLAG})"
            )
            if self.isolation is CliIsolation.CLI_ENFORCED:
                detail = "the CLI ignores the head's project configuration; " + detail
            return True, f"Agent CLI isolation: {self.isolation.value} ({detail})"
        detail = (
            "the CLI ignores the head's project configuration"
            if self.isolation is CliIsolation.CLI_ENFORCED
            else "the head's agent configuration is not on disk"
        )
        detail += f"; {self.masked_count} agent-config path(s) masked"
        return False, f"Agent CLI isolation: {self.isolation.value} ({detail})"

    def notices(self) -> tuple[tuple[bool, str], ...]:
        """Return the pre-review notice lines.

        Returns:
            ``(is_warning, text)`` pairs, in display order.
        """
        lines: list[tuple[bool, str]] = []
        status = self._status_line()
        if status is not None:
            lines.append(status)
        if self.cursor_opt_in:
            where = "Fork" if self.origin is PrOrigin.FORK else "Unknown-origin"
            risk = (
                "only the masked paths protect this run"
                if self.masked
                else "and the head is not masked: nothing keeps its hooks or "
                "rules from Cursor"
            )
            lines.append(
                (
                    True,
                    f"{where} pull request on the Cursor CLI, allowed by "
                    f"{ALLOW_UNISOLATED_FLAG}: Cursor cannot switch project "
                    f"hooks off, so {risk}.",
                ),
            )
        if self.config_changes:
            lines.append((True, self._changes_line()))
        return tuple(lines)

    def _changes_line(self) -> str:
        """Describe the agent-config changes without promising too much.

        Returns:
            The warning text.
        """
        shown = ", ".join(self.config_changes[:_SHOWN_PATHS])
        more = len(self.config_changes) - _SHOWN_PATHS
        if more > 0:
            shown += f" and {more} more"
        text = f"This pull request adds or changes agent configuration ({shown})."
        if self.masked is True:
            text += " The agent's workspace does not contain it."
        elif self.masked is False:
            text += " The head is unmasked: it IS in the agent's workspace."
        reviewed = len(self.config_changes) - len(self.unreviewed_changes)
        if reviewed:
            text += " The reviewed ones are reviewed as diff text."
        if self.unreviewed_changes:
            text += (
                " Not reviewed (excluded by path filters or ai.exclude_paths): "
                + ", ".join(self.unreviewed_changes[:_SHOWN_PATHS])
                + "."
            )
        return text


def assess_pr_head(
    *,
    context: ReviewContext,
    ai_config: AIConfig,
    allow_unisolated_cli: bool,
) -> PrHeadAssessment | None:
    """Decide a ``--pr`` run's isolation and refuse a run it cannot isolate.

    Args:
        context: The collected review context.
        ai_config: The effective AI configuration.
        allow_unisolated_cli: Whether ``--allow-unisolated-cli`` was passed.

    Returns:
        The assessment, or ``None`` off ``--pr``.
    """
    if context.pr_metadata is None:
        return None
    worktree = context.head_worktree
    tree = worktree if context.checkout is ReviewCheckout.HEAD else None
    reviewed = {changed.path for changed in context.changed_files}
    changes = context.agent_config_changes
    unreviewed = tuple(path for path in changes if path not in reviewed)
    origin = pr_origin(context.pr_metadata)
    if tree is None or effective_transport(ai_config) is not AITransport.CLI:
        return PrHeadAssessment(
            isolation=None,
            masked=None if tree is None else tree.masked,
            config_changes=changes,
            unreviewed_changes=unreviewed,
            origin=origin,
        )
    require_isolable_origin(
        context=context,
        ai_config=ai_config,
        allow_unisolated_cli=allow_unisolated_cli,
    )
    if ai_config.provider is AIProvider.ANTHROPIC:
        isolation = CliIsolation.CLI_ENFORCED
    elif tree.masked:
        isolation = CliIsolation.WORKSPACE_MASKED
    else:
        isolation = CliIsolation.UNISOLATED
    return PrHeadAssessment(
        isolation=isolation,
        masked=tree.masked,
        config_changes=changes,
        unreviewed_changes=unreviewed,
        masked_count=len(tree.masked_paths),
        origin=origin,
        cursor_opt_in=_cursor_cli(ai_config) and origin is not PrOrigin.SAME_REPOSITORY,
    )
