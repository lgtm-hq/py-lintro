"""Typos tool definition.

typos is a source-code spell checker written in Rust. It finds and corrects
misspellings in code and documentation with a very low false-positive rate,
understanding programming conventions (identifiers, escape sequences, etc.).
"""

from __future__ import annotations

import fnmatch
import hashlib
import stat
import subprocess  # nosec B404 - used safely with shell disabled
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from lintro._tool_versions import get_min_version
from lintro.enums.capability import Cap
from lintro.enums.tool_name import ToolName
from lintro.enums.tool_type import ToolType
from lintro.models.core.claim import Claim
from lintro.models.core.tool_outcome import (
    Checked,
    FixMeasured,
    FixUnmeasured,
    NoFiles,
    TimedOut,
    ToolOutcome,
)
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.typos.typos_issue import TyposIssue
from lintro.parsers.typos.typos_parser import parse_typos_report
from lintro.plugins.base import BaseToolPlugin, PreparedExecution
from lintro.plugins.protocol import RUN, ToolDefinition
from lintro.plugins.registry import register_tool
from lintro.tools.core.argv_batching import argv_cost, chunk_paths
from lintro.tools.core.option_validators import validate_bool
from lintro.utils.execution.fix_retry import APPLIED_CHANGES_KEY

# Constants for typos configuration
TYPOS_DEFAULT_TIMEOUT: int = 30
# typos inspects text of any kind, so a catch-all pattern is appropriate here.
# Binary files are filtered out by :meth:`TyposPlugin._text_files` before the
# command line is built (typos itself only auto-detects binary content for
# files it discovers, not for paths passed as arguments).
TYPOS_FILE_PATTERNS: list[str] = ["*"]
TYPOS_DEFAULT_FORMAT: str = "json"
TYPOS_CONFIG_FILENAMES: list[str] = ["typos.toml", ".typos.toml", "_typos.toml"]
# typos exits 2 when it reported typos. Any other non-zero is a runtime
# failure (bad config, IO, usage), even if some JSON findings were emitted.
TYPOS_ISSUES_EXIT_CODE: int = 2
# Suffixes that are binary even when the first 8 KiB has no NUL (JPEG, PDF,
# ZIP, …). Discovery uses ``file_patterns=["*"]``, so format would otherwise
# pass these to ``--write-changes``.
BINARY_PATH_SUFFIXES: frozenset[str] = frozenset(
    {
        ".7z",
        ".a",
        ".bin",
        ".bmp",
        ".class",
        ".dll",
        ".dylib",
        ".eot",
        ".exe",
        ".gif",
        ".gz",
        ".ico",
        ".jar",
        ".jpeg",
        ".jpg",
        ".mp3",
        ".mp4",
        ".o",
        ".otf",
        ".pdf",
        ".png",
        ".pyc",
        ".so",
        ".sqlite",
        ".ttf",
        ".wasm",
        ".webm",
        ".webp",
        ".whl",
        ".woff",
        ".woff2",
        ".zip",
    },
)
# Bytes sampled from the head of each file when sniffing for binary content.
BINARY_SNIFF_BYTES: int = 8192
# Prose formats: the only files ``fix`` lets ``--write-changes`` touch unless
# ``fix_code`` is set. typos tokenises every file the same way, so it cannot
# tell a comment from a string literal or a regular expression; in source code
# a "correction" can change what the program does: it completed the stem of a
# ``(?:y|ies)`` alternation in a regex, which then stopped matching (#3581).
# Source-code findings are therefore reported, not written, by default.
TYPOS_PROSE_SUFFIXES: frozenset[str] = frozenset(
    {".adoc", ".asciidoc", ".markdown", ".md", ".rst", ".text", ".txt"},
)
# File names that carry a prose suffix but hold code or package lists, so a
# spelling "fix" there changes behaviour too. Matched against the base name
# without regard to case, like the suffixes: on a case-insensitive volume
# ``cmakelists.TXT`` is the same file as ``CMakeLists.txt``.
TYPOS_NON_PROSE_NAMES: tuple[str, ...] = (
    "CMakeLists.txt",
    "constraints*.txt",
    "requirements*.txt",
)
# Appended when a fix run fails after ``--write-changes`` has already executed:
# files on disk may be fully or partially corrected even though the counts
# below could not be verified.
_AFTER_WRITE_NOTE: str = (
    "Note: typos --write-changes already ran, so files may have been "
    "corrected on disk. The fixed/remaining counts below could not be "
    "verified and are reported conservatively; re-run "
    "`lintro check --tools typos` to confirm."
)


