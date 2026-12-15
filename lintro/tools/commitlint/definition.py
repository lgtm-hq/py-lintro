"""Commitlint tool definition.

Commitlint validates commit messages against the Conventional Commits
specification (via a shared config such as ``@commitlint/config-conventional``).

Unlike most lintro tools, commitlint does not operate on files: it inspects
git commit messages. To fit lintro's file-oriented plugin model it mirrors the
git-history-oriented ``gitleaks`` plugin — a broad ``["*"]`` file pattern keeps
shared execution preparation from short-circuiting, and ``check()`` then ignores
the discovered file list and validates the repository's most recent commit
message (``commitlint --last``). This default is deterministic (no ``HEAD~1``
edge case, no network/remote refs) and works in any git repository.

Commitlint requires a config file; when none is present lintro skips the tool as
a non-error rather than failing the run.

With ``commitlint:message_from=stdin`` (#3620) the plugin lints one message
instead: ``lintro chk`` reads its own stdin once
(:mod:`lintro.utils.execution.stdin_message`) and the plugin pipes those bytes,
unchanged, to ``commitlint`` with no ``--last``. That mode discovers no files,
applies no ``--diff`` filter and needs no git repository. It runs only a
commitlint that is installed (project ``node_modules`` or ``PATH``), never a
``bunx``/``npx`` registry runner, and a missing binary, a missing config or a
config that fails to load is an execution failure rather than a skip: a run
that lints nothing must not read as a pass.
"""

from __future__ import annotations

import os
import re
import subprocess  # nosec B404 - used safely with shell disabled
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from lintro._tool_versions import get_min_version
from lintro.enums.commitlint_message_source import (
    MESSAGE_FROM_OPTION,
    STDIN_MESSAGE_OPTION,
    CommitlintMessageSource,
    parse_message_source,
)
from lintro.enums.doc_url_template import DocUrlTemplate
from lintro.enums.tool_name import ToolName
from lintro.enums.tool_type import ToolType
from lintro.models.core.subprocess_result import SubprocessResult
from lintro.models.core.tool_outcome import Checked, Skipped, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.commitlint.commitlint_issue import CommitlintIssue
from lintro.parsers.commitlint.commitlint_parser import parse_commitlint_output
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.protocol import RUN, ToolDefinition
from lintro.plugins.registry import register_tool
from lintro.tools.commitlint.stdin_report import (
    EMPTY_RULES_EXIT,
    StdinReport,
    read_stdin_report,
    report_channel,
)
from lintro.tools.core.batch_runner import batch_timeout_result
from lintro.tools.core.command_builders import find_installed_node_command
from lintro.tools.core.incomplete_run import (
    incomplete_run_result,
    tool_message_excerpt,
)
from lintro.tools.core.option_validators import validate_positive_int
from lintro.tools.core.version_checking import get_install_hints

# Constants for Commitlint configuration
COMMITLINT_DEFAULT_TIMEOUT: int = 30
# Broad pattern so shared execution preparation does not early-return; the
# discovered file list is intentionally ignored (commitlint reads git state).
COMMITLINT_FILE_PATTERNS: list[str] = ["*"]
# Exit code commitlint uses when no config/rules can be resolved.
COMMITLINT_CONFIG_MISSING_EXIT: int = 9
# commitlint's own last-resort message when it finds no rules.
_NO_RULES_MESSAGE: str = "Please add rules"
# The line a crash names its error on. Node.js prints ``Error: Cannot find
# module ...`` or ``SyntaxError: Unexpected token`` after the source location;
# Bun, the runtime in lintro's image, prints a numbered source excerpt and
# then ``error: Cannot find module ...``, ``AggregateError: ...`` or, for a
# config it cannot parse, ``BuildMessage: Expected ...``. Only the
# reason quoted to the user depends on this; the verdict never does.
_NODE_ERROR_LINE: re.Pattern[str] = re.compile(
    r"^(?:[A-Za-z]*Error|error|BuildMessage): \S",
)


def _offline_bun_env() -> dict[str, str]:
    """Return the environment entry that keeps Bun from fetching packages.

    When ``node`` is Bun, a preset the config names but nothing installs is
    fetched from the registry at run time. Stdin mode promises no registry
    access, so the child gets ``--no-install`` beside any Bun options already
    set. Node.js ignores the variable.

    Returns:
        The ``BUN_OPTIONS`` entry for the commitlint child process.
    """
    existing = os.environ.get("BUN_OPTIONS", "").strip()
    if "--no-install" in existing.split():
        return {"BUN_OPTIONS": existing}
    return {"BUN_OPTIONS": f"{existing} --no-install".strip()}


