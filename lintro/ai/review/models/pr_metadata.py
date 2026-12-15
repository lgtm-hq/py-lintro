"""Pull request metadata for review context."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class PRMetadata:
    """Pull request metadata fetched via the GitHub CLI.

    Attributes:
        title: PR title.
        body: PR description body.
        number: PR number.
        repo: Repository in ``owner/name`` format for PR metadata and gh calls.
        changed_files: Number of changed files reported by GitHub.
        head_repo: Head repository in ``owner/name`` format when it differs from
            ``repo`` (for example fork pull requests).
        head_owner: Login of the head repository owner from GitHub metadata.
        base_repo_known: Whether ``repo`` came from the caller (``--repo`` /
            ``GITHUB_REPOSITORY``) rather than from the head repository
            itself, so comparing the two says something (#3759). False
            unless the parser saw an explicit repository.
    """

    title: str
    body: str
    number: int
    repo: str
    changed_files: int = 0
    head_repo: str | None = None
    head_owner: str = ""
    base_repo_known: bool = False
