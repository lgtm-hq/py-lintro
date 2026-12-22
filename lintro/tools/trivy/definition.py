"""Trivy tool definition.

Trivy (Aqua Security) scans a directory for vulnerable dependencies, IaC
misconfigurations, secrets and licenses with one binary. lintro wraps
``trivy fs`` on the working tree only; image, Kubernetes, cloud and SBOM
targets have no working-directory input and stay out of scope.

The plugin is opt-in (``default_enabled=False``): osv-scanner stays the
default lockfile scanner. All scanning policy, which scanners run, severity
thresholds and ignores, stays in Trivy's own ``trivy.yaml`` and
``.trivyignore``; lintro adds no policy flags.

A run without a complete verdict is never a pass: when Trivy cannot load its
vulnerability database (the tools image ships the binary only), prints no
report, or prints one lintro cannot read, the result is an incomplete run.

Several inputs are scanned one directory at a time. Every scan runs; a scan
that fails is named in the result, which is then incomplete, and the findings
of the scans that finished are kept beside it.

Trivy runs as the user would run it: from the directory holding their Trivy
config, with the scan directory as a relative target, so its config and
everything the config references resolve exactly as by hand. That directory
is held open by descriptor and Trivy started inside it (see
:mod:`lintro.tools.trivy.workspace`), so names above it changing during the
run change nothing.
"""

from __future__ import annotations

import os
import subprocess  # nosec B404 - used safely with shell disabled
from collections.abc import Hashable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from loguru import logger

from lintro._tool_versions import get_min_version
from lintro.enums.capability import Cap
from lintro.enums.doc_url_template import DocUrlTemplate
from lintro.enums.tool_name import ToolName
from lintro.enums.tool_type import ToolType
from lintro.models.core.claim import Claim
from lintro.models.core.subprocess_result import SubprocessResult
from lintro.models.core.tool_outcome import Checked, NoFiles, TimedOut, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.trivy import (
    SuppressedFinding,
    SuppressionEntry,
    TrivyIssue,
    TrivyReport,
    parse_suppression_text,
    parse_trivy_report,
)
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.execution_preparation import (
    get_effective_timeout,
    verify_tool_version,
)
from lintro.plugins.protocol import RUN, ToolDefinition
from lintro.plugins.registry import register_tool
from lintro.tools.core.command_builders import _is_compiled_binary
from lintro.tools.core.incomplete_run import (
    incomplete_run_result,
    malformed_report_reason,
    tool_message_excerpt,
)
from lintro.tools.core.option_validators import validate_positive_int
from lintro.tools.trivy.database import DB_MISSING_HELP, is_db_error
from lintro.tools.trivy.suppressions import SuppressionScan, run_suppression_rows
from lintro.tools.trivy.workspace import (
    PinnedRoot,
    PolicyFile,
    ScanRoot,
    ScanScopeError,
    display_path,
    pin_scan_root,
    plan_scan_roots,
    policy_arguments,
    resolve_scan_roots,
    scan_argument,
)
from lintro.utils.fd_exec import (
    LauncherUnavailableError,
    launcher_command,
    passing_fds,
    running_compiled,
)
from lintro.utils.path_filtering import resolve_exclude_anchors, should_exclude_path
from lintro.utils.yaml_loader import safe_load

#: Ignore entries already read in one run, by ignore-file identity. None
#: marks a file lintro would not or could not read.
_PolicyCache = dict[Hashable, tuple[SuppressionEntry, ...] | None]

#: Default timeout. A first run may download the vulnerability database.
TRIVY_DEFAULT_TIMEOUT: int = 300

#: Output flags on every scan. They choose how Trivy reports, never what it
#: reports: JSON on stdout, no progress bar, and suppressed findings listed
#: so lintro can report them with a status instead of dropping them.
_SCAN_FLAGS: tuple[str, ...] = (
    "--format",
    "json",
    "--quiet",
    "--show-suppressed",
)


@dataclass
class _RootScan:
    """What one ``trivy fs`` run of a multi-root check produced.

    Attributes:
        root: The planned root.
        issues: Findings kept, reported under the scanned directory.
        suppressed: Suppressed findings, targets as reported.
        entries: Entries of the ignore file Trivy received, read through the
            held root; None when not read.
        failure: Why the scan has no complete verdict, or None.
        timed_out: Whether Trivy was stopped on its deadline.
        parse_failures: Malformed report records, or None for no report.
    """

    root: ScanRoot
    issues: list[TrivyIssue] = field(default_factory=list)
    suppressed: list[SuppressedFinding] = field(default_factory=list)
    entries: tuple[SuppressionEntry, ...] | None = None
    failure: str | None = None
    timed_out: bool = False
    parse_failures: int | None = 0


