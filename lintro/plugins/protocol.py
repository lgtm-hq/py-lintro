"""Plugin protocol defining the contract for all Lintro tools.

This module defines the core abstractions for Lintro's plugin system:
- ToolDefinition: Metadata describing what a tool IS
- LintroPlugin: Protocol contract that all tools must satisfy
- LINTRO_PLUGIN_API_VERSION: Public API version for third-party plugins

Public plugin contract (stable surface for third-party plugins):
    Third-party tool plugins are ordinary Python classes shipped in a separate
    distribution and advertised through the ``lintro.tools`` entry-point group.
    To be discovered and registered, a plugin class must:

    1. Subclass :class:`lintro.plugins.base.BaseToolPlugin` (recommended) or
       otherwise satisfy the :class:`LintroPlugin` protocol below — i.e. expose
       a ``definition`` property plus ``check``, ``fix`` and ``set_options``
       methods.
    2. Declare ``LINTRO_PLUGIN_API_VERSION`` as the integer major version the
       plugin was built against (currently ``2``) so
       the loader can reject plugins built against an incompatible core.

    Subclassing ``BaseToolPlugin`` is strongly preferred: it provides the same
    lifecycle builtin tools use (config injection, file discovery, subprocess
    execution, output normalization) and — critically — the per-invocation
    isolation contract (:meth:`~lintro.plugins.base.BaseToolPlugin.copy_for_execution`)
    that the parallel executor relies on.

Example:
    >>> from lintro.plugins.protocol import ToolDefinition, LintroPlugin
    >>> from lintro.plugins.base import BaseToolPlugin
    >>>
    >>> class MyPlugin(BaseToolPlugin):
    ...     @property
    ...     def definition(self) -> ToolDefinition:
    ...         return ToolDefinition(name="my-tool", description="My custom tool")
"""

from __future__ import annotations

import weakref
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from lintro.enums.execution_class import ExecutionClass
from lintro.enums.option_kind import OptionKind
from lintro.enums.tool_type import ToolType
from lintro.models.core.claim import Claim

if TYPE_CHECKING:
    from lintro.models.core.tool_result import ToolResult

#: Current major version of the public Lintro plugin API.
#:
#: This is the stability contract for third-party tool plugins discovered via
#: the ``lintro.tools`` entry-point group. External plugins must declare the API
#: version they were written against with a class-level
#: ``LINTRO_PLUGIN_API_VERSION`` attribute; at load time the registry compares
#: it against this constant and skips (with a warning) any plugin built for an
#: incompatible major version, so core refactors never silently break — or
#: crash — installed plugins.
#:
#: Bump this only on a breaking change to the plugin-facing contract
#: (``BaseToolPlugin`` / ``LintroPlugin`` / ``ToolDefinition`` / ``ToolResult`` /
#: ``BaseIssue``). API v2 requires non-optional result collections and a writable
#: ``BaseIssue.fixable`` field; undeclared plugins are no longer accepted.
LINTRO_PLUGIN_API_VERSION: int = 2


def is_compatible_api_version(declared: object) -> bool:
    """Report whether a plugin's declared API version is compatible with core.

    A plugin must declare the plugin-API major version it targets via a
    class-level ``LINTRO_PLUGIN_API_VERSION`` attribute. Compatibility rules:

    - An integer equal to :data:`LINTRO_PLUGIN_API_VERSION` is compatible.
    - Anything else (including ``None`` for an undeclared version, a different
      major version, or a non-integer value) is incompatible.
    - Plugins must pin the version they implement, rather than importing the
      running core's version, which would bypass negotiation on upgrade.

    Args:
        declared: The value of the plugin's ``LINTRO_PLUGIN_API_VERSION``
            attribute, or ``None`` if it declares none.

    Returns:
        True if the declared version is compatible with the running core.
    """
    if isinstance(declared, bool) or not isinstance(declared, int):
        return False
    return declared == LINTRO_PLUGIN_API_VERSION


