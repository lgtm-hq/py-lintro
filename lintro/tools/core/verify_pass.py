"""The verify half of the mutate-then-verify ``fmt`` pipeline (#1743).

``lintro fmt`` runs the mutating capabilities (``FIX``, ``FORMAT``) in derived
DAG order and then makes **one** verify pass with the ``CHECK`` capabilities of
the same tools. For a mutating tool that declares ``CHECK``, that single pass is
the authoritative residual count, and the per-plugin "lint again after
formatting" taplo and sqlfluff carried privately is gone. Only a run-level pass
can see cross-tool interference: if ruff fixes a file and prettier then
reformats it, ruff's own post-fix lint already ran, and the new scheduler
deliberately sequences more mutating tools over the same files.

Every built-in mutator declares ``CHECK`` (#2607: prettier, oxfmt, rustfmt
and shfmt were the last ``FORMAT``-only claims), so this pass is the only
source of residuals and no tool keeps a private post-mutation recheck. An
external plugin that declares no ``CHECK`` claim is never asked for a residual
and keeps its own result contract. The pass also reports the *final state* of
each file rather than who wrote it last.
Attribution is not its job and does not need to be: since #2606 the scheduler
derives write-conflict edges, so two tools that could rewrite the same file
are never in flight at once and a residual can no longer be a lost write.

Scope narrowing
---------------
Verifying every file again would double the cost of a format run, so the pass
is narrowed with :class:`~lintro.utils.file_cache.FingerprintSnapshot`: every
file a mutating capability could be handed is stat'ed before the mutation
phase and re-stat'ed after it, and only the files whose fingerprint moved are
verified.

mtime **over-approximates**. A formatter that rewrites a file to byte-identical
content still bumps mtime, so a file that did not need re-verifying may be
re-verified anyway. That is a wasted check, not a wrong answer, and the
dangerous direction — a mutated file the pass skips — cannot occur while
fingerprints are trustworthy. Size alone is near-useless (a quote-style rewrite
is byte-for-byte the same length) and serves only as a cheap tiebreak.

The floor
---------
When fingerprints are unavailable or unreliable — a stat that fails, or a
filesystem with whole-second mtime granularity where a rewrite inside the same
second is invisible — the pass degrades to **every file handed to a mutating
capability**. That is the documented floor, not a separate implementation: the
same verify pass runs, over a wider file set. "Handed to" is literal: the
candidate set is built per tool and carries the run's ``--incremental`` and
``--diff`` scoping, so the floor can never re-check a file this run could not
have touched.

Residual accounting
-------------------
A file whose fingerprint did *not* move was not rewritten, so the issues it
had before the mutation phase are exactly the issues it has after it. The
authoritative residual is therefore the verify pass's findings on the changed
files plus the mutation phase's pre-fix findings on the unchanged ones, and the
displayed **net resolved** figure is derived from it rather than self-reported.
Nothing is counted twice: a tool's own post-fix opinion is discarded, not
added. A ``CHECK`` that could not answer produces no residual at all — see
:class:`~lintro.enums.verify_status.VerifyStatus`.

Where this lives
----------------
The pass reads tool claims, configures plugins and normalises issue paths, so
it sits in the ``tools`` layer next to
:mod:`lintro.tools.core.scheduler` — ``lintro.utils`` may not import
``lintro.tools``, ``lintro.plugins`` or ``lintro.parsers``. The half that is
pure path and fingerprint arithmetic stays below it, in
:mod:`lintro.utils.file_cache` and :mod:`lintro.utils.path_filtering`.
:mod:`lintro.utils.tool_executor` drives the pipeline and reaches this module
through the ``lintro.tools`` package re-export, which is the one edge the
layering baseline already records for it.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Protocol

from loguru import logger

from lintro.enums.action import Action
from lintro.enums.capability import MUTATING_CAPABILITIES, Cap
from lintro.enums.verify_status import VerifyStatus
from lintro.models.core.issue_identity import union_issues
from lintro.models.core.result_completeness import is_incomplete_result
from lintro.models.core.tool_outcome import (
    Checked,
    FixUnmeasured,
    NoFiles,
    Skipped,
    TimedOut,
    Unavailable,
)
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.base_issue import BaseIssue
from lintro.tools.core.verify_survivors import (
    left_unmeasured,
    not_auto_fixable,
    superseded_by_verify,
)
from lintro.utils.check_answered import check_answered
from lintro.utils.file_cache import FingerprintSnapshot, snapshot_fingerprints
from lintro.utils.issue_paths import (
    file_identity,
    remembering_real_paths,
    respell_findings,
    unmeasured_pairs,
)
from lintro.utils.path_filtering import (
    setup_exclude_patterns,
    walk_files_with_excludes,
)
from lintro.utils.quoting import quote_first_line
from lintro.utils.refused_command import (
    mark_refused_command,
    refused_command_failure,
)
from lintro.utils.result_reason import not_run_reason
from lintro.utils.url_redaction import redact_text

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from lintro.models.core.claim import Claim

__all__ = [
    "COARSE_MTIME_REASON",
    "CRASHED_REASON",
    "RESIDUAL_UNKNOWN_TEMPLATE",
    "SKIPPED_REASON",
    "TIMED_OUT_REASON",
    "UNRESOLVABLE_REASON",
    "UnresolvableToolError",
    "NARROWED_REASON",
    "UNREADABLE_REASON",
    "VERIFY_NOTE_TEMPLATE",
    "VerifiableTool",
    "VerifyBaseline",
    "VerifyOutcome",
    "VerifyScope",
    "VerifyStatus",
    "capture_verify_baseline",
    "check_answered",
    "fold_verify_results",
    "resolve_result_capability",
    "resolve_verify_scope",
    "run_verify_pass",
    "verifying_tools",
]

#: Reason recorded when fingerprints narrowed the scope successfully.
NARROWED_REASON: str = ""

#: Floor reason: the filesystem cannot distinguish a rewrite inside one second.
COARSE_MTIME_REASON: str = "coarse mtime resolution"

#: Floor reason: at least one candidate file could not be stat'ed.
UNREADABLE_REASON: str = "some files could not be fingerprinted"

#: Why a residual is unknown: the ``CHECK`` raised before it could answer.
CRASHED_REASON: str = "the verify check could not run ({error})"

#: Why a residual is unknown: the ``CHECK`` burned its deadline. A partial
#: answer over part of the scope is not an answer over the scope.
TIMED_OUT_REASON: str = "the verify check timed out"

#: Why a residual is unknown: the ``CHECK`` ran but did not complete, for
#: example a refused command or a crash on part of its scope (#3498). The
#: findings it did report are kept; its residual is not a measurement.
INCOMPLETE_REASON: str = "the verify check did not complete ({detail})"

#: Longest failure detail quoted in an incomplete verify check's reason.
_INCOMPLETE_DETAIL_LIMIT: int = 200

#: Why a residual is unknown: the ``CHECK`` returned without executing, a
#: version gate being the usual cause.
SKIPPED_REASON: str = "the verify check was skipped before it ran"

#: Why a residual is unknown: the registry could not resolve the tool, so
#: nothing is known about it — including its own ``remaining`` count.
UNRESOLVABLE_REASON: str = "the tool could not be resolved"

#: Note appended to a tool's output when its residual could not be measured.
#: Displayed instead of an after-count, never beside one.
RESIDUAL_UNKNOWN_TEMPLATE: str = (
    "Verify pass: residual unknown — {reason}. The {detected} issue(s) "
    "detected before the mutation phase are reported as-is; this run fails "
    "because the count after it was never measured."
)

#: Note appended to a tool's output when the verify pass and the fix pass
#: disagree about the residual. Lifted out of ``_fold_one`` so the tests and
#: ``docs/configuration.md`` pin the same string the run emits.
VERIFY_NOTE_TEMPLATE: str = (
    "Verify pass: {residual} issue(s) remain after all mutating tools ran "
    "(the fix pass reported {previous})."
)


class UnresolvableToolError(LookupError):
    """Raised when the registry cannot resolve a tool the run selected.

    Distinguishing this from "declares no claims" is what stops the verify
    pass failing open: an external plugin may legitimately declare no
    ``CHECK``, and its mutation result stands. A name that cannot be
    resolved is a different thing — nothing is known about it, so its
    self-reported ``remaining=0`` must not be trusted either.
    """


class VerifiableTool(Protocol):
    """The one thing the verify pass needs a configured plugin to do.

    Structural rather than nominal on purpose: ``lintro.tools`` and
    ``lintro.plugins`` are sibling layers, so this module may not name
    ``BaseToolPlugin``. It only ever calls ``check``, which makes the narrow
    protocol the honest signature anyway.
    """

    def check(
        self,
        paths: list[str],
        options: dict[str, object],
    ) -> ToolResult:
        """Report diagnostics for the given paths without modifying them.

        Args:
            paths: Files or directories to check.
            options: Runtime options for this invocation.

        Returns:
            ToolResult: The tool's check-mode result.
        """
        ...  # pragma: no cover - protocol declaration


def _definition_for(tool_name: str) -> object:
    """Resolve a tool definition out of the registry.

    Args:
        tool_name: Registry key of the tool.

    Returns:
        The tool's definition object.

    Raises:
        UnresolvableToolError: If the registry cannot resolve the name.
    """
    # Imported here rather than at module scope: ``lintro.tools.__init__``
    # re-exports this module, so a top-level import would close a cycle. The
    # scheduler resolves its own claims the same way.
    from lintro.tools import tool_manager

    try:
        return tool_manager.get_tool(tool_name).definition
    except (AttributeError, KeyError, ValueError, RuntimeError) as exc:
        raise UnresolvableToolError(tool_name) from exc


def _claims_for(tool_name: str) -> list[Claim]:
    """Read a tool's declared claims, tolerating an unresolvable name.

    An unresolvable name propagates the ``UnresolvableToolError`` that
    :func:`_definition_for` raises.

    Args:
        tool_name: Registry key of the tool.

    Returns:
        The tool's claims, or an empty list when it declares none.
    """
    return list(getattr(_definition_for(tool_name), "claims", None) or ())


def _is_project_check(tool_name: str) -> bool:
    """Report whether a tool's ``CHECK`` answers over its whole project.

    A definition with ``partitionable=False`` ignores per-file arguments and
    checks from its root (rustfmt and clippy-style), so an answered verdict
    covers every file the tool could ever report on — not just the ones the
    run's scope named.

    Args:
        tool_name: Registry key of the tool.

    Returns:
        True for project-scoped checks. An unresolvable name returns False
        so the fold keeps its conservative per-file behavior.
    """
    try:
        definition = _definition_for(tool_name)
    except UnresolvableToolError:
        return False
    return getattr(definition, "partitionable", False) is False


def _claims_or_none(tool_name: str) -> list[Claim] | None:
    """Read a tool's claims, reporting an unresolvable name as ``None``.

    Args:
        tool_name: Registry key of the tool.

    Returns:
        The tool's claims, or ``None`` when the registry cannot resolve it.
    """
    try:
        return _claims_for(tool_name)
    except UnresolvableToolError:
        logger.debug(f"Verify pass cannot resolve tool {tool_name!r}")
        return None


def resolve_result_capability(*, tool_name: str, action: Action) -> Cap | None:
    """Return the capability a tool's result represents for one action.

    Args:
        tool_name: Registry key of the tool.
        action: The action the executor ran.

    Returns:
        ``Cap.CHECK`` outside a fix run. Inside one, the earliest mutating
        capability the tool declares (``FIX`` before ``FORMAT``, matching the
        scheduler's phase order), or ``None`` when the tool declares no
        mutating capability at all.
    """
    if action != Action.FIX:
        return Cap.CHECK
    declared: set[Cap] = set()
    for claim in _claims_or_none(tool_name) or ():
        declared |= claim.capabilities & MUTATING_CAPABILITIES
    if Cap.FIX in declared:
        return Cap.FIX
    if Cap.FORMAT in declared:
        return Cap.FORMAT
    return None


def _mutating_patterns_by_tool(
    tool_names: Sequence[str],
) -> dict[str, list[str]]:
    """Map each selected tool to the file patterns it may rewrite.

    Args:
        tool_names: Tools selected for the run.

    Returns:
        Sorted, de-duplicated glob patterns per tool, omitting tools that
        rewrite nothing addressed by pattern. A project-scoped claim (no
        patterns) contributes nothing, because it is not addressed by pattern.
    """
    by_tool: dict[str, list[str]] = {}
    for name in tool_names:
        patterns: set[str] = set()
        for claim in _claims_or_none(name) or ():
            if claim.is_mutating:
                patterns.update(claim.patterns)
        if patterns:
            by_tool[name] = sorted(patterns)
    return by_tool


def verifying_tools(tool_names: Sequence[str]) -> list[str]:
    """Return the selected tools that declare a ``CHECK`` capability.

    Args:
        tool_names: Tools selected for the run, in execution order.

    Returns:
        The subset that can verify, in the same order. A tool with no
        ``CHECK`` claim (no built-in since #2607; an external plugin may)
        has no residual to report and is not asked for one.
    """
    return [name for name, resolvable in _verify_targets(tool_names) if resolvable]


def _verify_targets(tool_names: Sequence[str]) -> list[tuple[str, bool]]:
    """Return every tool the verify pass must account for, and whether it resolved.

    Two different things used to collapse onto "no claims": prettier
    legitimately declares no ``CHECK`` and its mutation result stands, while a
    name the registry cannot resolve is a tool nothing is known about. Folding
    the second like the first would trust its self-reported ``remaining=0``,
    which is the fail-open this pass exists to close.

    Args:
        tool_names: Tools selected for the run, in execution order.

    Returns:
        ``(name, resolvable)`` pairs, in order. Resolvable tools appear only
        when they declare ``CHECK``; unresolvable ones always appear, so the
        pass can report that it could not verify them.
    """
    targets: list[tuple[str, bool]] = []
    for name in tool_names:
        claims = _claims_or_none(name)
        if claims is None:
            targets.append((name, False))
            continue
        if any(Cap.CHECK in claim.capabilities for claim in claims):
            targets.append((name, True))
    return targets


@dataclass(frozen=True)
class VerifyOutcome:
    """What the verify pass could say about one tool.

    Three states, not two. ``VERIFIED`` and ``UNCHANGED`` are both verdicts:
    the residual was measured, or nothing needed measuring because nothing was
    rewritten. ``UNKNOWN`` is the absence of a verdict, and the fold keeps it
    that way — the tool's residual is reported as unknown rather than as a
    number nobody measured.

    Attributes:
        tool: The verifying tool's registry name.
        result: Its full or partial ``CHECK`` result, if available.
        status: Which of the three outcomes this is.
        unknown_reason: Why the residual could not be measured. Set on
            ``UNKNOWN`` and rendered next to the tool, empty otherwise.
    """

    tool: str
    result: ToolResult | None
    status: VerifyStatus = VerifyStatus.VERIFIED
    unknown_reason: str = ""

    def __post_init__(self) -> None:
        """Validate that an unknown outcome carries its reason.

        Raises:
            ValueError: If the status and the reason disagree.
        """
        if self.status is VerifyStatus.UNKNOWN and not self.unknown_reason:
            raise ValueError("unknown_reason is required when status is UNKNOWN")
        if self.unknown_reason and self.status is not VerifyStatus.UNKNOWN:
            raise ValueError("unknown_reason is only valid on an UNKNOWN status")

    @property
    def ran(self) -> bool:
        """Report whether the pass reached a verdict for this tool.

        Returns:
            bool: False only when the residual is unknown.
        """
        return self.status is not VerifyStatus.UNKNOWN


@dataclass(frozen=True)
class VerifyScope:
    """The file set the verify pass will run over, and how it was chosen.

    Attributes:
        files: Absolute paths to verify.
        narrowed: True when fingerprints selected the set; False when the
            pass fell back to the documented floor.
        floor_reason: Why the floor was used, empty when ``narrowed``.
        targets: What to hand the verifying tools instead of ``files``. Set
            only on the floor of an unnarrowed run, where the run's original
            scan paths cover the same set far more cheaply than thousands of
            file arguments. Empty under ``--incremental`` or ``--diff``, where
            the scan paths cover strictly more than the candidates do.
    """

    files: tuple[str, ...]
    narrowed: bool
    floor_reason: str = NARROWED_REASON
    targets: tuple[str, ...] = ()

    @property
    def scan_targets(self) -> tuple[str, ...]:
        """Return what to hand the verifying tools as their scan targets.

        A narrowed scope hands over the changed files themselves. The floor
        of an unnarrowed run hands over the run's original paths instead of
        thousands of individual file arguments: the set is the same, and
        letting each tool do its own discovery keeps the fallback from being
        pathologically slower than the run it is verifying. Under
        ``--incremental`` or ``--diff`` that equivalence does not hold, so the
        floor names the candidate files.

        Returns:
            Scan targets for ``tool.check``.
        """
        return self.targets or self.files

    @property
    def summary(self) -> str:
        """Describe the scope in one console-ready clause.

        Returns:
            A string such as ``"12 changed file(s)"`` or ``"340 file(s)
            (coarse mtime resolution)"``.
        """
        if self.narrowed:
            return f"{len(self.files)} changed file(s)"
        return f"{len(self.files)} file(s) ({self.floor_reason})"


@dataclass(frozen=True)
class VerifyBaseline:
    """Fingerprints taken before the mutation phase, plus the floor set.

    Attributes:
        candidates: Every file a mutating capability could be handed. This is
            the documented floor the pass degrades to.
        snapshot: Fingerprints of those files as of just before mutation.
        scan_paths: The run's original scan targets, handed to the verifying
            tools when the pass falls back to the floor. Empty when the run
            was narrowed by ``--incremental`` or ``--diff``, because the scan
            paths then cover more than the candidates do.
    """

    candidates: tuple[str, ...]
    snapshot: FingerprintSnapshot = field(
        default_factory=lambda: FingerprintSnapshot(fingerprints={}),
    )
    scan_paths: tuple[str, ...] = ()


def _incremental_subset(*, tool_name: str, files: Sequence[str]) -> list[str]:
    """Restrict a tool's file set to what its incremental cache calls changed.

    Reads the cache and never writes it: files are recorded as checked only
    by a ``check`` run, after the tool has run (#3578).

    Args:
        tool_name: Registry key whose cache to consult.
        files: Files the tool would otherwise be handed.

    Returns:
        The subset the tool's cache reports as changed since its last run.
    """
    from lintro.utils.file_cache import ToolCache

    return ToolCache.load(tool_name).get_changed_files(list(files))


def capture_verify_baseline(
    *,
    tools_to_run: Sequence[str],
    paths: Sequence[str],
    exclude: str | None,
    include_venv: bool,
    incremental: bool = False,
    diff_base: str | None = None,
) -> VerifyBaseline:
    """Fingerprint every file the mutation phase could rewrite.

    The candidate set is built per tool and unioned, not from one walk over
    the union of every mutating pattern. That difference only shows up under
    ``--incremental``, where each tool has its own idea of what changed, but
    getting it wrong would let the floor re-check files this run could never
    have touched and report their diagnostics as its residual.

    Args:
        tools_to_run: Tools selected for the run.
        paths: Scan targets given to the run.
        exclude: Comma-separated CLI exclude patterns, or ``None``.
        include_venv: Whether virtual-environment directories are in scope.
        incremental: Whether the run only scans files changed since the tool's
            last run. Applied per tool, from its own cache.
        diff_base: Resolved ``--diff`` base ref, or ``None``. Restricts the
            candidates the same way the mutation phase was restricted.

    Returns:
        VerifyBaseline: The floor file set and its pre-mutation fingerprints.
        Empty when no selected tool declares a pattern-addressed mutating
        claim. An empty baseline is not a no-op: ``run_verify_pass`` still
        emits an outcome per verifying tool, and the fold then carries every
        pre-fix finding and fails the run, because nothing was verified.
    """
    patterns_by_tool = _mutating_patterns_by_tool(tools_to_run)
    if not patterns_by_tool:
        return VerifyBaseline(candidates=())

    # Resolve excludes the way a plugin's own discovery does — CLI patterns
    # plus the built-in defaults and ``.lintro-ignore`` — so the floor is the
    # files the mutating tools would actually be handed, not every file on
    # disk that happens to match a claimed pattern.
    exclude_patterns = setup_exclude_patterns(
        [p.strip() for p in (exclude or "").split(",") if p.strip()],
    )
    candidates: set[str] = set()
    for tool_name, patterns in patterns_by_tool.items():
        files = walk_files_with_excludes(
            paths=list(paths),
            file_patterns=patterns,
            exclude_patterns=exclude_patterns,
            include_venv=include_venv,
            diff_base=diff_base,
            # Each tool's own discovery reports the error (#3858).
            on_walk_error=lambda _error: None,
        )
        if incremental:
            files = _incremental_subset(tool_name=tool_name, files=files)
        candidates.update(files)

    ordered = tuple(sorted(candidates))
    return VerifyBaseline(
        candidates=ordered,
        snapshot=snapshot_fingerprints(ordered),
        # Handing the tools the original scan paths is a cheap shortcut that
        # only holds when the candidate set *is* everything under them. Once
        # the run is narrowed by --incremental or --diff it is not, so the
        # floor must name the files instead of re-widening to the tree.
        scan_paths=() if (incremental or diff_base) else tuple(paths),
    )


def resolve_verify_scope(baseline: VerifyBaseline) -> VerifyScope:
    """Re-stat the baseline and decide which files the verify pass covers.

    Args:
        baseline: Fingerprints captured before the mutation phase.

    Returns:
        VerifyScope: The narrowed set when fingerprints are trustworthy,
        otherwise the full candidate set with the reason recorded.
    """
    if not baseline.candidates:
        return VerifyScope(files=(), narrowed=True)
    # Unreadable first: a snapshot with a failed stat is also not reliable, so
    # the order is what decides which of the two reasons the run reports.
    if baseline.snapshot.unreadable or len(baseline.snapshot.fingerprints) != len(
        baseline.candidates,
    ):
        return VerifyScope(
            files=baseline.candidates,
            narrowed=False,
            floor_reason=UNREADABLE_REASON,
            targets=baseline.scan_paths,
        )
    if not baseline.snapshot.is_reliable:
        return VerifyScope(
            files=baseline.candidates,
            narrowed=False,
            floor_reason=COARSE_MTIME_REASON,
            targets=baseline.scan_paths,
        )
    return VerifyScope(
        files=tuple(baseline.snapshot.changed_paths()),
        narrowed=True,
    )


def _pre_fix_issues(result: ToolResult) -> list[BaseIssue]:
    """Return the issues a tool saw before it started rewriting files.

    Args:
        result: A mutation-phase result.

    Returns:
        ``initial_issues`` when the tool recorded them, otherwise the issues
        it reported. A tool that records neither contributes nothing, which is
        correct: it had nothing to say about the files it left alone.
    """
    if result.initial_issues:
        return list(result.initial_issues)
    return list(result.issues) if result.issues else []


def _carried_findings(mutation: ToolResult) -> list[BaseIssue]:
    """Return the findings a mutation result carries into verification.

    Args:
        mutation: A mutation-phase result, before any fold.

    Returns:
        The pre-fix findings. An incomplete mutation (failed to execute,
        timed out, unknown residual or a malformed report) also carries the
        findings its later passes really reported, once each by finding
        identity, so a file the verify pass does not re-examine keeps them
        (#3352).
    """
    detected = _pre_fix_issues(mutation)
    if not is_incomplete_result(mutation):
        return detected
    return union_issues(detected, mutation.issues)


#: Errors a plugin raises while applying its options that are not
#: programming errors in the verify path: its own I/O, missing state, or a
#: failure it reports itself. The mutation phase already recorded the tool as
#: failed for the same cause, so the verify retry must not abort the report.
_CONFIGURE_ERRORS: tuple[type[Exception], ...] = (
    AttributeError,
    KeyError,
    OSError,
    RuntimeError,
    ValueError,
)


def _could_not_run(name: str, exc: Exception) -> VerifyOutcome:
    """Record a verify check that raised before it could answer.

    The row that follows flips to failed with a note that reads like a lint
    finding, so the warning says plainly that the residual is unknown rather
    than measured. Only the redacted detail is logged: a traceback would
    carry the raw message into ``debug.log`` and ``--debug`` output.

    Args:
        name: Tool whose verify check failed.
        exc: What it raised.

    Returns:
        VerifyOutcome: An unknown residual naming the error.
    """
    # The error may echo a configured URL, so credentials are cut before it
    # reaches the log or the report.
    detail = f"{type(exc).__name__}: {redact_text(str(exc))}"
    logger.warning(f"Verify pass for {name} could not run: {detail}")
    return VerifyOutcome(
        tool=name,
        result=None,
        status=VerifyStatus.UNKNOWN,
        unknown_reason=CRASHED_REASON.format(error=detail),
    )


def run_verify_pass(
    *,
    tools_to_run: Sequence[str],
    scope: VerifyScope,
    configure: Callable[..., VerifiableTool],
) -> list[VerifyOutcome]:
    """Run the ``CHECK`` capability of every verifying tool over the scope.

    Every verifying tool gets an outcome, including one whose ``CHECK`` never
    ran. That matters because a mutating tool now reports ``remaining=0`` after
    a clean fix: treating "no verify row" as "trust that zero" would let a run
    with unfixable issues exit 0. An outcome that did not run carries no
    verified files, so the fold falls back to the tool's pre-fix findings for
    *every* file — the same answer the mutation phase would have given before
    this pipeline existed.

    Args:
        tools_to_run: Tools selected for the run, in execution order.
        scope: The file set to verify.
        configure: Callable taking ``tool_name`` and returning the configured,
            check-mode plugin copy to execute. Supplied by the executor so
            this module stays free of configuration concerns.

    Returns:
        list[VerifyOutcome]: One outcome per verifying tool.

    Raises:
        TypeError: If a programming error occurs while a tool is configured
            or a check runs.
        AttributeError: If a programming error occurs while a check runs.
            The same error from ``configure`` is a plugin that could not
            apply its options, recorded as an unknown residual.
    """
    outcomes: list[VerifyOutcome] = []
    files = list(scope.scan_targets)
    for name, resolvable in _verify_targets(tools_to_run):
        if not resolvable:
            # Nothing is known about this tool, so nothing about its residual
            # can be trusted either.
            outcomes.append(
                VerifyOutcome(
                    tool=name,
                    result=None,
                    status=VerifyStatus.UNKNOWN,
                    unknown_reason=UNRESOLVABLE_REASON,
                ),
            )
            continue
        if not scope.files:
            # Nothing was rewritten, so nothing needs re-checking. The tool's
            # pre-fix findings are still its post-fix findings.
            outcomes.append(
                VerifyOutcome(
                    tool=name,
                    result=None,
                    status=VerifyStatus.UNCHANGED,
                ),
            )
            continue
        started = time.monotonic()
        try:
            tool = configure(tool_name=name)
        except _CONFIGURE_ERRORS as exc:
            # The mutation phase failed on the same configuration and already
            # reports the tool as failed. Configuring it again for the verify
            # pass fails the same way; that leaves its residual unknown, and
            # must not lose the report of every other tool. Only
            # ``configure`` is guarded: an AttributeError from ``check``
            # below is still a programming error.
            outcomes.append(_could_not_run(name, exc))
            continue
        try:
            # A refusal the plugin caught still marks the run incomplete, so
            # it never reads as a verdict (#3497, #3498).
            result = mark_refused_command(tool, tool.check(files, {}), fix=False)
            ToolResult.validate_outcome(result)
            execution = result.outcome.execution
        except (TypeError, AttributeError):
            # Programming errors propagate, exactly as they do out of the
            # mutation phase. Swallowing them here would make a bug in the
            # verify path indistinguishable from a tool that genuinely could
            # not run.
            raise
        except (KeyError, OSError, RuntimeError, ValueError) as exc:
            refused = refused_command_failure(tool, name=name, fix=False)
            if refused is not None:
                # A refusal that escaped the plugin, possibly an npx integrity
                # failure found after the tool ran: name it with the refusal's
                # own lead-in instead of as a crash (#3497).
                reason = _incomplete_reason(refused)
                logger.warning(f"Verify pass for {name}: {reason}")
                outcomes.append(
                    VerifyOutcome(
                        tool=name,
                        result=None,
                        status=VerifyStatus.UNKNOWN,
                        unknown_reason=reason,
                    ),
                )
                continue
            # A brand-new failure path: the residual is unknown, not measured.
            outcomes.append(_could_not_run(name, exc))
            continue
        result = replace(
            result,
            capability=Cap.CHECK,
            duration_seconds=time.monotonic() - started,
        )
        if isinstance(execution, TimedOut):
            # A timed-out CHECK examined only part of its target set — a
            # multi-root aggregator such as golangci-lint still returns the
            # findings the roots that finished produced — so it is no verdict
            # over the scope at all.
            outcomes.append(
                VerifyOutcome(
                    tool=name,
                    result=result,
                    status=VerifyStatus.UNKNOWN,
                    unknown_reason=_incomplete_reason(result),
                ),
            )
            continue
        if (
            result.execution_failed
            or result.residual_unknown
            or _failed_without_findings(result)
            or _declined_reason(result)
        ):
            # A failed check without parsed findings, a refused command or
            # a crash cannot answer. Any findings are real but partial,
            # so it is no verdict over the scope. Keep the result so the fold
            # retains those findings beside the pre-fix ones (#3498).
            outcomes.append(
                VerifyOutcome(
                    tool=name,
                    result=result,
                    status=VerifyStatus.UNKNOWN,
                    unknown_reason=_incomplete_reason(result),
                ),
            )
            continue
        if isinstance(execution, (Skipped, Unavailable)):
            # The check returned without executing — a version gate, most
            # often. ``success=True, issues_count=0`` is the shape of a clean
            # verdict, but no file was examined, so trusting it would drop the
            # tool's pre-fix findings as "fixed". Report it as unverified.
            outcomes.append(
                VerifyOutcome(
                    tool=name,
                    result=None,
                    status=VerifyStatus.UNKNOWN,
                    unknown_reason=(
                        f"the verify tool is unavailable: {execution.reason}"
                        if isinstance(execution, Unavailable)
                        else SKIPPED_REASON
                    ),
                ),
            )
            continue
        if isinstance(execution, NoFiles):
            # The tool's own discovery matched none of the scope's files, so
            # it verified nothing. Unlike a skip this is routine — the scope is
            # the union over every mutating tool, so a tool that rewrote
            # nothing is handed another tool's files — and it means this tool
            # rewrote nothing either. Its pre-fix findings simply stand.
            outcomes.append(
                VerifyOutcome(
                    tool=name,
                    result=None,
                    status=VerifyStatus.UNCHANGED,
                ),
            )
            continue
        outcomes.append(
            VerifyOutcome(
                tool=name,
                result=result,
                status=VerifyStatus.VERIFIED,
            ),
        )
    return outcomes


def _declined_reason(result: ToolResult) -> str | None:
    """Distinguish a declined check from routine empty file discovery.

    Args:
        result: The tool's check response.

    Returns:
        The reason a matched scope was left unchecked, or None.
    """
    if isinstance(result.outcome.execution, Checked):
        return not_run_reason(result)
    return None


def _failed_without_findings(result: ToolResult) -> bool:
    """Identify a failed check that supplied no verdict.

    Args:
        result: The returned check result.

    Returns:
        True for a failure without parsed findings. Strict unavailability
        has a separate reason and must reach the availability check.
    """
    return not result.success and not result.issues and not result.unavailable


def _incomplete_reason(result: ToolResult) -> str:
    """Name why an incomplete verify check is no verdict.

    Args:
        result: A failed or incomplete verification check.

    Returns:
        :data:`INCOMPLETE_REASON` quoting the first line of the check's own
        output, which carries the refusal or failure, when it has any.
    """
    if result.timed_out:
        # A completed file's warning may lead the output. Only the producer
        # can distinguish a second failure from the timeout itself.
        extra = quote_first_line(
            result.failure_besides_timeout if result.execution_failed else None,
            limit=_INCOMPLETE_DETAIL_LIMIT,
        )
        return _join_reasons(TIMED_OUT_REASON, extra)
    if declined := _declined_reason(result):
        return declined
    detail = quote_first_line(result.output, limit=_INCOMPLETE_DETAIL_LIMIT)
    fallback = "execution failed"
    if _failed_without_findings(result) and not result.execution_failed:
        fallback = "check failed without parsed findings"
    return INCOMPLETE_REASON.format(detail=detail or fallback)


def _join_reasons(*reasons: str) -> str:
    """Join the distinct non-empty reasons a residual is unknown, in order.

    Args:
        *reasons: Reasons from the mutation and the verify pass.

    Returns:
        The reasons joined with ``"; "``, each once.
    """
    return "; ".join(dict.fromkeys(reason for reason in reasons if reason))


def _verified_paths(
    *,
    selected: set[str],
    verify: ToolResult | None,
    fallback_cwd: str | None,
) -> set[str]:
    """Return every file the verify pass can be said to have covered.

    The narrowed scope is the *intent*; it is not the whole answer. Several
    fix-capable tools ignore the paths they are handed and check their whole
    project — clippy runs ``cargo clippy`` from the crate root with no file
    arguments, golangci-lint does the same from the module root — so their
    ``CHECK`` reports on files the scope never named. Counting only
    ``scope.files`` as verified would carry those files' pre-fix findings as
    survivors *and* append the same findings again from the verify result,
    inflating ``remaining``, deflating ``fixed``, and leaving a residual that
    can never reach zero.

    A file the check actually reported on has been re-examined by definition,
    whatever the scope asked for, so its verdict replaces the pre-fix one.

    Args:
        selected: Canonical files the verify pass was asked to cover.
        verify: The tool's ``CHECK`` result, or ``None`` when it produced no
            verdict — in which case nothing was verified at all.
        fallback_cwd: Directory to resolve the verify result's relative paths
            against when it records none of its own. This is the mutation
            result's ``cwd``: a tool's check and its fix run from the same
            place (clippy and rustfmt from the crate root, everything else
            from ``prepare``'s working directory), and only the fix side is
            stamped today. Without it a crate-relative ``src/lib.rs`` would be
            keyed under the *process* directory and match nothing, so the
            union this function exists for would never engage.

    Returns:
        Absolute paths whose pre-fix findings are superseded.
    """
    if verify is None:
        return set()
    covered = selected.copy()
    for issue in verify.issues:
        path = file_identity(issue.file, verify.cwd or fallback_cwd)
        if path:
            covered.add(path)
    return covered


def _verify_findings(
    mutation: ToolResult,
    verify: ToolResult | None,
    selected: set[str] | None = None,
) -> list[BaseIssue]:
    """Express check findings in the mutation report's path space.

    Args:
        mutation: The original report that anchors relative file names.
        verify: Recheck that may have run from a different directory.
        selected: Selected files. A whole-project check can report other
            files in its own spelling. A partial report merges all names.

    Returns:
        Findings using the existing spelling for known paths, so the shared
        issue union and subsequent report serialization agree on identity.
    """
    if verify is None or not verify.issues:
        return []
    known = (*mutation.issues, *mutation.initial_issues)
    if selected is not None:
        known = tuple(
            i for i in known if file_identity(i.file, mutation.cwd) in selected
        )
    return respell_findings(
        verify.issues,
        cwd=verify.cwd,
        known=known,
        known_cwd=mutation.cwd,
    )


def _fold_unknown(
    *,
    mutation: ToolResult,
    outcome: VerifyOutcome,
) -> ToolResult:
    """Mark a tool's residual as unmeasured rather than inventing a number.

    "The check could not tell us" is a third state beside "clean" and "N
    remaining", and it has to survive all the way to the display. Carrying the
    pre-fix findings and calling the difference ``fixed`` would report a
    measurement this run never took: the only honest after-count is none at
    all. The run fails, so an unknown residual can never be read as a pass.

    Args:
        mutation: The tool's mutation-phase result.
        outcome: The tool's ``UNKNOWN`` verify outcome.

    Returns:
        ToolResult: ``mutation`` carrying detected findings, no fixed or
        remaining count, and the reason the residual is unknown. Incomplete
        reports also retain usable post-fix findings without duplicates.
    """
    detected = _pre_fix_issues(mutation)
    note = RESIDUAL_UNKNOWN_TEMPLATE.format(
        reason=outcome.unknown_reason,
        detected=len(detected),
    )
    # The verification is itself incomplete here, so findings a later stage
    # really reported (a failed fix retry, a check that timed out part-way)
    # are kept beside the detected ones rather than cut back to them (#3352).
    verified = _verify_findings(mutation, outcome.result)
    retained = union_issues(verified, mutation.issues, detected)
    keeps_later = bool(mutation.parse_failures_count) or len(retained) > len(
        union_issues(detected),
    )
    if keeps_later:
        detected = retained
        note = (
            f"Verify pass: residual unknown — {outcome.unknown_reason}. "
            "Usable findings from the reports are retained; "
            "complete fix accounting is unavailable."
        )
    output = mutation.output or ""
    accounting = mutation.outcome.accounting
    # No after-count exists. Build the failed verification and unknown
    # accounting together so validation never sees a contradictory intermediate.
    return replace(
        mutation,
        output=f"{output}\n{note}" if output.strip() else note,
        issues=detected,
        issues_count=len(detected),
        initial_issues_count=(
            len(detected)
            if accounting.initial is None and not keeps_later
            else accounting.initial
        ),
        fixed_issues_count=None,
        remaining_issues_count=None,
        residual_unknown=True,
        residual_unknown_reason=outcome.unknown_reason,
        inspected_paths=None,
        findings_complete=False,
        no_files=False,
        success=False,
    )


def _fold_check_verdict(mutation: ToolResult, verify: ToolResult | None) -> ToolResult:
    """Retain producer completeness and native errors across verification.

    Args:
        mutation: Mutation result that will carry the final residual.
        verify: Final check result, or None for an unchanged scope.

    Returns:
        A validated replacement carrying both phases' evidence.
    """
    # A successful phase needs no proof explaining a failed lint verdict;
    # failed phases still require the producer's explicit completeness proof.
    complete = mutation.success or mutation.findings_complete
    if verify is None:
        return replace(mutation, findings_complete=complete)
    # A per-file timeout also sets execution_failed. Propagating that flag
    # alone would make reports quote the fix output as the failure reason.
    failed = mutation.execution_failed or (
        verify.execution_failed and not verify.timed_out
    )
    duration = mutation.duration_seconds
    if verify.duration_seconds is not None:
        duration = (duration or 0.0) + verify.duration_seconds
    output = mutation.output
    if not verify.success and not verify.findings_complete and verify.output:
        output = "\n".join(filter(None, (output, verify.output)))
    return replace(
        mutation,
        duration_seconds=duration,
        findings_complete=complete and (verify.success or verify.findings_complete),
        execution_failed=failed,
        success=mutation.success and not failed,
        no_files=mutation.no_files and not failed,
        output=output,
    )


def _fold_one(
    *,
    mutation: ToolResult,
    outcome: VerifyOutcome,
    scope: VerifyScope,
    project_check: bool = False,
) -> ToolResult:
    """Replace a mutation result's residual with the authoritative one.

    Args:
        mutation: The tool's mutation-phase result.
        outcome: The tool's verify-pass outcome.
        scope: The file set the verify pass covered.
        project_check: True when the tool's ``CHECK`` examines its project
            rather than the files it was handed; an answered verdict from such
            a check supersedes the pre-fix findings in every unit it ran over,
            which is the whole project unless it names ``checked_units``.

    Returns:
        ToolResult: ``mutation`` with the verify pass's residual, the derived
        fixed count, and a note when the two disagreed. The pre-fix issue list
        is preserved so the "detected / remaining" view still renders.
    """
    # A later check cannot reconstruct a report that could not be fully parsed.
    # Execution failures can still gain a measured residual from an answered
    # check below.
    mutation_outcome = mutation.outcome
    accounting = mutation_outcome.accounting
    verify = outcome.result
    carried = _carried_findings(mutation)
    mutation = _fold_check_verdict(mutation, verify)
    if verify and verify.parse_failures_count:
        mutation = replace(
            mutation,
            parse_failures_count=(mutation.parse_failures_count or 0)
            + verify.parse_failures_count,
        )
    # A fix that could not be measured keeps its own reason beside the verify
    # pass's, so a crashed fix whose check also failed names both causes.
    mutation_reason = accounting.reason if isinstance(accounting, FixUnmeasured) else ""
    if mutation.parse_failures_count:
        unknown_reason = _join_reasons(mutation_reason, outcome.unknown_reason)
        return _fold_unknown(
            mutation=mutation,
            outcome=VerifyOutcome(
                tool=mutation.name,
                result=verify,
                status=VerifyStatus.UNKNOWN,
                unknown_reason=(
                    unknown_reason or "tool output could not be fully parsed"
                ),
            ),
        )
    if outcome.status is VerifyStatus.UNKNOWN:
        return _fold_unknown(
            mutation=mutation,
            outcome=replace(
                outcome,
                unknown_reason=_join_reasons(mutation_reason, outcome.unknown_reason),
            ),
        )
    if verify is not None and (
        is_incomplete_result(verify)
        or _failed_without_findings(verify)
        or _declined_reason(verify)
    ):
        # An incomplete check (a timeout, a refused command, a crash on part
        # of the scope) reported only the findings of the invocations that
        # finished. That is no residual over the scope: the survivors
        # arithmetic below would report the stale pre-fix findings as
        # measured and drop the real ones (#3498). ``run_verify_pass``
        # already routes such a check to ``UNKNOWN``; this covers a
        # hand-built ``VERIFIED`` outcome.
        verify_reason = _incomplete_reason(verify)
        return _fold_unknown(
            mutation=mutation,
            outcome=VerifyOutcome(
                tool=mutation.name,
                result=verify,
                status=VerifyStatus.UNKNOWN,
                unknown_reason=_join_reasons(mutation_reason, verify_reason),
            ),
        )
    # An ``UNCHANGED`` outcome carries no result: nothing was rewritten, or
    # the tool discovered none of the scope's files, so its pre-fix findings
    # stand as its post-fix findings. Everything that could not answer at all
    # left through ``_fold_unknown`` above. The guard below repeats the shape
    # checks anyway so a hand-built ``VERIFIED`` outcome cannot smuggle a
    # skipped, timed-out or no-files result in as a verdict: a timeout in
    # particular looks like an answer — a multi-root aggregator returns the
    # findings the roots that finished produced — and is not one over the
    # scope.
    answered = check_answered(verify)
    if isinstance(accounting, FixUnmeasured) and not answered:
        # No check answered, so an execution failure still has no residual.
        return mutation
    selected = {file_identity(file) for file in scope.files} if answered else set()
    verified_paths = _verified_paths(
        selected=selected,
        verify=verify if answered else None,
        fallback_cwd=mutation.cwd,
    )
    skipped = (
        unmeasured_pairs(verify.unmeasured_findings, verify.cwd or mutation.cwd)
        if answered and verify is not None
        else set()
    )
    survivors: list[BaseIssue] = []
    for issue in carried:
        path = file_identity(issue.file, mutation.cwd)
        if left_unmeasured(path, issue, skipped=skipped) or not superseded_by_verify(
            path,
            verified_paths=verified_paths,
            project_verify=verify if answered and project_check else None,
        ):
            survivors.append(issue)
    if answered and verify is not None and verify.issues:
        # Only an answered CHECK contributes findings. A partial one — a
        # multi-root aggregator that timed out on one root — carries real
        # findings from the roots that finished, but every pre-fix finding is
        # already being carried above, so appending them would double-count.
        survivors.extend(_verify_findings(mutation, verify, selected))
    # A survivor outlived this run's fix pass, so it is not auto-fixable,
    # unless its fix stage was disabled and nothing tried to fix it.
    survivors = [not_auto_fixable(issue, mutation=mutation) for issue in survivors]

    residual = len(survivors)
    initial = accounting.initial
    if initial is None:
        initial = len(_pre_fix_issues(mutation))
    fixed = max(0, initial - residual)

    previous = accounting.remaining
    if previous is None:
        previous = mutation_outcome.issues_count
    output = mutation.output or ""
    if previous != residual:
        note = VERIFY_NOTE_TEMPLATE.format(residual=residual, previous=previous)
        output = f"{output}\n{note}" if output.strip() else note

    # Retain execution failures even when verification measures zero survivors.
    success = mutation.success and residual == 0
    if verify is not None:
        success = success and answered and verify.outcome.success
    return replace(
        mutation,
        issues=survivors,
        issues_count=residual,
        initial_issues_count=fixed + residual,
        fixed_issues_count=fixed,
        remaining_issues_count=residual,
        residual_unknown=False,
        residual_unknown_reason=None,
        output=output,
        success=success,
        # An answered or failed verify supersedes empty discovery.
        no_files=mutation.no_files and not answered and success,
        inspected_files=(
            verify.inspected_files
            if answered
            and verify is not None
            and isinstance(mutation_outcome.execution, NoFiles)
            else (
                mutation.inspected_files
                if verify is None or verify.inspected_files is True
                else None
            )
        ),
    )


@remembering_real_paths()
def fold_verify_results(
    *,
    mutation_results: list[ToolResult],
    verify_results: Sequence[VerifyOutcome],
    scope: VerifyScope,
) -> None:
    """Replace each list entry with its tool's folded verification result.

    Display rolls up to the tool, so the run keeps exactly one result per
    tool: the mutation result carries the net resolved figure and, after this
    fold, the verify pass's residual. Keeping both rows instead would have made every
    output formatter, SARIF writer and AI summary responsible for a grouping
    rule for no user-visible gain.

    A third-party tool with no ``CHECK`` capability keeps its own numbers.
    The former built-in ``FORMAT``-only tools (prettier, oxfmt, rustfmt and
    shfmt) gained ``CHECK`` in #2607 and therefore use this fold.

    For a project-scoped ``CHECK`` (``partitionable=False``), an answered
    verdict is authoritative over every unit it ran over — the whole project
    unless the result names ``checked_units`` — so the fold supersedes the
    pre-fix findings there, not just the ones on files the scope named. A
    finding the fold keeps outlived the fix pass and is never marked
    auto-fixable (#3366).

    Args:
        mutation_results: Results from the mutation phase; list entries are replaced.
        verify_results: Outcomes from the verify pass.
        scope: The file set the verify pass covered.
    """
    by_name = {outcome.tool: outcome for outcome in verify_results}
    project_checks = frozenset(name for name in by_name if _is_project_check(name))
    for index, mutation in enumerate(mutation_results):
        if isinstance(mutation.outcome.execution, (Skipped, Unavailable, TimedOut)):
            continue
        outcome = by_name.get(mutation.name)
        if outcome is None:
            continue
        mutation_results[index] = _fold_one(
            mutation=mutation,
            outcome=outcome,
            scope=scope,
            project_check=mutation.name in project_checks,
        )
