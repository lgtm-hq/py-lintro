"""How a ``--pr`` run keeps the agent CLI from the PR head's config (#3759).

Decided once, before any provider is built or called, from facts collection
already has: the provider, the transport, whether the head worktree was
masked, whether the pull request comes from a fork, and which agent
configuration files the pull request adds or changes. The result is printed
before the review and stamped on its metadata, so a reader can tell which
isolation the run had:

* ``cli-enforced`` -- the CLI itself was told to ignore project
  configuration (Claude's ``--setting-sources user --strict-mcp-config``,
  #2925); the masked worktree is a second layer.
* ``workspace-masked`` -- the CLI has no complete switch of its own (Codex,
  Cursor), and the head was checked out with its agent configuration left
  off disk (:mod:`lintro.ai.review.pr_head_mask`).
* ``unisolated`` -- neither: masking failed and the user passed
  ``--allow-unisolated-cli``.

Cursor offers no way to switch project hooks off, so for Cursor the mask is
the only layer, and it is a denylist of the paths Cursor is known to read.
On a fork pull request, whose author need not have write access, that is not
enough by default: the run is refused unless ``--allow-unisolated-cli`` was
given. The flag exists only on the command line, never in configuration a
pull request could change.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from lintro.ai.enums import AITransport
from lintro.ai.provider_enum import AIProvider
from lintro.ai.review.agent_config_paths import agent_config_changes
from lintro.ai.review.enums.review_checkout import ReviewCheckout
from lintro.ai.review.enums.review_context_error_code import ReviewContextErrorCode
from lintro.ai.review.exceptions import ReviewContextError

if TYPE_CHECKING:
    from lintro.ai.config import AIConfig
    from lintro.ai.review.models.review_context import ReviewContext

__all__ = [
    "ALLOW_UNISOLATED_FLAG",
    "CliIsolation",
    "PrHeadAssessment",
    "assess_pr_head",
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


@dataclass(frozen=True, slots=True)
class PrHeadAssessment:
    """What a ``--pr`` run knows about the head before any model runs.

    Attributes:
        isolation: The run's isolation, or ``None`` when no agent CLI reads a
            head tree (API transport, or no tree was checked out).
        config_changes: Agent configuration files the pull request adds or
            changes; masked from the workspace, reviewed as diff text.
        masked_count: How many index paths the mask kept off disk.
        fork: Whether the head lives in another repository.
        cursor_fork: A fork pull request reviewed with the Cursor CLI, which
            only ``--allow-unisolated-cli`` lets through.
        allowed_by_flag: Whether ``--allow-unisolated-cli`` was what let the
            run proceed (an unmasked head, or Cursor on a fork).
    """

    isolation: CliIsolation | None
    config_changes: tuple[str, ...] = ()
    masked_count: int = 0
    fork: bool = False
    cursor_fork: bool = False
    allowed_by_flag: bool = False

    def notices(self) -> tuple[tuple[bool, str], ...]:
        """Return the pre-review notice lines.

        Returns:
            ``(is_warning, text)`` pairs, in display order.
        """
        lines: list[tuple[bool, str]] = []
        if self.isolation is not None:
            detail = {
                CliIsolation.CLI_ENFORCED: "the CLI ignores the head's project "
                "configuration",
                CliIsolation.WORKSPACE_MASKED: "the head's agent configuration "
                "is not on disk",
                CliIsolation.UNISOLATED: "the head could not be masked; its "
                f"agent configuration is on disk ({ALLOW_UNISOLATED_FLAG})",
            }[self.isolation]
            if self.isolation is not CliIsolation.UNISOLATED and self.masked_count:
                detail += f"; {self.masked_count} agent-config path(s) masked"
            lines.append(
                (
                    self.isolation is CliIsolation.UNISOLATED,
                    f"Agent CLI isolation: {self.isolation.value} ({detail})",
                ),
            )
        if self.cursor_fork:
            lines.append(
                (
                    True,
                    "Fork pull request on the Cursor CLI, allowed by "
                    f"{ALLOW_UNISOLATED_FLAG}: Cursor cannot switch project "
                    "hooks off, so only the masked paths protect this run.",
                ),
            )
        if self.config_changes:
            shown = ", ".join(self.config_changes[:_SHOWN_PATHS])
            more = len(self.config_changes) - _SHOWN_PATHS
            if more > 0:
                shown += f" and {more} more"
            lines.append(
                (
                    True,
                    "This pull request adds or changes agent configuration "
                    f"({shown}). It is reviewed as diff text only and is never "
                    "loaded by the reviewing agent.",
                ),
            )
        return tuple(lines)


def _is_fork(context: ReviewContext) -> bool:
    """Tell whether the pull request's head lives in another repository.

    Args:
        context: The collected review context.

    Returns:
        True when the metadata names a head repository other than the base.
    """
    metadata = context.pr_metadata
    if metadata is None or not metadata.head_repo:
        return False
    return metadata.head_repo.casefold() != metadata.repo.casefold()


def _uses_agent_cli(ai_config: AIConfig) -> bool:
    """Tell whether the run's provider calls start an agent CLI.

    Args:
        ai_config: The effective AI configuration.

    Returns:
        True on the CLI transport, and always for Cursor, which has no other.
    """
    return (
        ai_config.transport is AITransport.CLI
        or ai_config.provider is AIProvider.CURSOR
    )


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

    Raises:
        ReviewContextError: For a fork pull request on the Cursor CLI without
            ``--allow-unisolated-cli``.
    """
    if context.pr_metadata is None:
        return None
    changes = agent_config_changes(
        changed_files=context.changed_files,
        skipped_files=context.skipped_files,
    )
    worktree = context.head_worktree
    fork = _is_fork(context)
    if (
        not _uses_agent_cli(ai_config)
        or context.checkout is not ReviewCheckout.HEAD
        or worktree is None
    ):
        return PrHeadAssessment(isolation=None, config_changes=changes, fork=fork)
    cursor_fork = ai_config.provider is AIProvider.CURSOR and fork
    if cursor_fork and not allow_unisolated_cli:
        raise ReviewContextError(
            "Refusing to review a fork pull request with the Cursor CLI: "
            "Cursor cannot switch the workspace's project hooks off, so the "
            "masked PR head is the only protection, and it is a list of known "
            "paths. Use the Claude or Codex CLI, or re-run with "
            f"{ALLOW_UNISOLATED_FLAG} to accept that risk.",
            code=ReviewContextErrorCode.PR_HEAD_UNISOLATED,
        )
    if ai_config.provider is AIProvider.ANTHROPIC:
        isolation = CliIsolation.CLI_ENFORCED
    elif worktree.masked:
        isolation = CliIsolation.WORKSPACE_MASKED
    else:
        isolation = CliIsolation.UNISOLATED
    return PrHeadAssessment(
        isolation=isolation,
        config_changes=changes,
        masked_count=len(worktree.masked_paths),
        fork=fork,
        cursor_fork=cursor_fork,
        allowed_by_flag=cursor_fork or not worktree.masked,
    )