COMMON_RUN_OPTIONS = frozenset({"timeout"})
# Default for an omitted run_options. Its identity, not its value, tells
# __post_init__ that no declaration was given; it is never stored.
_OMITTED_RUN_OPTIONS: frozenset[str] = frozenset({"timeout"})


@dataclass(frozen=True)
class OptionSpec:
    """Classification of one per-tool option (#3676).

    Attributes:
        kind: Whether lintro or the tool owns the option.
        reason: One line explaining a judgement call. Required for a rule
            without a native home and for a ``cli_only`` option.
        cli_only: The option is lintro's but is not read from
            ``tools.<name>``, because it is not wired, not safe or set
            elsewhere there. ``reason`` says why and what to use instead.
    """

    kind: OptionKind
    reason: str = ""
    cli_only: bool = False

    def __post_init__(self) -> None:
        """Require a reason wherever the classification is a judgement call.

        Raises:
            ValueError: If a reason is missing, or a rule is marked cli_only.
        """
        needs_reason = self.cli_only or (
            self.kind is OptionKind.RULE_WITHOUT_NATIVE_HOME
        )
        if needs_reason and not self.reason.strip():
            raise ValueError(f"a {self.kind} option needs a one-line reason")
        if self.cli_only and self.kind is OptionKind.RULE:
            raise ValueError("a rule is never read from tools.<name>")

    @property
    def applies_from_yaml(self) -> bool:
        """Report whether ``tools.<name>.<option>`` is forwarded to the plugin.

        Returns:
            True for run options and rules without a native home, unless the
            option is ``cli_only``.
        """
        return self.kind is not OptionKind.RULE and not self.cli_only

    def because(self, reason: str, *, cli_only: bool = False) -> OptionSpec:
        """Return this classification with the reason for a judgement call.

        Args:
            reason: One line saying why the option was classified this way.
            cli_only: Keep the option out of ``tools.<name>``.

        Returns:
            A copy carrying the reason.
        """
        return replace(self, reason=reason, cli_only=cli_only)


def no_native_home(reason: str) -> OptionSpec:
    """Classify a rule that the tool cannot read from any config file.

    Args:
        reason: One line saying why the tool has no native home for it.

    Returns:
        A rule kept under ``tools.<name>`` in ``.lintro-config.yaml``.
    """
    return OptionSpec(OptionKind.RULE_WITHOUT_NATIVE_HOME, reason)


#: A run option that needs no explanation: lintro owns it.
RUN = OptionSpec(OptionKind.RUN)
#: A rule that belongs in the tool's own config file.
RULE = OptionSpec(OptionKind.RULE)


class _OptionKinds(Mapping[str, OptionSpec]):
    """Read-only snapshot of a definition's option classification.

    A caller that later changes its own dict cannot change a definition, and
    the snapshot pickles and deep-copies like a dict.
    """

    __slots__ = ("_data",)

    def __init__(self, data: Mapping[str, OptionSpec]) -> None:
        """Copy the classification.

        Args:
            data: Option name to classification.
        """
        self._data = dict(data)

    def __getitem__(self, key: str) -> OptionSpec:
        """Return one option's classification.

        Args:
            key: Option name.

        Returns:
            Its classification.
        """
        return self._data[key]

    def __iter__(self) -> Iterator[str]:
        """Iterate over option names.

        Returns:
            An iterator over the classified option names.
        """
        return iter(self._data)

    def __len__(self) -> int:
        """Count classified options.

        Returns:
            How many options are classified.
        """
        return len(self._data)

    def __repr__(self) -> str:
        """Show the classification.

        Returns:
            A readable representation.
        """
        return f"{type(self).__name__}({self._data!r})"

    def __reduce__(self) -> tuple[type[_OptionKinds], tuple[dict[str, OptionSpec]]]:
        """Pickle as the plain mapping it wraps.

        Returns:
            Constructor and arguments.
        """
        return type(self), (self._data,)


#: Each ``run_options`` set a definition derived from its ``option_kinds``,
#: by identity, to that definition. ``dataclasses.replace`` hands that exact
#: object back to the constructor; this lets ``__post_init__`` recognise it
#: without marking the public value (#3676).
_DERIVED_BY: weakref.WeakValueDictionary[int, ToolDefinition] = (
    weakref.WeakValueDictionary()
)


