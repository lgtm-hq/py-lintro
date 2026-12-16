"""Per-call bounds for the agent CLIs (lintro-ops #39, #2685).

A CLI provider spawns a whole agentic session per call. Left unbounded it can
read and grep the working tree turn after turn, which in dogfood is the base
commit, not the PR, and the slowest rounds spent six figures of input tokens
on one chunk. Every call therefore carries a turn limit resolved from its
kind, and each provider declares in its metadata how (and whether) its binary
can honour it alongside a read-only tool surface.

Why a context variable and not a ``complete()`` keyword: the providers'
``complete`` signatures sit exactly at the PLR0913 parameter ratchet, whose
baseline may only shrink, and the only object argument they take is the JSON
schema request, which several review calls do not pass. ``call_ai`` therefore
binds the bounds around the provider call with :func:`bound_cli_call`, and
the CLI providers read them with :func:`current_cli_call_options`. Only
the turn limit depends on them: the read-only tool surface is part of each
provider's base argv, so a call that reaches a provider without bounds is
read-only but turn-unlimited. The intended replacement is a single per-call
request object on ``complete()`` carrying the schema request and the bounds
together (tracked on #2553); this module's two functions are the seam that
refactor removes.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from types import MappingProxyType

from lintro.ai.enums.ai_call_kind import AICallKind

__all__ = [
    "DEFAULT_MAX_TURNS",
    "CliCallOptions",
    "bound_cli_call",
    "current_cli_call_options",
    "isolate_project_config",
    "project_config_isolated",
    "project_workspace_masked",
    "CallShape",
    "resolve_max_turns",
]

#: Turn limit per call kind when ``ai.transports.cli.max_turns`` is unset.
#: Review-type calls get twelve turns. Measured chunk calls answered in six
#: to nine turns, a cap of three left a two-file PR unreviewed and a cap of
#: eight still bound on first attempts inside normal variance, each bind
#: costing a ~200 s retry (#2685). The cap exists to stop runaway exploration
#: and make exhaustion explicit, so it sits above the observed range with
#: headroom. Summary and fix calls answer in one.
DEFAULT_MAX_TURNS = MappingProxyType(
    {
        AICallKind.REVIEW: 12,
        AICallKind.SUMMARY: 1,
        AICallKind.FIX: 1,
    },
)


@dataclass(frozen=True, slots=True)
class CallShape:
    """How a pass's provider call is made, beyond its prompt (#2733).

    Attributes:
        use_one_shot: When True, avoid durable provider sessions.
        no_tools: When True the CLI agent gets no tools and answers from the
            prompt alone — the whole run's shape when it has no tree to read
            (``ReviewCheckout.NONE``), a single call's after a turn limit.
    """

    use_one_shot: bool = False
    no_tools: bool = False


@dataclass(frozen=True, slots=True)
class CliCallOptions:
    """Per-call options a CLI provider renders into its argv.

    Attributes:
        max_turns: Agent turn limit for this call. Providers whose bounds do
            not support a turn limit ignore it.
        tools_disabled: When True the agent gets no tools at all and has to
            answer from the prompt in one turn (#2731): the shape of the
            retry after a turn-limited call. Providers whose read-only bound
            is a sandbox rather than a tool list ignore it.
    """

    max_turns: int | None = None
    tools_disabled: bool = False


def resolve_max_turns(*, call_kind: AICallKind, configured: int | None) -> int:
    """Return the effective turn limit for a call.

    Args:
        call_kind: What the call is for.
        configured: ``ai.transports.cli.max_turns``; an explicit value
            overrides every kind.

    Returns:
        The configured limit when set, else the kind's default.
    """
    if configured is not None:
        return configured
    return DEFAULT_MAX_TURNS[call_kind]


#: The bounds of the provider call in flight, set by ``call_ai`` for the
#: duration of one call. A context variable rather than a ``complete()``
#: keyword: the providers' ``complete`` signatures sit at the parameter
#: ratchet (PLR0913 baseline may only shrink), and the bounds are a
#: CLI-transport concern that only the CLI code paths read. Context variables
#: follow ``await`` and task boundaries, so parallel chunk calls each see
#: their own value.
_CURRENT_CALL: ContextVar[CliCallOptions | None] = ContextVar(
    "lintro_cli_call_options",
    default=None,
)


@contextmanager
def bound_cli_call(options: CliCallOptions | None) -> Iterator[None]:
    """Make *options* the bounds of the provider call issued inside the block.

    Args:
        options: The bounds to expose, or ``None`` for an unbounded call.

    Yields:
        None: The previous value is restored on exit.
    """
    token = _CURRENT_CALL.set(options)
    try:
        yield
    finally:
        _CURRENT_CALL.reset(token)


def current_cli_call_options() -> CliCallOptions | None:
    """Return the bounds of the provider call in flight, if any."""
    return _CURRENT_CALL.get()


#: Whether the working directory of the CLI calls in flight is untrusted
#: (#2925): a ``lintro review --pr`` run whose cwd is a worktree of the PR
#: head. Every file in that tree is pull-request content, so the agent CLIs
#: must not load it as their own project configuration (memory files,
#: settings, hooks, MCP servers). Run-scoped rather than a field of
#: :class:`CliCallOptions`, which ``call_ai`` rebuilds for every call: the
#: review run sets it once around all of its provider calls, and a provider
#: call that reaches ``complete()`` without ``call_ai`` still sees it.
_PROJECT_CONFIG_ISOLATED: ContextVar[bool] = ContextVar(
    "lintro_cli_project_config_isolated",
    default=False,
)


#: Whether that untrusted cwd was checked out with every agent-config path
#: left off disk (#3759): no ``.codex/``, ``.agents/``, ``AGENTS.md`` and the
#: rest of :mod:`lintro.ai.review.agent_config_paths`. Only meaningful while
#: :data:`_PROJECT_CONFIG_ISOLATED` is set. A provider whose CLI has no switch
#: of its own for some project file relies on it.
_WORKSPACE_MASKED: ContextVar[bool] = ContextVar(
    "lintro_cli_workspace_masked",
    default=False,
)


@contextmanager
def isolate_project_config(
    active: bool,
    *,
    workspace_masked: bool = False,
) -> Iterator[None]:
    """Mark the CLI calls issued inside the block as running in an untrusted cwd.

    Args:
        active: True when the calls' working directory holds untrusted
            content whose project configuration the agent CLIs must ignore.
            False leaves the calls unchanged; passing it explicitly keeps the
            call site a single ``with`` for both kinds of run.
        workspace_masked: True when that directory was checked out with the
            agent-config paths left off disk (#3759). Ignored when *active*
            is False.

    Yields:
        None: The previous values are restored on exit.
    """
    token = _PROJECT_CONFIG_ISOLATED.set(active)
    masked_token = _WORKSPACE_MASKED.set(active and workspace_masked)
    try:
        yield
    finally:
        _WORKSPACE_MASKED.reset(masked_token)
        _PROJECT_CONFIG_ISOLATED.reset(token)


def project_config_isolated() -> bool:
    """Return whether the CLI call in flight must ignore project configuration."""
    return _PROJECT_CONFIG_ISOLATED.get()


def project_workspace_masked() -> bool:
    """Return whether the untrusted cwd of the call in flight is masked (#3759)."""
    return _WORKSPACE_MASKED.get()