# Explains, in a fix summary, why source-code findings were not written.
_HELD_HINT: str = (
    "typos cannot tell string literals and regular expressions from comments; "
    "set fix_code to write them"
)

# Heads the per-correction listing in a fix run's output.
_APPLIED_HEADER: str = (
    "Corrections written, from the scan taken just before the fix "
    "(line numbers refer to the file before the fix):"
)


@dataclass(frozen=True)
class _BatchOutcome:
    """Merged result of running typos over one or more argv batches.

    Attributes:
        issues: Every typo parsed across all batches, in batch order.
        fatal_outputs: Display output of each batch that failed outright —
            an ``error`` diagnostic, or a non-zero exit with nothing
            parseable. Those are genuine tool failures (bad config, unreadable
            path, failed write) as opposed to typos' normal non-zero "I found
            something" exit, and they must not be swallowed just because a
            sibling batch did report typos.
        output: Combined display output of every batch.
        timed_out: Whether a batch exceeded the timeout. Batching stops there,
            but the findings collected from earlier batches are preserved.
    """

    issues: list[TyposIssue]
    fatal_outputs: list[str]
    output: str
    timed_out: bool = False

    @property
    def failed(self) -> bool:
        """Whether any batch failed outright.

        Returns:
            True when at least one batch failed or timed out.
        """
        return bool(self.fatal_outputs)

    def failure_message(self, default: str) -> str:
        """Compose the message describing the failed batches.

        Args:
            default: Message to use when the failed batches produced no output.

        Returns:
            The combined failure text, or ``default`` when there is none.
        """
        return "\n".join(t for t in self.fatal_outputs if t) or default