def _derived_by_live_definition(run_options: frozenset[str]) -> bool:
    """Tell whether a value is the derived run_options of a live definition.

    Args:
        run_options: Value passed to the constructor.

    Returns:
        True when a definition still alive derived this exact object.
    """
    owner = _DERIVED_BY.get(id(run_options))
    return owner is not None and owner.run_options is run_options


@dataclass(frozen=True)
class ToolDefinition:
    """Metadata describing a Lintro tool.

    This is the single source of truth for what a tool IS.
    Implementation details go in separate files (under implementations/).

    Attributes:
        name: Unique identifier for the tool (lowercase, e.g., "hadolint").
        description: Human-readable description of what the tool does.
        can_fix: Whether the tool can auto-fix issues.
        supports_stdin: Declared stdin support, or None when unspecified.
        in_process: True for execution without a binary, False for an external
            executable, or None when the plugin has not declared its mode.
        tool_type: Bitmask of ToolType flags describing capabilities.
        execution_class: Whether the tool is deterministic (runs under ``chk``
            and ``fmt``) or advisory (an AI finder; runs under
            ``lintro review`` only).
        file_patterns: Glob patterns for files this tool operates on.
        claims: What the tool touches and what it does to it — the declarative
            replacement for ``priority`` (#1735). Every pattern in
            ``file_patterns`` should appear in some claim; commitlint is the
            one exception, because it reads commit messages rather than files
            and therefore claims nothing.
        reads_tree: Whether the tool reads the working tree and so must run
            after mutation settles. False only for tools that read something
            else entirely (commitlint reads git commit messages), which are
            unordered and may run first.
        partitionable: Whether the tool's file set can be sharded or narrowed
            to a subset without changing its verdict. False for project-scoped
            tools whose analysis spans the whole graph (mypy, pylint,
            import-linter, type checkers, dependency audits).
        incremental_cacheable: Whether the tool's verdict on a file depends
            only on that file and lintro's configuration. False for a tool
            whose verdict also depends on data that changes on its own, such
            as an advisory database, a rule registry or the commit message.
            Keyword-only. When False, ``--incremental``
            never narrows it and never records its files as checked (#3578).
        native_configs: Config files the tool respects natively
            (Lintro won't interfere).
        version_command: Command to check tool version
            (e.g., ["hadolint", "--version"]).
        min_version: Minimum required version string.
        default_options: Default tool-specific options.
        default_timeout: Default execution timeout in seconds.
        run_options: Options accepted under tools.<name> in YAML. Derived
            from ``option_kinds`` when a plugin classifies its options.
        option_kinds: Classification of every option the plugin accepts,
            keyed by option name. Keyword-only. Every builtin tool declares
            one; a test fails when an option is missing (#3676).
    """

    # Identity
    name: str
    description: str

    # Capabilities
    can_fix: bool = False
    supports_stdin: bool | None = field(default=None, kw_only=True)
    in_process: bool | None = field(default=None, kw_only=True)
    tool_type: ToolType = ToolType.LINTER
    execution_class: ExecutionClass = ExecutionClass.DETERMINISTIC

    # File targeting
    file_patterns: list[str] = field(default_factory=list)

    # Declarative scheduling inputs (#1735). Conservative defaults: an
    # external plugin that declares nothing is treated as reading the tree and
    # as not shardable, which is the safe direction for both.
    claims: list[Claim] = field(default_factory=list)
    reads_tree: bool = True
    partitionable: bool = False
    incremental_cacheable: bool = field(default=True, kw_only=True)

    # Native config files this tool respects (Lintro should NOT interfere)
    native_configs: list[str] = field(default_factory=list)

    # Version checking
    version_command: list[str] | None = None
    min_version: str | None = None

    # Default options
    default_options: dict[str, object] = field(default_factory=dict)
    default_timeout: int = 30
    run_options: frozenset[str] = _OMITTED_RUN_OPTIONS
    option_kinds: Mapping[str, OptionSpec] = field(
        default_factory=dict,
        kw_only=True,
    )

    def __post_init__(self) -> None:
        """Validate tool definition and derive its YAML run options.

        ``option_kinds`` is copied into a read-only snapshot. With a
        classification, an omitted ``run_options`` is derived from it, and an
        explicit one, even ``frozenset({"timeout"})``, must agree with it.
        Without one, ``run_options`` is the plugin's own declaration and is
        kept as given, including a value copied from another definition, and
        an omitted one becomes ``COMMON_RUN_OPTIONS``.

        ``dataclasses.replace`` passes the old derived ``run_options`` back in.
        When the classification itself is replaced, that value is recognised
        (it is the derived set of a live definition) and derived again. That
        call is indistinguishable from constructing a definition with a fresh
        ``option_kinds`` and another definition's derived ``run_options``, which
        is treated the same way.

        Raises:
            ValueError: If name is empty, or an explicit ``run_options``
                disagrees with ``option_kinds``, which then is the only
                declaration.
        """
        if not self.name:
            raise ValueError("Tool name cannot be empty")
        carried = isinstance(self.option_kinds, _OptionKinds)
        kinds = _OptionKinds(self.option_kinds)
        object.__setattr__(self, "option_kinds", kinds)
        omitted = self.run_options is _OMITTED_RUN_OPTIONS
        if not kinds:
            if omitted:
                object.__setattr__(self, "run_options", COMMON_RUN_OPTIONS)
            return
        derived = frozenset(
            name for name, spec in kinds.items() if spec.applies_from_yaml
        )
        agrees = omitted or self.run_options == derived
        stale = not carried and _derived_by_live_definition(self.run_options)
        if not (agrees or stale):
            raise ValueError(
                f"{self.name}: declare run options in option_kinds, not run_options",
            )
        object.__setattr__(self, "run_options", derived)
        _DERIVED_BY[id(derived)] = self

    def __setstate__(self, state: dict[str, object]) -> None:
        """Restore a pickled or deep-copied definition.

        Args:
            state: The instance fields.
        """
        for name, value in state.items():
            object.__setattr__(self, name, value)
        if self.option_kinds:
            _DERIVED_BY[id(self.run_options)] = self

    @property
    def is_advisory(self) -> bool:
        """Report whether this tool produces advisory (nondeterministic) findings.

        Returns:
            True when the tool is an AI finder routed to ``lintro review``.
        """
        return self.execution_class is ExecutionClass.ADVISORY


