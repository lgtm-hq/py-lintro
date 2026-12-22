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
"""

from __future__ import annotations

import subprocess  # nosec B404 - used safely with shell disabled
from dataclasses import dataclass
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
from lintro.parsers.trivy import TrivyIssue, TrivyReport, parse_trivy_report
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.execution_preparation import (
    get_effective_timeout,
    verify_tool_version,
)
from lintro.plugins.protocol import RUN, ToolDefinition
from lintro.plugins.registry import register_tool
from lintro.tools.core.incomplete_run import (
    incomplete_run_result,
    malformed_report_reason,
    tool_message_excerpt,
)
from lintro.tools.core.option_validators import validate_positive_int
from lintro.tools.trivy.database import DB_MISSING_HELP, is_db_error
from lintro.tools.trivy.suppressions import suppression_rows
from lintro.tools.trivy.workspace import (
    ScanScopeError,
    find_config,
    find_run_dir,
    resolve_ignorefile,
    resolve_scan_roots,
)
from lintro.utils.option_paths import option_safe_path
from lintro.utils.path_filtering import resolve_exclude_anchors, should_exclude_path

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

    def _build_command(self, *, scan_root: Path, run_dir: Path) -> list[str]:
        """Build the ``trivy fs`` command.

        ``trivy.yaml`` and ``.trivyignore`` are read by Trivy from its working
        directory. Only ``.trivy.yaml``, which Trivy does not look for, is
        passed with ``--config``.

        Args:
            scan_root: Directory to scan.
            run_dir: Trivy's working directory.

        Returns:
            Command list.
        """
        cmd = [*self._get_executable_command("trivy"), "fs", *_SCAN_FLAGS]
        config = find_config(run_dir)
        if config is not None and config.name != "trivy.yaml":
            cmd.extend(["--config", option_safe_path(str(config))])
        cmd.append(option_safe_path(str(scan_root)))
        return cmd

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
        scan_root: Path,
        anchors: tuple[str, ...],
    ) -> bool:
        """Return whether lintro's exclusion set covers a reported target.

        Args:
            target: Target as Trivy reported it, relative to the scan root.
            scan_root: Directory Trivy scanned.
            anchors: Directories the exclusion patterns are relative to.

        Returns:
            True when the target lies under an excluded path.
        """
        patterns = [p.strip() for p in self.exclude_patterns if p and p.strip()]
        if not patterns or not target:
            return False
        return should_exclude_path(
            path=str(scan_root / target),
            exclude_patterns=patterns,
            anchors=anchors,
        )

    @staticmethod
    def _display_path(scan_root: Path, target: str) -> str:
        """Return a target as a path relative to the current directory.

        Args:
            scan_root: Directory Trivy scanned.
            target: Target relative to the scan root.

        Returns:
            The relative path, or the absolute one outside the current
            directory.
        """
        absolute = scan_root / target
        try:
            return str(absolute.relative_to(Path.cwd()))
        except ValueError:
            return str(absolute)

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
            ToolResult with the findings, or an incomplete run when Trivy
            produced no complete verdict.
        """
        if not paths:
            return ToolResult.from_outcome(
                ToolOutcome(execution=NoFiles()),
                name=self.definition.name,
                output="No paths to check.",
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
        try:
            scan_roots = self._resolve_scan_roots(paths)
        except ScanScopeError as exc:
            return incomplete_run_result(
                name=self.definition.name,
                reason=str(exc),
                parse_failures=None,
            )
        anchors = resolve_exclude_anchors(paths)
        issues: list[TrivyIssue] = []
        rows: list[dict[str, str]] = []
        for scan_root in scan_roots:
            scanned = self._scan(scan_root, timeout=timeout, anchors=anchors)
            if isinstance(scanned, ToolResult):
                return scanned
            issues.extend(scanned[0])
            rows.extend(scanned[1])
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
            metadata={"suppressions": rows} if rows else {},
            parse_failures_count=0,
        )

    def _scan(
        self,
        scan_root: Path,
        *,
        timeout: float,
        anchors: tuple[str, ...],
    ) -> ToolResult | tuple[list[TrivyIssue], list[dict[str, str]]]:
        """Run ``trivy fs`` on one directory.

        Args:
            scan_root: Real directory to scan.
            timeout: Seconds before Trivy is stopped.
            anchors: Directories lintro's exclusion patterns are relative to.

        Returns:
            The findings and suppression rows of a complete scan, or the
            result to return when the scan produced no complete verdict.
        """
        run_dir = find_run_dir(scan_root)
        cmd = self._build_command(scan_root=scan_root, run_dir=run_dir)
        logger.debug(f"[trivy] Running: {' '.join(cmd)} (cwd={run_dir})")
        try:
            proc = self._run_subprocess_result(
                cmd,
                timeout=timeout,
                cwd=str(run_dir),
            )
        except subprocess.TimeoutExpired:
            return ToolResult.from_outcome(
                ToolOutcome(execution=TimedOut(f"Trivy timed out after {timeout}s")),
                name=self.definition.name,
            )

        report = parse_trivy_report(proc.stdout)
        gap = self._gap_result(proc=proc, report=report)
        if gap is not None:
            return gap
        assert report is not None  # nosec B101 - _gap_result returns for None

        issues: list[TrivyIssue] = []
        for issue in report.issues:
            if self._excluded(issue.target, scan_root=scan_root, anchors=anchors):
                continue
            issue.file = self._display_path(scan_root, issue.target)
            issue.doc_url = issue.primary_url or (self.doc_url(issue.rule_id) or "")
            issues.append(issue)
        suppressed = [
            s
            for s in report.suppressed
            if not self._excluded(s.target, scan_root=scan_root, anchors=anchors)
        ]
        rows = suppression_rows(
            suppressed=suppressed,
            ignorefile=resolve_ignorefile(run_dir, find_config(run_dir)),
        )
        return issues, rows

    def _gap_result(
        self,
        *,
        proc: SubprocessResult,
        report: TrivyReport | None,
    ) -> ToolResult | None:
        """Build the result for a run that did not finish a complete scan.

        Args:
            proc: The finished Trivy process.
            report: The parsed report, or None when stdout held none.

        Returns:
            An incomplete run result, or None when the report is a verdict.
        """
        stderr = proc.stderr or ("" if (proc.stdout or "").strip() else proc.output)
        code = proc.returncode
        if report is None:
            if is_db_error(stderr):
                reason = DB_MISSING_HELP
            else:
                reason = f"Trivy printed no report (exit code {code})."
            return incomplete_run_result(
                name=self.definition.name,
                reason=f"{reason} Trivy said: {tool_message_excerpt(stderr)}",
                parse_failures=None,
            )
        if report.malformed:
            return incomplete_run_result(
                name=self.definition.name,
                reason=malformed_report_reason("Trivy", report.malformed),
                issues=report.issues,
                parse_failures=report.malformed,
            )
        # A non-zero exit beside findings is the user's own ``exit-code``
        # setting; beside none, nothing explains it.
        if code != 0 and not report.issues:
            return incomplete_run_result(
                name=self.definition.name,
                reason=(
                    f"Trivy exited with an error (exit code {code}) and reported "
                    f"no finding. Trivy said: {tool_message_excerpt(stderr)}"
                ),
                parse_failures=0,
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