@register_tool
@dataclass
class TyposPlugin(BaseToolPlugin):
    """typos spell-checker plugin for Lintro.

    Integrates typos with Lintro to detect (and optionally auto-correct)
    misspellings in source code and documentation.
    """

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition.

        Returns:
            ToolDefinition containing tool metadata.
        """
        return ToolDefinition(
            name="typos",
            description=(
                "Source-code spell checker that finds and corrects typos with a "
                "low false-positive rate"
            ),
            can_fix=True,
            tool_type=ToolType.LINTER,
            file_patterns=TYPOS_FILE_PATTERNS,
            claims=[
                Claim(
                    patterns=TYPOS_FILE_PATTERNS,
                    capabilities={Cap.FIX, Cap.CHECK},
                ),
            ],
            reads_tree=True,
            partitionable=True,
            native_configs=list(TYPOS_CONFIG_FILENAMES),
            version_command=["typos", "--version"],
            min_version=get_min_version(ToolName.TYPOS),
            default_options={
                "timeout": TYPOS_DEFAULT_TIMEOUT,
                "fix_code": False,
            },
            default_timeout=TYPOS_DEFAULT_TIMEOUT,
            option_kinds={
                "timeout": RUN,
                "fix_code": RUN.because(
                    "decides which files lintro fmt rewrites, not what is found",
                ),
            },
        )

    def set_options(self, fix_code: bool | None = None, **kwargs: Any) -> None:
        """Set typos-specific options.

        Args:
            fix_code: When True, ``fix`` also writes corrections in source
                code and other non-prose files, including string literals
                and regular expressions. Off by default (#3581).
            **kwargs: Shared tool options such as ``timeout``.
        """
        validate_bool(fix_code, "fix_code")
        if fix_code is not None:
            kwargs["fix_code"] = fix_code
        super().set_options(**kwargs)

    def _fix_code_enabled(self, options: dict[str, object]) -> bool:
        """Resolve ``fix_code`` from runtime options over configured ones.

        Args:
            options: Runtime options passed to ``fix``.

        Returns:
            True only when ``fix_code`` resolves to the boolean True.

        Raises:
            ValueError: If the runtime value is not a boolean.
        """
        value = options.get("fix_code", self.options.get("fix_code", False))
        if not isinstance(value, bool):
            raise ValueError("fix_code must be a boolean")
        return value

    def _build_command(self, cwd: str | None = None) -> list[str]:
        """Build the base typos command.

        Args:
            cwd: Directory the command will run in, used to resolve the
                executable.

        Returns:
            List of command arguments (without file paths).
        """
        return self._get_executable_command(tool_name="typos", cwd=cwd) + [
            "--format",
            TYPOS_DEFAULT_FORMAT,
            # Lintro always passes an explicit file list, and typos (like
            # ripgrep) skips its ignore rules for paths named on the command
            # line unless this flag is set. Without it a project's
            # ``.typos.toml`` ``extend-exclude`` would be silently ignored.
            "--force-exclude",
        ]

    @staticmethod
    def _text_files(files: list[str], cwd: str | None) -> list[str]:
        """Drop binary files from an explicit file list.

        typos only auto-detects binary content for files it discovers itself;
        paths named on the command line are read as text regardless. Since
        lintro always passes an explicit list, filter here so ``fix`` can never
        rewrite bytes inside an image or other binary asset. Known binary
        suffixes are skipped first; remaining files are dropped when the first
        8 KiB contains a NUL.

        Args:
            files: Candidate paths, relative to ``cwd`` when it is set.
            cwd: Working directory the paths are relative to.

        Returns:
            The subset of ``files`` that look like text.
        """
        base = Path(cwd) if cwd else Path.cwd()
        text_files: list[str] = []
        for rel in files:
            suffix = Path(rel).suffix.lower()
            if suffix in BINARY_PATH_SUFFIXES:
                logger.debug(f"[TyposPlugin] Skipping binary suffix: {rel}")
                continue
            try:
                with (base / rel).open("rb") as handle:
                    chunk = handle.read(BINARY_SNIFF_BYTES)
            except OSError:
                # Unreadable paths are left for typos to report on.
                text_files.append(rel)
                continue
            if b"\x00" in chunk:
                logger.debug(f"[TyposPlugin] Skipping binary file: {rel}")
                continue
            text_files.append(rel)
        return text_files

    def _no_files_result(self, cwd: str | None) -> ToolResult:
        """Build the result used when every candidate file was binary.

        Args:
            cwd: Working directory the run was prepared for.

        Returns:
            A clean, successful ToolResult with nothing to report.
        """
        return ToolResult.from_outcome(
            ToolOutcome(execution=NoFiles()),
            name=self.definition.name,
            output=None,
            issues=[],
            cwd=cwd,
        )

    def _run_batched(
        self,
        files: list[str],
        ctx: PreparedExecution,
        extra_args: list[str] | None = None,
        stop_on_failure: bool = False,
    ) -> _BatchOutcome:
        """Run typos over ARG_MAX-safe batches of ``files`` and merge results.

        typos has a catch-all file pattern, so a large tree would otherwise
        expand into one argv that exceeds the OS ``ARG_MAX`` limit and fails
        with ``E2BIG``.

        Batch failures never discard sibling results: a timeout stops the loop
        but keeps everything parsed so far, and a fatal batch is recorded
        alongside the findings other batches produced.

        Args:
            files: Paths to scan, relative to ``ctx.cwd``.
            ctx: Prepared execution context (cwd and timeout).
            extra_args: Extra flags appended to the base command, e.g.
                ``["--write-changes"]``.
            stop_on_failure: Stop after the first failing batch. Set for the
                mutating ``--write-changes`` pass so a fatal batch does not
                keep rewriting later ones.

        Returns:
            A :class:`_BatchOutcome` carrying the merged issues, the output of
            any batch that failed outright, and the combined display output.
        """
        base_cmd = self._build_command(cwd=ctx.cwd) + list(extra_args or [])
        batches = chunk_paths(files, fixed_arg_bytes=argv_cost(base_cmd))
        logger.debug(
            f"[TyposPlugin] Scanning {len(files)} files in {len(batches)} "
            f"batch(es) (cwd={ctx.cwd})",
        )

        issues: list[TyposIssue] = []
        outputs: list[str] = []
        fatal_outputs: list[str] = []
        timed_out = False
        for batch in batches:
            try:
                proc = self._run_subprocess_result(
                    cmd=base_cmd + batch,
                    timeout=ctx.timeout,
                    cwd=ctx.cwd,
                )
            except subprocess.TimeoutExpired:
                # Stop issuing batches — the run is already over budget — but
                # keep what earlier batches found rather than reporting zero.
                timed_out = True
                fatal_outputs.append(
                    f"typos timed out after {ctx.timeout}s on a batch of "
                    f"{len(batch)} file(s).",
                )
                break
            except OSError as exc:
                # E2BIG on a single over-budget path, or a vanished binary.
                # Convert to a tool failure the way TruffleHog does instead of
                # letting the executor report "Failed to initialize tool".
                fatal_outputs.append(f"typos failed to execute: {exc}")
                break
            # typos writes its JSON report to stdout and diagnostics to stderr;
            # parse stdout only so a stderr warning cannot corrupt the report.
            # parse_typos_report pairs findings with diagnostics so a
            # findings-only parse cannot treat an error stream as clean.
            report = parse_typos_report(output=proc.stdout)
            issues.extend(report.issues)
            if proc.output:
                outputs.append(proc.output)
            # typos exits 0 when clean and 2 when it reports typos. Failures
            # are tracked per batch so a sibling batch that did report typos
            # cannot hide them. Two signals matter, because a single batch can
            # both report a typo for one file and fail on another:
            #   1. explicit ``error`` records on stdout (unreadable file, ...);
            #   2. a non-zero exit with nothing parseable at all (bad config,
            #      a usage error typos only wrote to stderr).
            if report.diagnostics:
                fatal_outputs.extend(report.diagnostics)
            elif not proc.success:
                # Exit 2 is "I found typos". Any other non-zero is a runtime
                # failure (config/IO/usage) even when some JSON findings were
                # also emitted, so fix() must not continue to --write-changes.
                if proc.returncode != TYPOS_ISSUES_EXIT_CODE:
                    fatal_outputs.append(
                        proc.output or f"typos exited {proc.returncode}.",
                    )
                elif not report.issues:
                    fatal_outputs.append(proc.output or "")
            if fatal_outputs and stop_on_failure:
                break
        return _BatchOutcome(
            issues=issues,
            fatal_outputs=fatal_outputs,
            output="\n".join(outputs),
            timed_out=timed_out,
        )

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Check files for typos.

        Args:
            paths: List of file or directory paths to check.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with check results.
        """
        ctx = self.prepare(paths=paths, options=options)
        if isinstance(ctx, ToolResult):
            return ctx

        files = self._text_files(files=list(ctx.rel_files), cwd=ctx.cwd)
        if not files:
            return self._no_files_result(cwd=ctx.cwd)

        outcome = self._run_batched(files=files, ctx=ctx)
        issues = outcome.issues
        if not outcome.timed_out and not outcome.fatal_outputs:
            # Every batch ran; together they were handed ``files`` (#3578).
            handed = set(files)
            self._record_checked(
                path
                for path, rel in zip(ctx.files, ctx.rel_files, strict=True)
                if rel in handed
            )

        # A batch that failed outright (error record, or a non-zero exit with
        # nothing parseable) is a runtime problem. Report it even when another
        # batch produced findings, so the failure is never swallowed — and
        # keep those findings rather than reporting an empty run.
        if outcome.failed:
            return ToolResult.from_outcome(
                ToolOutcome(
                    execution=(
                        TimedOut(outcome.failure_message("typos exited with an error."))
                        if outcome.timed_out
                        else Checked(success=False)
                    ),
                    issues_count=len(issues),
                ),
                name=self.definition.name,
                output=outcome.failure_message("typos exited with an error."),
                issues=issues,
                cwd=ctx.cwd,
            )

        return ToolResult.from_outcome(
            ToolOutcome(
                execution=Checked(success=not issues, inspected_files=True),
                issues_count=len(issues),
            ),
            name=self.definition.name,
            output=outcome.output if issues else None,
            issues=issues,
            cwd=ctx.cwd,
        )

    def fix(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Auto-correct typos with ``typos --write-changes``.

        Only prose files (:func:`is_prose_file`) that are neither symbolic
        links nor multiply linked are written unless ``fix_code`` is set.
        typos cannot tell comments from string literals or regular
        expressions, so findings in source code are reported as remaining and
        their files are left byte-identical (#3581).

        Args:
            paths: List of file or directory paths to fix.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with fix results, satisfying the invariant
            ``initial = fixed + remaining``.
        """
        fix_code = self._fix_code_enabled(options)
        ctx = self.prepare(
            paths=paths,
            options=options,
            no_files_message="No files to fix.",
        )
        if isinstance(ctx, ToolResult):
            return ctx

        files = self._text_files(files=list(ctx.rel_files), cwd=ctx.cwd)
        if not files:
            return self._no_files_result(cwd=ctx.cwd)

        # Detect issues before fixing.
        initial = self._run_batched(files=files, ctx=ctx)
        initial_issues = initial.issues
        initial_count = len(initial_issues)

        # Mirror check(): a batch that failed outright means typos never ran
        # properly there (bad config, unreadable path, timeout). Stop before
        # the mutating --write-changes pass rather than writing on the
        # strength of a partially failed detection — but keep the findings the
        # successful batches did produce.
        if initial.failed:
            return self._error_result(
                message=initial.failure_message("typos exited with an error."),
                initial_issues=initial_issues,
                cwd=ctx.cwd,
                timed_out=initial.timed_out,
                initial_measured=False,
            )

        # Source code is report-only unless ``fix_code`` is set: typos would
        # rewrite string literals and regular expressions as readily as
        # comments (#3581).
        writable = (
            files
            if fix_code
            else [
                f for f in files if is_prose_file(f) and _has_one_name(f, cwd=ctx.cwd)
            ]
        )
        if not writable:
            # Every file is report-only: skip --write-changes entirely, so
            # none of them is ever opened for writing.
            return self._report_only_result(
                initial_issues=initial_issues,
                held=_single_candidate_findings(initial_issues),
                cwd=ctx.cwd,
            )

        # Fingerprint the files the write pass may touch, so the listing
        # below only names files whose bytes actually changed.
        candidates = _single_candidate_findings(initial_issues, within=writable)
        before_write = _file_digests(candidates, cwd=ctx.cwd)

        # Apply corrections in place. A clean ``--write-changes`` run prints
        # nothing and exits 0 (verified against typos 1.49.0), so any error
        # record or non-zero exit without a parseable report is a real write
        # failure. ``stop_on_failure`` keeps a failing batch from rewriting
        # the batches that follow it.
        # ``--no-check-filenames`` keeps the write pass from renaming files:
        # a rename is a structural change a formatter must not make, and the
        # re-check would then look for the old path. File-name typos are
        # still detected by the scans and reported as remaining.
        written = self._run_batched(
            files=writable,
            ctx=ctx,
            extra_args=["--write-changes", "--no-check-filenames"],
            stop_on_failure=True,
        )
        if written.failed:
            return self._error_result(
                message=written.failure_message(
                    "typos --write-changes exited with an error.",
                ),
                initial_issues=initial_issues,
                cwd=ctx.cwd,
                # --write-changes already ran, so files may have been
                # corrected on disk even though the pass did not complete.
                after_write=True,
                timed_out=written.timed_out,
            )

        # Re-check for anything typos could not auto-correct.
        recheck = self._run_batched(files=files, ctx=ctx)
        if recheck.failed:
            return self._error_result(
                message=recheck.failure_message(
                    "typos re-check exited with an error.",
                ),
                initial_issues=initial_issues,
                cwd=ctx.cwd,
                after_write=True,
                timed_out=recheck.timed_out,
            )

        remaining_issues = recheck.issues
        remaining_count = len(remaining_issues)
        held = (
            []
            if fix_code
            else _single_candidate_findings(remaining_issues, outside=writable)
        )
        fixed_count = max(0, initial_count - remaining_count)
        # A re-check can report more issues than the pre-scan (new findings
        # after a rewrite). Grow initial so ToolResult's
        # initial = fixed + remaining invariant cannot crash format.
        if initial_count != fixed_count + remaining_count:
            initial_count = fixed_count + remaining_count

        applied = _applied_corrections(
            candidates=candidates,
            before=before_write,
            after=_file_digests(candidates, cwd=ctx.cwd),
        )
        return ToolResult.from_outcome(
            ToolOutcome(
                execution=Checked(success=remaining_count == 0, inspected_files=True),
                accounting=FixMeasured(
                    initial=initial_count,
                    fixed=fixed_count,
                    remaining=remaining_count,
                ),
                issues_count=remaining_count,
            ),
            name=self.definition.name,
            output=_fix_summary(
                fixed=fixed_count,
                remaining=remaining_count,
                applied=applied,
                held=len(held),
            ),
            # The fix-retry merge carries these across convergence passes,
            # so a later pass that wrote nothing cannot hide them.
            metadata={APPLIED_CHANGES_KEY: applied},
            # Only the surviving typos are reported as issues: unfixed typos
            # appear in both the initial and post-fix reports, so combining
            # the lists would double-count them.
            issues=remaining_issues,
            initial_issues=initial_issues,
            cwd=ctx.cwd,
        )

    def _report_only_result(
        self,
        initial_issues: list[TyposIssue],
        held: list[TyposIssue],
        cwd: str | None,
    ) -> ToolResult:
        """Build the result of a fix run that wrote nothing.

        Used when every file is report-only, so ``--write-changes`` never
        ran. Every finding stays reported as remaining.

        Args:
            initial_issues: Findings from the scan before the (skipped) write.
            held: The findings left unwritten only because their file is
                report-only.
            cwd: Working directory the scan ran in.

        Returns:
            A measured fix result with nothing fixed and every finding remaining.
        """
        count = len(initial_issues)
        return ToolResult.from_outcome(
            ToolOutcome(
                execution=Checked(success=count == 0, inspected_files=True),
                accounting=FixMeasured(initial=count, fixed=0, remaining=count),
                issues_count=count,
            ),
            name=self.definition.name,
            output=_fix_summary(fixed=0, remaining=count, held=len(held)),
            metadata={APPLIED_CHANGES_KEY: []},
            issues=initial_issues,
            initial_issues=initial_issues,
            cwd=cwd,
        )

    def _error_result(
        self,
        message: str,
        initial_issues: list[TyposIssue],
        cwd: str | None,
        after_write: bool = False,
        timed_out: bool = False,
        initial_measured: bool = True,
    ) -> ToolResult:
        """Build the ToolResult for a failed fix pass.

        Args:
            message: Human-readable failure message.
            initial_issues: Issues detected before the failing pass.
            cwd: Working directory the command ran in.
            after_write: True when ``--write-changes`` already ran, so files
                may have been corrected even though the counts say nothing was.
            timed_out: True when the failure was a timeout.
            initial_measured: False when the failing pass was the detection
                itself, so even the pre-fix count is incomplete.

        Returns:
            ToolResult reporting the failure with the detected issues kept and
            the fix counts unknown. A failed pass measured nothing about what
            remains, so it is never a guessed ``fixed=0``, and a non-timeout
            failure is an execution failure a clean convergence retry cannot
            replace (#3401).
        """
        initial_count = len(initial_issues)
        if after_write:
            message = f"{message}\n{_AFTER_WRITE_NOTE}"
        return ToolResult.from_outcome(
            ToolOutcome(
                execution=TimedOut(message) if timed_out else Checked(success=False),
                accounting=FixUnmeasured(
                    "A typos pass failed before what remains was measured.",
                    initial=initial_count if initial_measured else None,
                ),
                issues_count=initial_count,
            ),
            name=self.definition.name,
            output=message,
            issues=initial_issues,
            initial_issues=initial_issues,
            cwd=cwd,
            execution_failed=not timed_out,
        )


def _display_safe(text: str) -> str:
    r"""Escape backslashes and non-printable characters for one display line.

    File names, words and replacements come from the scanned tree, so a
    newline or terminal escape in any of them could forge extra listing
    entries or recolour the console. Each such character is replaced with
    its Python escape (``\\n``, ``\\x1b``, ``\\u202e``), so every entry stays
    on one line. A literal backslash is doubled, so a name containing ``\\``
    followed by ``n`` cannot be confused with one containing a newline.

    Args:
        text: Untrusted text.

    Returns:
        The text with every backslash and non-printable character escaped.
    """
    return "".join(
        "\\\\" if char == "\\" else char if char.isprintable() else repr(char)[1:-1]
        for char in text
    )


def is_prose_file(path: str) -> bool:
    """Tell whether ``fix`` may write typos corrections into ``path`` by default.

    Args:
        path: File path, absolute or relative.

    Returns:
        True for documentation formats (Markdown, reStructuredText, AsciiDoc,
        plain text) other than the known code or package-list names in
        :data:`TYPOS_NON_PROSE_NAMES`; False for everything else, source
        code included. Suffixes and names match regardless of case.
    """
    name = Path(path).name.casefold()
    if Path(name).suffix not in TYPOS_PROSE_SUFFIXES:
        return False
    return not any(
        fnmatch.fnmatchcase(name, pattern.casefold())
        for pattern in TYPOS_NON_PROSE_NAMES
    )


def _has_one_name(path: str, cwd: str | None) -> bool:
    """Tell whether ``path`` is a plain file reachable under this name only.

    A prose file name says nothing about the bytes behind it: ``alias.md``
    can be a symbolic link to ``repro.py``, or a second hard link to it, and
    typos writes through either one (#3581). Such a path is kept out of the
    default write pass, and so is one that cannot be inspected.

    Args:
        path: Candidate path, relative to ``cwd`` when it is set.
        cwd: Working directory the path is relative to.

    Returns:
        True only for a path that is not a symbolic link and has exactly one
        hard link; False for anything else, including an ``lstat`` failure.
    """
    base = Path(cwd) if cwd else Path.cwd()
    try:
        info = (base / path).lstat()
    except OSError:
        return False
    return not stat.S_ISLNK(info.st_mode) and info.st_nlink == 1


def _single_candidate_findings(
    issues: list[TyposIssue],
    within: list[str] | None = None,
    outside: list[str] | None = None,
) -> list[TyposIssue]:
    """Select the findings ``--write-changes`` applies.

    typos auto-applies a finding only when it offers exactly one correction.
    File-name findings (no line number) are excluded because the write pass
    runs with ``--no-check-filenames``.

    Args:
        issues: Findings from a scan.
        within: When given, keep only findings in these files (the files the
            write pass is handed).
        outside: When given, keep only findings outside these files: the
            ones left unwritten because their file is report-only.

    Returns:
        The selected findings, in report order.
    """
    selected = [i for i in issues if len(i.corrections) == 1 and i.line > 0]
    # typos echoes each path as given on the command line; normalising both
    # sides also covers a ``./`` prefix.
    if within is not None:
        keep = {str(Path(f)) for f in within}
        selected = [i for i in selected if str(Path(i.file)) in keep]
    if outside is not None:
        drop = {str(Path(f)) for f in outside}
        selected = [i for i in selected if str(Path(i.file)) not in drop]
    return selected


def _file_digests(issues: list[TyposIssue], cwd: str | None) -> dict[str, str]:
    """Hash every file named by ``issues``.

    Args:
        issues: Findings whose files to hash.
        cwd: Directory the reported paths are relative to.

    Returns:
        SHA-256 hex digest per reported path; an unreadable file maps to an
        empty string.
    """
    base = Path(cwd) if cwd else Path.cwd()
    digests: dict[str, str] = {}
    for path in dict.fromkeys(i.file for i in issues):
        try:
            digests[path] = hashlib.sha256((base / path).read_bytes()).hexdigest()
        except OSError:
            digests[path] = ""
    return digests


def _applied_corrections(
    candidates: list[TyposIssue],
    before: dict[str, str],
    after: dict[str, str],
) -> list[str]:
    """List the corrections a successful ``--write-changes`` pass applied.

    Each entry is a finding from the scan taken immediately before the write
    that the write pass applies, so the list never nets out a correction
    against a typo the rewrite introduced. Entries for a file whose bytes did
    not change are dropped. Line numbers refer to the file before the fix.

    Args:
        candidates: Single-candidate findings from the pre-write scan.
        before: File digests taken before the write pass.
        after: File digests taken after it.

    Returns:
        ``file:line: old -> new`` lines in report order, every field escaped
        by :func:`_display_safe`.
    """
    return [
        f"{_display_safe(issue.file)}:{issue.line}: "
        f"{_display_safe(issue.typo)} -> {_display_safe(issue.corrections[0])}"
        for issue in candidates
        if before.get(issue.file) != after.get(issue.file)
    ]


def _fix_summary(
    fixed: int,
    remaining: int,
    applied: list[str] | None = None,
    held: int = 0,
) -> str:
    """Compose the human-readable summary of a fix run.

    Args:
        fixed: Number of typos typos corrected.
        remaining: Number of typos that survived the fix pass.
        applied: One ``file:line: old -> new`` line per correction written,
            listed under the summary so a spelling rewrite is never silent.
        held: How many of ``remaining`` were left unwritten only because
            their file is source code (``fix_code`` is off).

    Returns:
        The summary line, followed by the applied corrections if any.
    """
    parts: list[str] = []
    if fixed:
        parts.append(f"Fixed {fixed} typo(s)")
    if held:
        parts.append(
            f"{held} typo(s) in source code reported, not written ({_HELD_HINT})",
        )
    unfixable = remaining - held
    if unfixable:
        noun = "" if parts else "typo(s) "
        parts.append(f"{unfixable} {noun}could not be auto-corrected")
    summary = "; ".join(parts) + "." if parts else "No typos found."
    if not applied:
        return summary
    return "\n".join(
        [summary, _APPLIED_HEADER, *(f"  {line}" for line in applied)],
    )