@runtime_checkable
class LintroPlugin(Protocol):
    """Contract that all Lintro tools must satisfy.

    This protocol defines the interface for tool plugins. Tools can be
    implemented by inheriting from BaseToolPlugin or by implementing
    this protocol directly.

    Example:
        >>> class MyPlugin:
        ...     @property
        ...     def definition(self) -> ToolDefinition:
        ...         return ToolDefinition(name="my-tool", description="My tool")
        ...
        ...     def check(self, paths, options) -> ToolResult:
        ...         ...  # Implementation here
        ...
        ...     def fix(self, paths, options) -> ToolResult:
        ...         raise NotImplementedError("No fixing")
        ...
        ...     def set_options(self, **kwargs: object) -> None:
        ...         # Set tool options
        ...         ...
    """

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool's metadata."""
        ...

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Check files for issues.

        Args:
            paths: List of file or directory paths to check.
            options: Tool-specific options that override defaults.

        Returns:
            ToolResult containing check results and any issues found.
        """
        ...

    def fix(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Fix issues in files.

        Args:
            paths: List of file or directory paths to fix.
            options: Tool-specific options that override defaults.

        Returns:
            ToolResult containing fix results and any remaining issues.
        """
        ...

    def set_options(self, **kwargs: object) -> None:
        """Set tool-specific options.

        Args:
            **kwargs: Tool-specific options to set.
        """
        ...

    def doc_url(self, code: str) -> str | None:
        """Return a documentation URL for the given rule code.

        Args:
            code: The rule/error code (e.g., "E501", "SC2086").

        Returns:
            Documentation URL string, or None if no docs available.
        """
        ...
