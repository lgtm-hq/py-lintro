"""Who may run the Cursor CLI on a ``--pr`` head, and what the run says (#3759).

Round 2 of the security review: the Cursor CLI needs positive evidence that
the head is the base repository's own, its API transport is not gated at all,
and every notice says only what is true of the run (masked or not, reviewed
or filtered). Each test reads a return value, a raised error or notice text.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.ai.config import AIConfig
from lintro.ai.enums import AITransport
from lintro.ai.provider_enum import AIProvider
from lintro.ai.review.agent_config_paths import agent_config_changes
from lintro.ai.review.cli_isolation import (
    CliIsolation,
    PrHeadAssessment,
    PrOrigin,
    assess_pr_head,
    pr_origin,
)
from lintro.ai.review.context.pr_metadata import _parse_pr_view_json
from lintro.ai.review.enums.review_checkout import ReviewCheckout
from lintro.ai.review.enums.review_context_error_code import ReviewContextErrorCode
from lintro.ai.review.exceptions import ReviewContextError
from lintro.ai.review.models.changed_file import ChangedFile
from lintro.ai.review.models.pr_metadata import PRMetadata
from lintro.ai.review.models.review_context import ReviewContext
from lintro.ai.review.pr_head import PrHeadWorktree

_ALL_CHANGES = [
    ChangedFile(path=".cursor/hooks.json", status="added", additions=3, deletions=0),
    ChangedFile(path="pkg/AGENTS.md", status="modified", additions=1, deletions=1),
    ChangedFile(path="CLAUDE.md", status="deleted", additions=0, deletions=2),
    ChangedFile(path="src/app.py", status="modified", additions=1, deletions=1),
]


def make_context(
    tmp_path: Path,
    *,
    head_repo: str | None = "o/r",
    base_repo_known: bool = True,
    masked: bool = True,
    checkout: ReviewCheckout = ReviewCheckout.HEAD,
    reviewed: tuple[str, ...] | None = None,
) -> ReviewContext:
    """Build a ``--pr`` context whose pull request touches agent configuration.

    Args:
        tmp_path: Directory standing in for the head worktree.
        head_repo: The head repository GitHub named, if any.
        base_repo_known: Whether the base came from the caller.
        masked: Whether the head worktree was masked.
        checkout: What the agent's working directory holds.
        reviewed: Paths left after filtering; all of them when ``None``.

    Returns:
        The review context.
    """
    tree = tmp_path / "head"
    tree.mkdir(exist_ok=True)
    kept = [c for c in _ALL_CHANGES if reviewed is None or c.path in reviewed]
    return ReviewContext(
        base_ref="a",
        head_ref="b",
        changed_files=kept,
        unified_diff="",
        pr_metadata=PRMetadata(
            title="t",
            body="",
            number=1,
            repo="o/r",
            head_repo=head_repo,
            base_repo_known=base_repo_known,
        ),
        checkout=checkout,
        repo_root=str(tree),
        head_worktree=PrHeadWorktree(
            path=str(tree),
            repo_root="",
            head_oid="b",
            masked=masked,
            masked_paths=(".cursor/hooks.json", "pkg/AGENTS.md") if masked else (),
        ),
        agent_config_changes=agent_config_changes(_ALL_CHANGES),
    )


def ai(provider: str, transport: str | None = "cli") -> AIConfig:
    """Build an AI config for *provider* on *transport* (``None``: default).

    Args:
        provider: Provider name.
        transport: Transport name, or ``None`` for the provider's default.

    Returns:
        The config.
    """
    return AIConfig(
        enabled=True,
        review=True,
        provider=AIProvider(provider),
        transport=AITransport(transport) if transport else None,
    )


def _assess(
    context: ReviewContext,
    config: AIConfig,
    *,
    allow: bool,
) -> PrHeadAssessment:
    """Assess, failing the test when there is no assessment.

    Args:
        context: The context.
        config: The AI config.
        allow: Whether ``--allow-unisolated-cli`` was passed.

    Returns:
        The assessment.
    """
    found = assess_pr_head(
        context=context,
        ai_config=config,
        allow_unisolated_cli=allow,
    )
    if found is None:
        pytest.fail("a --pr context produced no assessment")
    return found


def _text(assessment: PrHeadAssessment) -> str:
    """Join the notice lines.

    Args:
        assessment: The assessment.

    Returns:
        The notices as one string.
    """
    return " ".join(line for _, line in assessment.notices())


@pytest.mark.parametrize(
    ("head_repo", "base_known", "expected"),
    [
        ("o/r", True, PrOrigin.SAME_REPOSITORY),
        ("O/R", True, PrOrigin.SAME_REPOSITORY),
        ("someone/r", True, PrOrigin.FORK),
        (None, True, PrOrigin.UNKNOWN),
        ("", True, PrOrigin.UNKNOWN),
        ("o", True, PrOrigin.UNKNOWN),
        ("o/", True, PrOrigin.UNKNOWN),
        ("o/r", False, PrOrigin.UNKNOWN),
    ],
)
def test_same_repository_needs_positive_evidence(
    head_repo: str | None,
    base_known: bool,
    expected: PrOrigin,
) -> None:
    """Only a complete head equal to a caller-named base is same-repository."""
    metadata = PRMetadata(
        title="t",
        body="",
        number=1,
        repo="o/r",
        head_repo=head_repo,
        base_repo_known=base_known,
    )

    assert_that(pr_origin(metadata)).is_equal_to(expected)


@pytest.mark.parametrize("head", [None, {}, {"nameWithOwner": ""}, {"name": "r"}])
def test_a_missing_head_repository_parses_as_unknown_origin(head: object) -> None:
    """Null, empty or incomplete ``headRepository`` never reads as same-repo."""
    payload = {
        "title": "t",
        "body": "",
        "number": 1,
        "baseRefOid": "a",
        "headRefOid": "b",
        "changedFiles": 1,
        "headRepository": head,
    }
    metadata, _, _ = _parse_pr_view_json(
        payload=json.dumps(payload),
        repo_override="o/r",
    )

    assert_that(metadata.base_repo_known).is_true()
    assert_that(pr_origin(metadata)).is_equal_to(PrOrigin.UNKNOWN)


@pytest.mark.parametrize(
    ("provider", "transport", "masked", "expected"),
    [
        ("anthropic", "cli", True, CliIsolation.CLI_ENFORCED),
        ("anthropic", "cli", False, CliIsolation.CLI_ENFORCED),
        ("openai", "cli", True, CliIsolation.WORKSPACE_MASKED),
        ("openai", "cli", False, CliIsolation.UNISOLATED),
        ("cursor", "cli", True, CliIsolation.WORKSPACE_MASKED),
        ("cursor", None, True, CliIsolation.WORKSPACE_MASKED),
        ("cursor", "api", True, None),
        ("openai", "api", True, None),
        ("openai", None, True, None),
    ],
)
def test_each_pr_run_reports_its_isolation(
    tmp_path: Path,
    provider: str,
    transport: str | None,
    masked: bool,
    expected: CliIsolation | None,
) -> None:
    """Same-repository PRs; an unset transport is the provider's default."""
    assessment = _assess(
        make_context(tmp_path, masked=masked),
        ai(provider, transport),
        allow=not masked,
    )

    assert_that(assessment.isolation).is_equal_to(expected)
    if expected is None:
        assert_that(_text(assessment)).does_not_contain("Agent CLI isolation")
    else:
        assert_that(_text(assessment)).contains(
            f"Agent CLI isolation: {expected.value}",
        )


