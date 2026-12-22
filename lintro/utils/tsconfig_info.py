"""TsconfigInfo dataclass for TypeScript project metadata."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class TsconfigInfo:
    """Parsed tsconfig metadata for a single TypeScript project."""

    path: Path
    """Absolute path to the tsconfig.json file, with symlinks resolved."""

    project_dir: Path
    """Parent directory of the tsconfig (the project root)."""

    include_patterns: list[str] | None = None
    """Resolved ``include`` glob patterns from the extends chain.

    ``None`` means the field is absent from the config; ``[]`` means it was
    explicitly set to an empty list (which clears any parent-inherited value).
    """

    exclude_patterns: list[str] | None = None
    """Resolved ``exclude`` patterns from the extends chain.

    ``None`` means absent; ``[]`` means explicitly empty.
    """

    files_list: list[str] | None = None
    """Explicit ``files`` entries from the extends chain.

    ``None`` means absent; ``[]`` means explicitly empty.
    """

    references: list[Path] = field(default_factory=list)
    """Resolved ``references`` paths (to other tsconfig files)."""

    is_composite: bool = False
    """Whether ``compilerOptions.composite`` is ``true``."""

    compiler_options: dict[str, Any] = field(default_factory=dict)
    """Effective ``compilerOptions`` after the ``extends`` chain is merged.

    Per-key child values override parents (TypeScript semantics). Later
    entries in a TS 5.0+ array ``extends`` list override earlier ones.
    ``parse_tsconfig`` stores the local file's options only; use
    :func:`~lintro.utils.tsconfig.resolve_extends_chain` for the effective set.
    """

    unresolved_extends: bool = False
    """Whether any ``extends`` target in the chain could not be resolved.

    Callers that skip work based on inherited compiler options must fail
    closed when this is ``True`` (the missing parent may live in an
    as-yet-uninstalled package).
    """

    settled_options: frozenset[str] = frozenset()
    """``compilerOptions`` keys no unresolved ``extends`` target can change.

    Only meaningful when :attr:`unresolved_extends` is ``True``: these keys
    are set by a config that tsc applies after every unresolved target, such
    as the child itself, so their values in :attr:`compiler_options` are
    final even though the chain is incomplete.
    """

    package_extends: bool = False
    """Whether any ``extends`` target in the chain is an npm package specifier.

    lintro's resolver may pick a different file than tsc's node resolution
    for one, so options it reads through a package are not authoritative.
    """

    unreadable: bool = False
    """Whether lintro could not read a tsconfig in the chain.

    The options of an unreadable file are unknown, so callers that skip
    work based on compiler options must fail closed when this is ``True``.
    """

    source_path: Path | None = None
    """Absolute path of the tsconfig as found, before symlinks are resolved.

    tsc resolves the config's relative paths from the directory of the path
    it is given, so a symlinked tsconfig must run as this path, not as
    :attr:`path`. ``None`` when unknown; callers then use :attr:`path`.
    """

    raw_config: dict[str, Any] = field(default_factory=dict)
    """The parsed JSONC content of the tsconfig file itself."""
