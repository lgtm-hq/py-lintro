"""Which pull-request paths an agent CLI would load as its own configuration (#3759).

A ``lintro review --pr`` run gives the agent CLI a worktree of the PR head as
its working directory. Claude, Codex and Cursor each read project
configuration from that directory: memory and instruction files, settings
with hooks, MCP server lists, rules and skills. Claude can be told to ignore
all of it (#2925); Codex and Cursor cannot. So the head is checked out with
every path below left off disk, and the same matcher flags a pull request that
adds or changes one of them before any model runs.

The match is deliberately broad. A path is untrusted when **any** component,
folded the way a case-insensitive or normalising filesystem would fold it,
names one of :data:`UNTRUSTED_AGENT_CONFIG_NAMES`. Folding covers Unicode
case and compatibility forms, the code points HFS+ ignores, Windows' trailing
dots and spaces, and an NTFS alternate-data-stream suffix: each is a spelling
under which the CLI's own lookup of, say, ``.cursor/hooks.json`` could still
find the file on some host. Over-matching costs the agent one unreadable
file, never review coverage: the diff still carries the change.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable

from lintro.ai.review.enums.changed_file_status import ChangedFileStatus
from lintro.ai.review.models.changed_file import ChangedFile
from lintro.ai.review.models.skipped_file import SkippedFile

__all__ = [
    "UNTRUSTED_AGENT_CONFIG_NAMES",
    "agent_config_changes",
    "fold_path_component",
    "is_untrusted_agent_config_path",
]

#: Path components (folded) whose presence anywhere in a path makes it agent
#: configuration. Directories: ``.cursor`` (rules, ``hooks.json``,
#: ``mcp.json``), ``.agents`` (Codex repository skills), ``.codex`` (project
#: ``config.toml``, hooks, rules), ``.claude`` (settings and hooks, rules,
#: skills). Files: the instruction files each CLI reads (``AGENTS.md``,
#: ``AGENTS.override.md``, ``CLAUDE.md``, ``CLAUDE.local.md``,
#: ``.cursorrules``), the project MCP list (``.mcp.json``), and Cursor's
#: ignore files, which a pull request could use to hide files from the
#: reviewer.
UNTRUSTED_AGENT_CONFIG_NAMES: frozenset[str] = frozenset(
    {
        ".cursor",
        ".agents",
        ".codex",
        ".claude",
        ".cursorrules",
        ".cursorignore",
        ".cursorindexingignore",
        ".mcp.json",
        "agents.md",
        "agents.override.md",
        "claude.md",
        "claude.local.md",
    },
)

#: Code points HFS+ drops when it compares names (git's ``is_hfs_dotgit``
#: list): a name carrying them opens as the name without them.
_HFS_IGNORABLE = frozenset(
    chr(code)
    for code in (
        *range(0x200C, 0x2010),
        *range(0x202A, 0x202F),
        *range(0x206A, 0x2070),
        0xFEFF,
    )
)

#: Statuses whose head side carries new content at the path.
_CONTENT_STATUSES = frozenset(
    {
        ChangedFileStatus.ADDED,
        ChangedFileStatus.MODIFIED,
        ChangedFileStatus.RENAMED,
        ChangedFileStatus.COPIED,
        ChangedFileStatus.TYPE_CHANGED,
    },
)


def fold_path_component(name: str) -> str:
    """Fold one path component the way the most permissive filesystem would.

    Args:
        name: A single path component, as git stores it.

    Returns:
        The component with HFS+-ignorable code points removed, an NTFS
        alternate-data-stream suffix dropped, NFKC-normalised and
        case-folded, and trailing dots and spaces stripped.
    """
    kept = "".join(char for char in name if char not in _HFS_IGNORABLE)
    kept = kept.split(":", 1)[0]
    folded = unicodedata.normalize("NFKC", kept).casefold()
    return unicodedata.normalize("NFKC", folded).rstrip(". ")


def is_untrusted_agent_config_path(path: str) -> bool:
    r"""Tell whether a repository path is, or lies under, agent configuration.

    Args:
        path: A repository-relative path with ``/`` (or ``\\``) separators.

    Returns:
        True when any component folds to a name in
        :data:`UNTRUSTED_AGENT_CONFIG_NAMES`.
    """
    components = path.replace("\\", "/").split("/")
    return any(
        fold_path_component(part) in UNTRUSTED_AGENT_CONFIG_NAMES
        for part in components
        if part
    )


def agent_config_changes(
    *,
    changed_files: Iterable[ChangedFile],
    skipped_files: Iterable[SkippedFile] = (),
) -> tuple[str, ...]:
    """List the agent configuration files a pull request adds or changes.

    Deterministic and provider-free: it reads the diff metadata collected
    before the run, so the result is known before any model or CLI starts.
    Files a path filter or ``ai.exclude_paths`` dropped from the review are
    checked too, since they are still part of the pull request.

    Args:
        changed_files: The files the review covers.
        skipped_files: Changed files the review dropped.

    Returns:
        The matching head-side paths, sorted and without duplicates.
        Deletions are not listed: they put nothing on disk.
    """
    found = {
        changed.path
        for changed in changed_files
        if changed.status in _CONTENT_STATUSES
        and is_untrusted_agent_config_path(changed.path)
    }
    found.update(
        skipped.path
        for skipped in skipped_files
        if is_untrusted_agent_config_path(skipped.path)
    )
    return tuple(sorted(found))