@pytest.mark.parametrize("transport", ["cli", None, "api"])
@pytest.mark.parametrize(
    ("head_repo", "base_known", "word"),
    [
        ("someone/r", True, "fork"),
        (None, True, "unknown origin"),
        ("o/r", False, "unknown origin"),
    ],
)
def test_the_cursor_cli_needs_the_flag_off_a_known_same_repository_head(
    tmp_path: Path,
    transport: str | None,
    head_repo: str | None,
    base_known: bool,
    word: str,
) -> None:
    """CLI (explicit or default) is refused; the inference-only API never is."""
    context = make_context(tmp_path, head_repo=head_repo, base_repo_known=base_known)
    if transport == "api":
        assessment = _assess(context, ai("cursor", transport), allow=False)
        assert_that(assessment.isolation).is_none()
        assert_that(_text(assessment)).does_not_contain("Cursor CLI")
        return
    with pytest.raises(ReviewContextError) as caught:
        _assess(context, ai("cursor", transport), allow=False)

    assert_that(caught.value.code).is_equal_to(
        ReviewContextErrorCode.PR_HEAD_UNISOLATED,
    )
    assert_that(str(caught.value)).contains("--allow-unisolated-cli", word)


@pytest.mark.parametrize("transport", ["cli", None, "api"])
def test_a_same_repository_head_runs_cursor_without_the_flag(
    tmp_path: Path,
    transport: str | None,
) -> None:
    """The ordinary case needs no opt-in and claims no opt-in."""
    assessment = _assess(make_context(tmp_path), ai("cursor", transport), allow=False)

    assert_that(assessment.cursor_opt_in).is_false()
    assert_that(_text(assessment)).does_not_contain("allowed by")


