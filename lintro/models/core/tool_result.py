"""Models for core tool execution results.

This module defines the canonical result object returned by all tools. It
supports both check and fix flows and includes standardized fields to report
fixed vs remaining counts for fix-capable tools.
"""

from __future__ import annotations

import datetime
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from lintro.enums.capability import Cap
from lintro.enums.probe_failure import ProbeFailure
from lintro.models.core.run_facts import RunFacts
from lintro.models.core.tool_outcome import ToolOutcome, outcome_from_result
from lintro.models.core.unit_coverage import UnitCoverage

if TYPE_CHECKING:
    from lintro.parsers.base_issue import BaseIssue

# Decimal places every reported per-tool duration is rounded to: the
# ``--profile`` report and the always-on ``duration_seconds`` JSON field share
# it, so the two never disagree about the same run.
DURATION_PRECISION: int = 2


@dataclass(frozen=True)
class ToolResult:
    """Result of running a tool.

    For check operations:
        - ``issues_count`` represents the number of issues found.

    For fix/format operations:
        - ``initial_issues_count`` is the number of issues detected before fixes
        - ``fixed_issues_count`` is the number of issues the tool auto-fixed
        - ``remaining_issues_count`` is the number of issues still remaining,
          or ``None`` when ``residual_unknown`` says it was never measured
        - ``issues_count`` should mirror ``remaining_issues_count`` for
          backward compatibility in format-mode summaries

    When ``residual_unknown`` is set the tool or run-level verify pass (#1743)
    could not establish complete fix accounting, so there is no count to mirror:
    ``fixed_issues_count`` and ``remaining_issues_count`` are both ``None``
    (enforced below) and ``issues_count`` counts the usable findings carried
    forward in ``issues``. These include pre-fix findings and, for incomplete
    reports, successfully parsed post-fix findings without duplicates. It is
    not a measured residual, and consumers must render "unknown" rather than
    presenting it as one.

    The ``issues`` field can contain parsed issue objects (tool-specific) to
    support unified table formatting.

    Convention: for FIX action, remaining issues occupy the tail of the
    ``issues`` list. Tools append all detected issues in order, so the
    last ``remaining_issues_count`` entries are the ones still unfixed.

    State is frozen and validated at construction, including dataclasses.replace.
    Producers use ``from_outcome`` to derive state fields from frozen variants;
    ``with_outcome`` preserves the rest of an existing envelope. ``outcome`` is
    a computed view, not a stored second source of truth. Collection payloads
    remain shallowly shared, as with other frozen dataclasses; replacing state
    never requires changing an existing result. Legacy inactive constructors default
    unknown inspection to False, and skips normalize success to True as before.
    Explicit inspection claims and contradictory outcomes are rejected.
    """

    name: str = field(default="")
    success: bool = field(default=False)
    output: str | None = field(default=None)
    issues_count: int = field(default=0)
    formatted_output: str | None = field(default=None)
    issues: Sequence[BaseIssue] = field(default_factory=tuple)

    # Optional standardized counts for fix-capable tools
    initial_issues_count: int | None = field(default=None)
    fixed_issues_count: int | None = field(default=None)
    remaining_issues_count: int | None = field(default=None)

    # Pre-fix issues detected before applying fixes (for displaying what was fixed)
    initial_issues: Sequence[BaseIssue] = field(default_factory=tuple)

    # Optional pytest-specific summary data for display
    pytest_summary: dict[str, Any] | None = field(default=None)

    # Tool metadata. Most keys are AI-generated (explanations, fix
    # suggestions), but the field is not AI-specific: osv-scanner stores its
    # suppression classifications here with the AI layer fully disabled.
    # Expected keys (all optional):
    #   "fix_suggestions": list[AIFixSuggestionPayload]  (serialized)
    #   "fixed_count": int
    #   "verified_count": int
    #   "unverified_count": int
    #   "telemetry": dict with api_calls, tokens, cost, latency
    #   "suppressions": list[dict]  (osv-scanner, non-AI)
    # AI keys are built incrementally via helpers in lintro.ai.metadata.
    metadata: dict[str, Any] = field(default_factory=dict)

    # Working directory used during tool execution (for resolving relative
    # issue file paths in AI fix generation)
    cwd: str | None = field(default=None)

    # True when the tool returned early because file discovery matched
    # nothing. Deliberately distinct from ``skipped`` (which requires
    # ``success=True`` and hides the tool from reporting): a no-files result is
    # a successful non-event, but it is not a verdict about any file, so the
    # run-level verify pass (#1743) must not read it as "these files are
    # clean".
    no_files: bool = field(default=False)

    # Skip tracking for tools that didn't execute
    skipped: bool = field(default=False)
    skip_reason: str | None = field(default=None)

    # Probe evidence for the frozen Unavailable outcome; success carries policy.
    unavailable_reason: str | None = field(default=None, kw_only=True)
    # Structured probe cause and timed-out probe duration; unavailable only.
    probe_failure: ProbeFailure | None = field(default=None, kw_only=True)
    probe_seconds: float | None = field(default=None, kw_only=True)

    # Execution-timeout tracking. ``True`` when the tool's subprocess exceeded
    # its deadline and was killed. A timeout is an *execution failure*, not a
    # lint finding: it never contributes to ``issues_count``. Consumers use
    # this flag (surfaced as ``timed_out`` in the JSON report) to tell an
    # infrastructure flake apart from a genuine finding without regex-matching
    # the human-readable ``output`` string.
    timed_out: bool = field(default=False)

    # Parser failures (items that could not be parsed from tool output).
    # Omitted from JSON output unless the tool sets this explicitly.
    parse_failures_count: int | None = field(default=None)

    # Wall-clock seconds the tool took, recorded by the executor around the
    # check/fix call (and around synthetic crash/timeout failure results so
    # they still appear in ``--profile``). ``None`` when the result was not
    # produced by a run (skipped tools, post-checks, or a result built
    # directly in a test).
    duration_seconds: float | None = field(default=None)

    # Set when the tool or run-level verify pass (#1743) could not measure
    # complete fix accounting: a report was incomplete, its ``CHECK`` raised,
    # timed out, was skipped, or the tool could not be resolved.
    # This is a third state beside "clean" and "N remaining": the difference
    # between complete before/after measurements is unavailable, so
    # ``fixed_issues_count`` and ``remaining_issues_count`` are cleared to
    # ``None`` and consumers must render "unknown" rather than a number. The
    # run fails either way, which is enforced below: ``success`` must be
    # False whenever this is set.
    residual_unknown: bool = field(default=False)
    residual_unknown_reason: str | None = field(default=None)

    # Which capability produced this result: ``CHECK`` outside a fix run, and
    # the tool's mutating capability (``FIX``/``FORMAT``) inside one. It keeps
    # that value after the verify pass folds its ``CHECK`` residual into the
    # same row (#1743) — display rolls up to the tool, so the row stays the
    # mutation's and the field names what produced it. ``None`` on results not
    # produced by a capability at all (skipped tools, run-level gates, results
    # built directly in a test).
    capability: Cap | None = field(default=None)

    # Whether the producer actually inspected files. None preserves the unknown
    # state for legacy plugins; neither output text nor success proves inspection.
    # False with no_files=True means empty discovery; False without it means a
    # decline (for example missing configuration), skip, or timeout.
    inspected_files: bool | None = field(default=None)

    # Append new fields after the API-v2 positional prefix through inspected_files.
    # A multi-file check may report real findings alongside a launch/parser
    # failure on another file. Acknowledging the findings cannot hide that error.
    execution_failed: bool = field(default=False)

    # Producer-owned proof that every invocation completed with a recognized
    # lint verdict and its report was fully parsed. Only then can findings
    # explain success=False. Legacy producers default to unknown, so parsed
    # findings alone cannot authorize acknowledgements or baseline pruning.
    findings_complete: bool = field(default=False)

    # Exact canonical files successfully examined by this producer. None is
    # unknown coverage, not the requested scope. Fingerprint pruning requires
    # both this evidence and a complete result (#438, #2609). A completed
    # inspection may have lint findings; failed execution supplies no coverage.
    inspected_paths: frozenset[str] | None = field(default=None)
    # Codes outside that exact coverage, e.g. a separate formatter check whose
    # native file exclusions cannot be enumerated by the lint invocation.
    uninspected_codes: frozenset[str] = field(default_factory=frozenset)

    # None preserves the original reporting schema when baselining is absent.
    baselined_count: int | None = field(default=None)

    # The producer's statement that its findings and pass/fail verdict are
    # sound but part of the input was not analysed (a Semgrep fixpoint timeout,
    # or coverage loss under ``incomplete=warn``, #3613). It sits beside
    # ``inspected_files=None`` and ``findings_complete=False``, which keep
    # baseline writes, prunes and severity deltas refused; only applying
    # existing acknowledgements is allowed.
    partial_coverage: bool = field(default=False, kw_only=True)

    # A producer that knows part of its run timed out while another part
    # failed for a different reason (trufflehog's batches, #2400) names that
    # second failure here. Neither flag implies it: the per-file runner sets
    # ``execution_failed`` next to ``timed_out`` when the timeout is the only
    # failure. Read only when both flags are set.
    failure_besides_timeout: str | None = field(default=None, kw_only=True)

    # Timezone-aware UTC instant the executor started the tool, recorded beside
    # ``duration_seconds`` (the one wall-clock measurement) so a report can say
    # when a run began and how long the whole run's tools spanned. ``None``
    # wherever ``duration_seconds`` is ``None``.
    started_at: datetime.datetime | None = field(default=None, kw_only=True)

    # The units a project-scoped CHECK (``partitionable=False``) actually ran
    # over, when it selected part of its project: clippy's ``-p`` packages,
    # golangci-lint's Go modules. ``None`` means the check covered the whole
    # project, so the verify fold may supersede every pre-fix finding (#3366).
    checked_units: UnitCoverage | None = field(default=None, kw_only=True)

    # ``(absolute path, code)`` pairs this run's check could not measure although
    # it answered for the rest, such as Black's E501 for a file whose group had
    # no Ruff. The verify fold keeps the pre-fix finding for each pair as
    # remaining instead of superseding it; every other file's findings are
    # replaced by this run's own (#3079).
    unmeasured_findings: frozenset[tuple[str, str]] = field(
        default_factory=frozenset,
        kw_only=True,
    )

    # AI rechecks need Ruff's native formatter evidence independently of
    # lint discovery. Paths are absolute and canonical, as for inspected_paths.
    format_inspected_paths: frozenset[str] | None = field(default=None, kw_only=True)

    # Issue classes a fix result's fix pass did not attempt because that stage
    # was disabled, such as Ruff lint findings under ``lint_fix=False``. The
    # verify fold leaves their ``fixable`` flag as the parser set it (#3366).
    fix_skipped_issue_types: frozenset[type[BaseIssue]] = field(
        default_factory=frozenset,
        kw_only=True,
    )

    # What the executor knew about the run besides its verdict: configured
    # timeout, tool version, file count and cache state. Read only by the
    # timing observations; ``None`` on a result no executor produced.
    run_facts: RunFacts | None = field(default=None, kw_only=True)

    @classmethod
    def from_outcome(cls, outcome: ToolOutcome, **payload: Any) -> ToolResult:
        """Construct legacy-compatible fields from explicit producer evidence.

        Args:
            outcome: Validated execution and accounting state.
            **payload: Non-state envelope fields, such as name, issues and metadata.
                TimedOut owns its output; a shared check/timeout branch may also
                supply envelope output, but it must match the timeout payload.

        Returns:
            A frozen, validated result with legacy-compatible fields.

        Raises:
            TypeError: If payload supplies state fields or conflicting timeout text.
        """
        state = outcome.to_legacy_fields()
        conflicts = (payload.keys() & state.keys()) - {"output"}
        if conflicts:
            raise TypeError(
                f"outcome owns state fields: {', '.join(sorted(conflicts))}",
            )
        if (
            "output" in state
            and "output" in payload
            and payload["output"] != state["output"]
        ):
            raise TypeError("timeout output must match the outcome")
        return cls(**(payload | state))

    @property
    def outcome(self) -> ToolOutcome:
        """Adapt the frozen fields to a validated outcome.

        Returns:
            The current execution and accounting state, without inferred counts.
        """
        return outcome_from_result(self)

    @property
    def measured_duration_seconds(self) -> float | None:
        """Wall-clock seconds of a run that actually happened.

        Returns:
            ``duration_seconds`` for a result produced by running the tool
            (including a crash or timeout, which report their elapsed time),
            or ``None`` for a skipped, unavailable or no-files result and for a
            result nobody timed. ``None`` is never a measured zero.
        """
        if self.skipped or self.unavailable or self.no_files:
            return None
        return self.duration_seconds

    @property
    def unavailable(self) -> bool:
        """Whether a probe prevented execution, independent of strict policy.

        Returns:
            True when the result carries unavailable evidence.
        """
        return self.unavailable_reason is not None

    def validate_outcome(self) -> None:
        """Validate the outcome, raising ValueError for contradictory evidence."""
        # Plugin boundaries call this unbound so a duck-typed object's own
        # validator cannot bypass the ToolResult type guard.
        if not isinstance(self, ToolResult):
            raise ValueError("plugin check()/fix() must return ToolResult")
        outcome_from_result(self)

    def with_outcome(self, outcome: ToolOutcome) -> ToolResult:
        """Return a result with state derived from an explicit outcome.

        Args:
            outcome: Frozen execution and accounting state to apply.

        Returns:
            A replacement preserving issues, metadata and other envelope fields.
            As with dataclasses.replace, mutable payloads are shared.
        """
        return replace(self, **outcome.to_legacy_fields())

    def __post_init__(self) -> None:
        """Validate collections, issue counts and execution state.

        Raises:
            TypeError: If a collection field is None.
            ValueError: If issue counts are inconsistent or skip state is invalid.
        """
        # Untyped plugins can violate the annotations at the construction boundary.
        collection_fields: tuple[tuple[str, object], ...] = (
            ("issues", self.issues),
            ("initial_issues", self.initial_issues),
            ("metadata", self.metadata),
        )
        for field_name, value in collection_fields:
            if value is None:
                raise TypeError(f"ToolResult.{field_name} must not be None")

        # Preserve API-v2 constructor defaults only at the construction boundary.
        # False is also the historical default for success, so a skip normalizes
        # it to True. Explicit affirmative inspection is never normalized away.
        if (
            self.no_files
            or self.skipped
            or self.timed_out
            or self.unavailable_reason is not None
        ) and (self.inspected_files is None):
            object.__setattr__(self, "inspected_files", False)
        if self.skipped and self.success is False:
            object.__setattr__(self, "success", True)

        if self.execution_failed and self.success:
            raise ValueError("execution_failed cannot report success")

        if self.skipped and not self.skip_reason:
            raise ValueError(
                "skip_reason is required when skipped=True",
            )

        if self.skip_reason and not self.skipped:
            raise ValueError(
                "skip_reason can only be set when skipped=True",
            )

        if self.residual_unknown and not self.residual_unknown_reason:
            raise ValueError(
                "residual_unknown_reason is required when residual_unknown=True",
            )

        if self.residual_unknown_reason and not self.residual_unknown:
            raise ValueError(
                "residual_unknown_reason can only be set when residual_unknown=True",
            )

        if self.residual_unknown and self.success:
            # The other half of the same contract: an unmeasured residual
            # fails the run. A result that claims success while admitting it
            # never measured anything would exit 0 on a run whose outcome
            # nobody knows.
            raise ValueError(
                "success must be False when residual_unknown=True",
            )

        if self.residual_unknown and (
            self.fixed_issues_count is not None
            or self.remaining_issues_count is not None
        ):
            # "Unknown" beside a hard number is the one rendering this state
            # exists to prevent: the display would print "unknown" in one
            # column and a measurement nobody took in the next. A producer
            # that folds incorrectly fails here rather than downstream.
            raise ValueError(
                "fixed_issues_count and remaining_issues_count must be None "
                "when residual_unknown=True: "
                f"fixed={self.fixed_issues_count}, "
                f"remaining={self.remaining_issues_count}",
            )

        if (
            self.initial_issues_count is not None
            and self.fixed_issues_count is not None
            and self.remaining_issues_count is not None
            and self.initial_issues_count
            != self.fixed_issues_count + self.remaining_issues_count
        ):
            raise ValueError(
                f"Inconsistent issue counts: "
                f"initial={self.initial_issues_count}, "
                f"fixed={self.fixed_issues_count}, "
                f"remaining={self.remaining_issues_count}. "
                f"Expected: initial = fixed + remaining",
            )

        self.validate_outcome()