@register_tool
@dataclass
class TrivyPlugin(BaseToolPlugin):
    """Trivy filesystem-scan plugin (opt-in).

    Trivy discovers what to scan itself, so ``file_patterns`` is empty and
    :meth:`check` bypasses lintro's file discovery. lintro's exclusion set
    (``.lintro-ignore`` plus ``--exclude``) is applied to the reported
    targets instead.
    """

    def _subprocess_decode_errors(self) -> str | None:
        """Decode Trivy's output with replacement characters.

        Returns:
            ``"replace"``, so stray bytes never hide the text around them.
        """
        return "replace"

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition.

        Returns:
            ToolDefinition containing tool metadata.
        """
        return ToolDefinition(
            name="trivy",
            description=(
                "Aqua Security's scanner for vulnerable dependencies, IaC "
                "misconfigurations, secrets and licenses (opt-in)"
            ),
            can_fix=False,
            tool_type=ToolType.SECURITY | ToolType.INFRASTRUCTURE,
            default_enabled=False,
            file_patterns=[],
            claims=[
                Claim(
                    patterns=[],
                    capabilities={Cap.CHECK},
                ),
            ],
            reads_tree=True,
            partitionable=False,
            # The verdict follows Trivy's databases, not only the files.
            incremental_cacheable=False,
            native_configs=["trivy.yaml", ".trivy.yaml"],
            version_command=["trivy", "--version"],
            min_version=get_min_version(ToolName.TRIVY),
            default_options={"timeout": TRIVY_DEFAULT_TIMEOUT},
            default_timeout=TRIVY_DEFAULT_TIMEOUT,
            option_kinds={"timeout": RUN},
        )

    def set_options(self, **kwargs: Any) -> None:
        """Set tool-specific options.

        Args:
            **kwargs: Options to set; only ``timeout`` is accepted.
        """
        if "timeout" in kwargs:
            validate_positive_int(kwargs["timeout"], "timeout")
        super().set_options(**kwargs)

    def _build_command(self, pinned: PinnedRoot) -> list[str]:
        """Build the ``trivy fs`` command.

        Trivy runs in the held policy root and scans the scan directory by
        its path relative to there, as the user would type it. It reads its
        config and ignore file itself. The target follows ``--`` and keeps a
        leading ``./``, so a directory named like an option (``--help``) is
        still scanned as a path.

        Args:
            pinned: The held root and its policy.

        Returns:
            Command list.
        """
        return [
            *self._get_executable_command("trivy"),
            "fs",
            *_SCAN_FLAGS,
            *policy_arguments(pinned.policy),
            "--",
            scan_argument(pinned.target),
        ]

    def _run_in_held_directory(
        self,
        cmd: list[str],
        *,
        timeout: float,
        fd: int,
    ) -> SubprocessResult:
        """Run Trivy inside the directory ``fd`` holds.

        A launcher process receives ``fd``, enters it with ``fchdir`` and
        becomes Trivy (:mod:`lintro.utils.fd_exec`), so no Python code runs
        between fork and exec in lintro's threaded process, and a timeout
        stops Trivy itself. Everything else is
        :meth:`~lintro.plugins.base.BaseToolPlugin._run_subprocess_result`.

        Args:
            cmd: The Trivy command.
            timeout: Seconds before Trivy is stopped.
            fd: Descriptor of the directory Trivy starts in.

        Returns:
            Trivy's result. :class:`LauncherUnavailableError` from the
            launcher reaches the caller.
        """
        with passing_fds((fd,)):
            return self._run_subprocess_result(
                launcher_command(
                    fd,
                    cmd,
                    compiled=running_compiled() or _is_compiled_binary(),
                ),
                timeout=timeout,
            )

    @staticmethod
    def _resolve_scan_roots(paths: list[str]) -> list[Path]:
        """Resolve the directories to scan from input paths.

        See :func:`~lintro.tools.trivy.workspace.resolve_scan_roots`.

        Args:
            paths: Input file or directory paths.

        Returns:
            The outermost real directories to scan.
        """
        return resolve_scan_roots(paths)

    def _excluded(
        self,
        target: str,
        *,
        root: ScanRoot,
        anchors: tuple[str, ...],
    ) -> bool:
        """Return whether lintro's exclusion set covers a reported target.

        Args:
            target: Target as Trivy reported it, relative to the scan root.
            root: The planned root.
            anchors: Directories the exclusion patterns are relative to.

        Returns:
            True when the target lies under an excluded path.
        """
        patterns = [p.strip() for p in self.exclude_patterns if p and p.strip()]
        if not patterns or not target:
            return False
        return should_exclude_path(
            path=os.path.join(root.real, target),
            exclude_patterns=patterns,
            anchors=anchors,
        )

    def doc_url(self, code: str) -> str | None:
        """Return the Aqua Vulnerability Database page for a finding id.

        Args:
            code: CVE id or misconfiguration check id.

        Returns:
            URL, or None for ids with no such page (secret and license rules,
            vendor-only advisory ids).
        """
        upper = code.upper()
        if upper.startswith("CVE-"):
            return DocUrlTemplate.TRIVY_VULN.format(code=code.lower())
        if upper.startswith("AVD-"):
            return DocUrlTemplate.TRIVY_MISCONFIG.format(code=code[4:].lower())
        if len(upper) > 3 and upper[2] == "-" and upper[:2].isalpha():
            # Check ids such as DS-0001 or KSV-0001 use the same page form.
            return DocUrlTemplate.TRIVY_MISCONFIG.format(code=code.lower())
        return None

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Scan the working tree with ``trivy fs``.

        Args:
            paths: List of file or directory paths to scan.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with the findings, or an incomplete run when any scan
            produced no complete verdict. The findings of the scans that
            finished are kept either way.
        """
        if not paths:
            return ToolResult.from_outcome(
                ToolOutcome(execution=NoFiles()),
                name=self.definition.name,
                output="No paths to check.",
            )
        # Inputs are checked first, so a refused run starts no Trivy process,
        # not even the version probe.
        try:
            roots = plan_scan_roots(paths)
        except ScanScopeError as exc:
            return incomplete_run_result(
                name=self.definition.name,
                reason=str(exc),
                parse_failures=None,
            )
        version_result = verify_tool_version(self.definition)
        if version_result is not None:
            return version_result

        merged = {**self.options, **options}
        timeout = get_effective_timeout(
            timeout=None,
            options=merged,
            default_timeout=self.definition.default_timeout,
        )
        anchors = resolve_exclude_anchors(paths)
        policies: _PolicyCache = {}
        scans = [
            self._scan(root, timeout=timeout, anchors=anchors, policies=policies)
            for root in roots
        ]
        return self._merge(scans)

    def _merge(self, scans: list[_RootScan]) -> ToolResult:
        """Combine the scans of one run into its result.

        Args:
            scans: Every scan of the run, finished or not.

        Returns:
            A complete verdict when every scan finished; otherwise a failed,
            incomplete result naming each failed root and keeping every
            finding collected.
        """
        issues = [issue for scan in scans for issue in scan.issues]
        rows = run_suppression_rows(
            SuppressionScan(
                key=scan.root.ignorefile_key,
                source=scan.root.ignorefile_name,
                # A rejected or failed scan contributes no ignore data.
                entries=scan.entries if scan.failure is None else None,
                suppressed=tuple(scan.suppressed),
                complete=scan.failure is None,
            )
            for scan in scans
        )
        metadata: dict[str, Any] = {"suppressions": rows} if rows else {}
        failed = [scan for scan in scans if scan.failure is not None]
        if not failed:
            return ToolResult.from_outcome(
                ToolOutcome(
                    execution=Checked(success=not issues, inspected_files=True),
                    issues_count=len(issues),
                ),
                name=self.definition.name,
                # Trivy finished and every entry of every report was parsed.
                findings_complete=True,
                output=None,
                issues=issues,
                metadata=metadata,
                parse_failures_count=0,
            )
        reason = " ".join(
            f"Scan of {display_path(scan.root.real, '')}: {scan.failure}"
            for scan in failed
        )
        if len(scans) > 1:
            reason = (
                f"{len(failed)} of {len(scans)} Trivy scans have no complete "
                f"verdict; findings from the scans that finished are kept. {reason}"
            )
        counts = [scan.parse_failures for scan in failed]
        parse_failures = None if None in counts else sum(c or 0 for c in counts)
        if any(scan.timed_out for scan in failed):
            return ToolResult.from_outcome(
                ToolOutcome(execution=TimedOut(reason), issues_count=len(issues)),
                name=self.definition.name,
                findings_complete=False,
                issues=issues,
                metadata=metadata,
                parse_failures_count=parse_failures,
            )
        result = incomplete_run_result(
            name=self.definition.name,
            reason=reason,
            issues=issues,
            parse_failures=parse_failures,
        )
        return replace(result, metadata=metadata) if metadata else result

    def _scan(
        self,
        root: ScanRoot,
        *,
        timeout: float,
        anchors: tuple[str, ...],
        policies: _PolicyCache,
    ) -> _RootScan:
        """Run ``trivy fs`` on one planned directory.

        The root is opened again by descriptor through its policy root,
        every directory down to it checked against its planned identity, and
        both held open while Trivy runs inside the policy root. A root that
        changed since planning is not scanned; one whose target no longer
        leads to it after the run has no verdict. Its ignore entries are
        parsed once per real file in the run.

        Args:
            root: The planned root.
            timeout: Seconds before Trivy is stopped.
            anchors: Directories lintro's exclusion patterns are relative to.
            policies: Ignore entries already read in this run.

        Returns:
            The scan's findings, or the reason it has no complete verdict.
        """
        try:
            with pin_scan_root(root) as pinned:
                entries = self._policy_entries(pinned.policy.ignorefile, policies)
                cmd = self._build_command(pinned)
                logger.debug(
                    f"[trivy] Running: {' '.join(cmd)} (in {pinned.policy.run_dir})",
                )
                proc = self._run_in_held_directory(
                    cmd,
                    timeout=timeout,
                    fd=pinned.policy_fd,
                )
                moved = not pinned.scan_unchanged()
        except ScanScopeError as exc:
            return _RootScan(
                root=root,
                failure=f"{exc}; it was not scanned.",
                parse_failures=None,
            )
        except LauncherUnavailableError as exc:
            return _RootScan(root=root, failure=str(exc), parse_failures=None)
        except subprocess.TimeoutExpired:
            return _RootScan(
                root=root,
                failure=f"Trivy timed out after {timeout}s.",
                timed_out=True,
                parse_failures=None,
            )

        report = parse_trivy_report(proc.stdout)
        scan = _RootScan(root=root, entries=entries)
        if moved:
            return replace(
                scan,
                failure=(
                    f"{root.real} was moved or replaced while Trivy scanned it; "
                    "its findings are not a verdict on it."
                ),
                parse_failures=None,
            )
        if report is not None:
            for issue in report.issues:
                if self._excluded(issue.target, root=root, anchors=anchors):
                    continue
                issue.file = display_path(root.real, issue.target)
                issue.doc_url = issue.primary_url or (self.doc_url(issue.rule_id) or "")
                scan.issues.append(issue)
            scan.suppressed = [
                replace(s, target=display_path(root.real, s.target))
                for s in report.suppressed
                if not self._excluded(s.target, root=root, anchors=anchors)
            ]
        gap = self._gap(proc=proc, report=report)
        if gap is not None:
            scan.failure, scan.parse_failures = gap
        return scan

    @staticmethod
    def _policy_entries(
        policy: PolicyFile,
        policies: _PolicyCache,
    ) -> tuple[SuppressionEntry, ...] | None:
        """Return the entries of an ignore file, parsing it at most once.

        Args:
            policy: The ignore file Trivy receives, read through a held root.
            policies: Ignore entries already read in this run.

        Returns:
            The entries, or None when lintro does not report this file's
            entries (outside the project) or cannot decode it.
        """
        if policy.key not in policies:
            text = policy.text
            policies[policy.key] = (
                None
                if text is None
                else tuple(
                    parse_suppression_text(
                        text,
                        name=policy.path.name,
                        load_yaml=safe_load,
                    ),
                )
            )
        return policies[policy.key]

    def _gap(
        self,
        *,
        proc: SubprocessResult,
        report: TrivyReport | None,
    ) -> tuple[str, int | None] | None:
        """Name why a finished Trivy process gave no complete verdict.

        Args:
            proc: The finished Trivy process.
            report: The parsed report, or None when stdout held none.

        Returns:
            The reason and the parse-failure count (None when no report was
            printed), or None when the report is a verdict.
        """
        stderr = proc.stderr or ("" if (proc.stdout or "").strip() else proc.output)
        code = proc.returncode
        if report is None:
            if is_db_error(stderr):
                reason = DB_MISSING_HELP
            else:
                reason = f"Trivy printed no report (exit code {code})."
            return f"{reason} Trivy said: {tool_message_excerpt(stderr)}", None
        if report.malformed:
            return malformed_report_reason("Trivy", report.malformed), report.malformed
        # A non-zero exit beside findings is the user's own ``exit-code``
        # setting; beside none, nothing explains it.
        if code != 0 and not report.issues:
            return (
                f"Trivy exited with an error (exit code {code}) and reported "
                f"no finding. Trivy said: {tool_message_excerpt(stderr)}",
                0,
            )
        return None

    def fix(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Trivy cannot fix findings, only report them.

        Args:
            paths: List of file or directory paths to fix.
            options: Tool-specific options.

        Returns:
            ToolResult: Never returns, always raises NotImplementedError.

        Raises:
            NotImplementedError: Trivy does not support fixing issues.
        """
        raise NotImplementedError(
            "Trivy cannot automatically fix findings. Upgrade affected "
            "packages, fix the flagged configuration, or rotate the secret.",
        )