def test_an_opted_in_cursor_run_says_what_protects_it(tmp_path: Path) -> None:
    """Masked fork: only the mask. Unknown origin on a full head: nothing."""
    fork = _assess(
        make_context(tmp_path, head_repo="someone/r"),
        ai("cursor"),
        allow=True,
    )
    unknown_full = _assess(
        make_context(tmp_path, head_repo=None, masked=False),
        ai("cursor"),
        allow=True,
    )

    assert_that(_text(fork)).contains(
        "Fork pull request on the Cursor CLI",
        "only the masked paths protect this run",
    )
    assert_that(_text(unknown_full)).contains(
        "Unknown-origin pull request on the Cursor CLI",
        "nothing keeps its hooks or rules from Cursor",
        "Agent CLI isolation: unisolated",
    )
    assert_that(_text(unknown_full)).does_not_contain("masked paths protect")


def test_config_change_notices_match_the_tree_and_the_review(tmp_path: Path) -> None:
    """Masked or not, reviewed or filtered: each sentence is true of the run."""
    masked = _assess(make_context(tmp_path), ai("openai"), allow=False)
    full = _assess(make_context(tmp_path, masked=False), ai("openai"), allow=True)
    filtered = _assess(
        make_context(tmp_path, reviewed=(".cursor/hooks.json", "src/app.py")),
        ai("openai"),
        allow=False,
    )
    no_tree = _assess(
        make_context(tmp_path, checkout=ReviewCheckout.NONE),
        ai("openai"),
        allow=False,
    )

    assert_that(masked.config_changes).is_equal_to(
        (".cursor/hooks.json", "pkg/AGENTS.md"),
    )
    assert_that(_text(masked)).contains("does not contain it", "reviewed as diff text")
    (
        assert_that(_text(masked))
        .does_not_contain("CLAUDE.md")
        .does_not_contain("src/app.py")
        .does_not_contain("Not reviewed")
    )
    assert_that(_text(full)).contains("IS in the agent's workspace")
    (
        assert_that(_text(full))
        .does_not_contain("does not contain it")
        .does_not_contain("path(s) masked")
    )
    assert_that(filtered.unreviewed_changes).is_equal_to(("pkg/AGENTS.md",))
    assert_that(_text(filtered)).contains("Not reviewed", "pkg/AGENTS.md")
    assert_that(no_tree.isolation).is_none()
    (
        assert_that(_text(no_tree))
        .does_not_contain("does not contain it")
        .does_not_contain("IS in the")
    )


def test_an_unmasked_claude_run_is_cli_enforced_but_warns(tmp_path: Path) -> None:
    """Claude's flags still hold; the full head on disk is still a warning."""
    assessment = _assess(
        make_context(tmp_path, masked=False),
        ai("anthropic"),
        allow=True,
    )
    is_warning, status = assessment.notices()[0]

    assert_that(is_warning).is_true()
    assert_that(status).contains("cli-enforced", "could not be masked")
    assert_that(status).does_not_contain("path(s) masked")