@register_tool
@dataclass
class CommitlintPlugin(BaseToolPlugin):
    """Commit message linter plugin.

    Integrates commitlint with lintro to validate the repository's latest
    commit message against the configured Conventional Commits rules.
    """

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition.

        Returns:
            ToolDefinition containing tool metadata.
        """
        return ToolDefinition(
            name="commitlint",
            description=("Conventional Commits linter for git commit messages"),
            can_fix=False,
            tool_type=ToolType.LINTER,
            file_patterns=COMMITLINT_FILE_PATTERNS,
            claims=[],
            reads_tree=False,
            partitionable=False,
            # It checks the commit message, not the files it is handed.
            incremental_cacheable=False,
            native_configs=[
                "commitlint.config.js",
                "commitlint.config.cjs",
                "commitlint.config.mjs",
                "commitlint.config.ts",
                ".commitlintrc",
                ".commitlintrc.js",
                ".commitlintrc.cjs",
                ".commitlintrc.json",
                ".commitlintrc.yaml",
                ".commitlintrc.yml",
            ],
            version_command=["commitlint", "--version"],
            min_version=get_min_version(ToolName.COMMITLINT),
            default_options={
                "timeout": COMMITLINT_DEFAULT_TIMEOUT,
                MESSAGE_FROM_OPTION: CommitlintMessageSource.LAST.value,
            },
            default_timeout=COMMITLINT_DEFAULT_TIMEOUT,
            option_kinds={
                "timeout": RUN,
                "message_from": RUN.because(
                    "lintro reads stdin before it loads .lintro-config.yaml; "
                    "pass --tool-options commitlint:message_from=stdin",
                    cli_only=True,
                ),
            },
        )

    def set_options(
        self,
        timeout: int | None = None,
        message_from: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Set Commitlint-specific options.

        Args:
            timeout: Timeout in seconds (default: 30).
            message_from: ``last`` (default) lints the latest commit;
                ``stdin`` lints one message piped to ``lintro chk``.
            **kwargs: Other tool options.
        """
        validate_positive_int(timeout, "timeout")

        set_kwargs = dict(kwargs)
        if timeout is not None:
            set_kwargs["timeout"] = timeout
        if message_from is not None:
            set_kwargs[MESSAGE_FROM_OPTION] = parse_message_source(message_from).value

        super().set_options(**set_kwargs)

    def _get_commitlint_command(self, cwd: Path | None = None) -> list[str]:
        """Get the command used to invoke commitlint.

        Delegates to the shared Node.js resolution chain so a project-local
        ``@commitlint/cli`` devDependency wins over a global install, and the
        registry fallback carries a version pin instead of ``@latest`` (#1811).
        The previous local chain had no ``npx`` branch at all, so on an
        npm-only machine a devDependency was unreachable.

        Args:
            cwd: Directory commitlint will run in, when known.

        Returns:
            Command prefix arguments for invoking commitlint.
        """
        return self._get_executable_command(tool_name="commitlint", cwd=cwd)

    def doc_url(self, code: str) -> str | None:
        """Return the commitlint rules documentation URL.

        Commitlint documents all rules on a single page, so the specific rule
        code is not used to build the URL.

        Args:
            code: Commitlint rule name (unused; single doc page).

        Returns:
            URL to the commitlint rules documentation, or None if code is empty.
        """
        if not code:
            return None
        return DocUrlTemplate.COMMITLINT

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Validate the latest commit message with commitlint.

        Args:
            paths: List of file or directory paths (used only to locate the
                git repository / working directory; the file list itself is
                not passed to commitlint).
            options: Runtime options that override defaults.

        Returns:
            ToolResult with check results.
        """
        merged = {**self.options, **options}
        source = parse_message_source(
            merged.get(MESSAGE_FROM_OPTION, CommitlintMessageSource.LAST),
        )
        if source is CommitlintMessageSource.STDIN:
            return self._check_stdin_message(paths, merged)

        # Shared preparation handles version check, path validation, and cwd.
        ctx = self.prepare(paths, options)
        if isinstance(ctx, ToolResult):
            return ctx

        cmd: list[str] = self._get_commitlint_command(
            cwd=Path(ctx.cwd),
        )
        cmd.append("--last")

        logger.debug(
            f"[CommitlintPlugin] Running: {' '.join(cmd)} (cwd={ctx.cwd})",
        )

        try:
            result = self._run_subprocess_result(
                cmd=cmd,
                timeout=ctx.timeout,
                cwd=ctx.cwd,
            )
        except subprocess.TimeoutExpired:
            return batch_timeout_result(
                plugin=self,
                timeout=ctx.timeout,
                cmd=cmd,
            )

        report, issues = _parse_report(result)

        # No commitlint config present: skip as a non-error rather than fail.
        if _config_missing(result, issues):
            skip_message = (
                "Skipping commitlint: no commitlint config found. Add a "
                "commitlint config (e.g. commitlint.config.js extending "
                "@commitlint/config-conventional) to enable commit message "
                "validation."
            )
            logger.debug(f"[CommitlintPlugin] {skip_message}")
            return ToolResult.from_outcome(
                ToolOutcome(execution=Skipped(skip_message)),
                name=self.definition.name,
                output=skip_message,
            )

        # A failed exit with no parsed violation is commitlint failing to run
        # (a broken config, a missing preset), not a verdict on the commit
        # message: the run is incomplete and proves nothing was read (#3352).
        if not result.success and not issues:
            return incomplete_run_result(
                name=self.definition.name,
                reason=(
                    "commitlint exited with an error and reported no violations: "
                    f"{tool_message_excerpt(result.stderr or result.output)}"
                ),
                cwd=ctx.cwd,
            )

        return self._verdict(result=result, report=report, issues=issues)

    def _check_stdin_message(
        self,
        paths: list[str],
        options: dict[str, object],
    ) -> ToolResult:
        """Lint the one message ``lintro chk`` read from its stdin (#3620).

        No file discovery, no ``--diff`` filter and no git repository: the
        message is piped, byte for byte, to an installed commitlint run in the
        directory the paths name, so it finds that project's config.

        Args:
            paths: Scan targets; the first one names the project directory.
            options: The plugin's options merged with the runtime ones.

        Returns:
            The verdict on the message, or an execution failure when
            commitlint, its config or the message is missing.
        """
        self._validate_paths(paths)
        cwd = _project_dir(paths)
        message = options.get(STDIN_MESSAGE_OPTION)
        if not isinstance(message, bytes):
            return self._stdin_failure(
                cwd,
                f"commitlint:{MESSAGE_FROM_OPTION}=stdin received no commit "
                "message; pipe it to `lintro chk`, which reads its own stdin",
            )

        command = find_installed_node_command("commitlint", start=Path(cwd))
        if command is None:
            hint = get_install_hints().get("commitlint", "Install @commitlint/cli.")
            return self._stdin_failure(
                cwd,
                "commitlint is not installed in the project's node_modules or "
                f"on PATH; stdin mode does not fetch it from a registry. {hint}",
            )
        # The gate resolves through the same chain, which with an installed
        # binary stops at node_modules or PATH, so it probes this command.
        gate = self._verify_tool_version(cwd=cwd)
        if gate is not None:
            why = gate.unavailable_reason or gate.skip_reason or gate.output
            return self._stdin_failure(
                cwd,
                f"commitlint cannot run: {why or 'version check failed'}",
            )

        timeout = self._get_effective_timeout()
        with report_channel() as channel:
            cmd = [*command, *channel.args]
            logger.debug(f"[CommitlintPlugin] Running: {cmd[0]} <stdin> (cwd={cwd})")
            try:
                result = self._run_subprocess_result(
                    cmd=cmd,
                    timeout=timeout,
                    cwd=cwd,
                    env={**channel.env, **_offline_bun_env()},
                    input_bytes=message,
                )
            except subprocess.TimeoutExpired:
                return batch_timeout_result(plugin=self, timeout=timeout, cmd=cmd)
        return self._stdin_verdict(
            result=result,
            report=read_stdin_report(result.stdout, channel.token),
            cwd=cwd,
        )

    def _stdin_verdict(
        self,
        *,
        result: SubprocessResult,
        report: StdinReport | None,
        cwd: str,
    ) -> ToolResult:
        """Decide a stdin run from the formatter's report and the exit status.

        commitlint calls the formatter only once it has loaded the config and
        run every rule, so a missing report line means it never linted the
        message. With a report, the exit status must agree with it: 0 with no
        error-level finding, 1 with one, 9 when the config has no rules.
        Warning-level findings are reported but, as in commitlint, do not
        fail the run.

        Args:
            result: The finished commitlint process.
            report: The report read from its stdout, or None.
            cwd: Directory commitlint ran in.

        Returns:
            The verdict, or an execution failure with no verdict.
        """
        if report is None:
            return self._stdin_failure(
                cwd,
                "commitlint config failed to load, or commitlint crashed before "
                f"linting the message: {_node_error_excerpt(result)}",
            )
        if report.rules_missing and result.returncode == EMPTY_RULES_EXIT:
            return self._stdin_failure(
                cwd,
                "commitlint config missing: add one, e.g. commitlint.config.mjs "
                "extending @commitlint/config-conventional (none found for "
                f"{cwd})",
            )
        # A plugin may name its own rule ``empty-rules``; without commitlint's
        # no-rules exit status that is an ordinary finding.
        expected_exit = 1 if report.errors else 0
        if result.returncode != expected_exit:
            return self._stdin_failure(
                cwd,
                f"commitlint exited {result.returncode}, which does not match "
                f"its report ({len(report.errors)} error(s), "
                f"{len(report.warnings)} warning(s))",
            )
        issues = [*report.errors, *report.warnings]
        output = "\n".join(
            f"{'✖' if issue.level == 'error' else '⚠'}   {issue.message} "
            f"[{issue.rule}]"
            for issue in issues
        )
        # Only error-level findings fail the run and count as issues; the
        # warnings ride along as findings at warning severity.
        return ToolResult.from_outcome(
            ToolOutcome(
                execution=Checked(success=not report.errors, inspected_files=True),
                issues_count=len(report.errors),
            ),
            name=self.definition.name,
            output=output or None,
            issues=issues,
        )

    def _stdin_failure(self, cwd: str, reason: str) -> ToolResult:
        """Build the execution failure for a stdin run that linted nothing.

        Args:
            cwd: Directory commitlint ran, or would have run, in.
            reason: Why no verdict exists; it leads the output.

        Returns:
            A failed result with no usable verdict.
        """
        logger.debug(f"[CommitlintPlugin] {reason}")
        return incomplete_run_result(name=self.definition.name, reason=reason, cwd=cwd)

    def _verdict(
        self,
        *,
        result: SubprocessResult,
        report: str,
        issues: list[CommitlintIssue],
    ) -> ToolResult:
        """Build the result of a run that linted its message(s).

        Args:
            result: The finished commitlint process.
            report: The report text the issues were parsed from.
            issues: Violations commitlint reported.

        Returns:
            A passing result, or a failing one carrying the violations.
        """
        issues_count: int = len(issues)
        success_flag: bool = result.success and issues_count == 0

        final_output: str | None = report if report.strip() else None
        if success_flag:
            final_output = None

        # commitlint reads commit messages, not files. A completed run (exit 0,
        # or violations it reported) did read its input, so it reports
        # ``inspected_files=True``; an unknown value here would make every run
        # that includes commitlint ineligible for the severity baseline (#3352).
        return ToolResult.from_outcome(
            ToolOutcome(
                execution=Checked(success=success_flag, inspected_files=True),
                issues_count=issues_count,
            ),
            name=self.definition.name,
            output=final_output,
            issues=issues,
        )

    def fix(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Commitlint cannot fix commit messages, only report violations.

        Args:
            paths: List of file or directory paths to fix.
            options: Runtime options that override defaults.

        Returns:
            ToolResult: Never returns, always raises NotImplementedError.

        Raises:
            NotImplementedError: Commitlint is a linter only and cannot rewrite
                commit messages.
        """
        raise NotImplementedError(
            "Commitlint cannot fix commit messages; amend the commit to match "
            "the Conventional Commits format.",
        )


def _parse_report(result: SubprocessResult) -> tuple[str, list[CommitlintIssue]]:
    """Pick commitlint's report out of a run and parse its violations.

    Args:
        result: The finished commitlint process.

    Returns:
        The report text (stdout, else the combined stream) and its violations.
    """
    report = result.stdout if result.stdout.strip() else (result.output or "")
    return report, parse_commitlint_output(output=report)


def _config_missing(result: SubprocessResult, issues: list[CommitlintIssue]) -> bool:
    """Tell whether commitlint found no config to lint with.

    The "Please add rules" fallback only applies when no violations were
    parsed: the report echoes the commit message under "--- input ---", so a
    message that merely contains the phrase must not mask a real violation.

    Args:
        result: The finished commitlint process.
        issues: Violations parsed from its report.

    Returns:
        True when commitlint exited with its missing-config code or printed
        its no-rules message without any violation.
    """
    return result.returncode == COMMITLINT_CONFIG_MISSING_EXIT or (
        not issues and _NO_RULES_MESSAGE in (result.output or "")
    )


def _project_dir(paths: list[str]) -> str:
    """Return the directory stdin mode runs commitlint in.

    Args:
        paths: Scan targets; the first one names the project, and a file
            names its parent directory.

    Returns:
        The absolute directory, or the working directory with no paths.
    """
    target = Path(paths[0]).resolve() if paths else Path.cwd()
    return str(target if target.is_dir() else target.parent)


def _node_error_excerpt(result: SubprocessResult) -> str:
    """Quote the error a crashed commitlint printed.

    Node.js and Bun both print the failing source first (Bun as a numbered
    excerpt) and the error only after it, so the line naming the error is
    quoted when there is one.

    Args:
        result: The finished commitlint process.

    Returns:
        The error line, or the first lines of the output.
    """
    text = result.stderr or result.output
    for line in (text or "").splitlines():
        if _NODE_ERROR_LINE.match(line.strip()):
            return tool_message_excerpt(line)
    return tool_message_excerpt(text)
