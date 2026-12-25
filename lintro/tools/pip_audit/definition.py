"""pip-audit tool definition.

pip-audit is the Python Packaging Authority (PyPA) tool for scanning Python
dependencies for packages with known vulnerabilities. It queries the PyPI
Advisory Database and OSV, complementing bandit (which scans source code) by
scanning the dependency surface instead.
"""

from __future__ import annotations

import re
import subprocess  # nosec B404 - used safely with shell disabled
import tempfile
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from lintro._tool_versions import get_min_version
from lintro.config.config_loader import get_config
from lintro.enums.capability import Cap
from lintro.enums.doc_url_template import DocUrlTemplate
from lintro.enums.tool_name import ToolName
from lintro.enums.tool_type import ToolType
from lintro.models.core.claim import Claim
from lintro.models.core.tool_outcome import Checked, TimedOut, ToolOutcome
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.pip_audit.pip_audit_issue import PipAuditIssue
from lintro.parsers.pip_audit.pip_audit_parser import (
    extract_pip_audit_payload,
    parse_pip_audit_output,
)
from lintro.plugins import execution_preparation
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.protocol import RUN, ToolDefinition, no_native_home
from lintro.plugins.registry import register_tool

# Constants for pip-audit configuration
PIP_AUDIT_DEFAULT_TIMEOUT: int = 120  # Network operations can be slow
PIP_AUDIT_FILE_PATTERNS: list[str] = [
    "requirements*.txt",
    "pyproject.toml",
    "setup.py",
]
PIP_AUDIT_REQUIREMENTS_GLOB: str = "requirements*.txt"
PIP_AUDIT_PROJECT_FILES: frozenset[str] = frozenset({"pyproject.toml", "setup.py"})
# Directory name for the pip-tools-style ``requirements/base.txt`` layout.
PIP_AUDIT_REQUIREMENTS_DIR: str = "requirements"
# Vendored/generated trees never carry first-party requirements; skip them
# when walking for the ``requirements/`` directory layout (mirrors project
# detection in lintro.utils.project_detection).
_VENDOR_SKIP_DIRS: frozenset[str] = frozenset(
    {"node_modules", ".venv", "venv", "vendor", ".git", "__pycache__"},
)


def _collect_requirements_dir_files(paths: list[str]) -> list[str]:
    """Find ``requirements/<name>.txt`` files under the given input paths.

    lintro's shared file discovery matches basenames only, so the common
    pip-tools ``requirements/base.txt`` layout (filename ``base.txt``) is not
    picked up by the ``requirements*.txt`` glob — even when passed explicitly.
    This walks the input paths for ``*.txt`` files whose parent directory is
    named ``requirements`` so that layout is still audited, keeping the tool
    consistent with project detection (which already recognizes it).

    Args:
        paths: Original input paths (files or directories).

    Returns:
        Sorted, de-duplicated absolute paths to requirements-directory files.
    """
    found: set[str] = set()
    for raw in paths:
        candidate = Path(raw)
        if candidate.is_file():
            if (
                candidate.suffix == ".txt"
                and candidate.parent.name == PIP_AUDIT_REQUIREMENTS_DIR
            ):
                found.add(str(candidate.resolve()))
            continue
        if not candidate.is_dir():
            continue
        for nested in candidate.rglob("*.txt"):
            if nested.parent.name != PIP_AUDIT_REQUIREMENTS_DIR:
                continue
            if _VENDOR_SKIP_DIRS.intersection(nested.parts):
                continue
            found.add(str(nested.resolve()))
    return sorted(found)


#: An advisory id as pip-audit reports one: ``CVE-2026-59951``,
#: ``GHSA-84m7-p3x7-pcfv``, ``PYSEC-2019-217``.
_VULN_ID_RE = re.compile(r"^[A-Z]+-[A-Za-z0-9-]+$")


def _normalize_ignored_ids(value: object) -> list[str]:
    """Return the advisory ids an ``ignore_vulns`` option names.

    Args:
        value: A list of ids, or one string of ids separated by ``|``
            (``--tool-options`` splits on commas, so a list travels with
            pipes), or ``None`` for none.

    Returns:
        The ids, deduplicated in first-seen order.

    Raises:
        ValueError: If an entry is not an advisory id.
    """
    if value is None:
        return []
    if isinstance(value, str):
        raw: list[object] = list(value.split("|"))
    elif isinstance(value, (list, tuple)):
        raw = list(value)
    else:
        msg = f"ignore_vulns must be a list of advisory ids, not {value!r}"
        raise ValueError(msg)
    ids: dict[str, None] = {}
    for entry in raw:
        if not isinstance(entry, str) or not _VULN_ID_RE.fullmatch(entry.strip()):
            msg = f"ignore_vulns entry {entry!r} is not an advisory id"
            raise ValueError(msg)
        ids.setdefault(entry.strip(), None)
    return list(ids)


def _build_targets(files: list[str]) -> list[list[str]]:
    """Group discovered files into pip-audit invocation targets.

    Requirements files are audited via ``-r <file>``; project manifests
    (``pyproject.toml``/``setup.py``) are audited by passing their containing
    directory as pip-audit's positional ``project_path``. Project directories
    are de-duplicated so a project is audited once even when both files exist.

    Args:
        files: Discovered files matching the tool's patterns.

    Returns:
        List of argument groups, one per pip-audit invocation.
    """
    requirement_targets: list[list[str]] = []
    project_dirs: list[str] = []
    for raw in files:
        path = Path(raw)
        if fnmatch(path.name, PIP_AUDIT_REQUIREMENTS_GLOB):
            # Resolve to an absolute path so the ``-r`` argument stays valid
            # regardless of the cwd pip-audit runs from. A relative target such
            # as ``sub/requirements.txt`` would otherwise be re-resolved against
            # the file's own parent directory and silently point nowhere.
            requirement_targets.append(["-r", str(path.resolve())])
        elif path.name in PIP_AUDIT_PROJECT_FILES:
            resolved = path.resolve()
            # A ``setup.py`` inside an importable package (its directory has
            # an ``__init__.py``) is a source module coincidentally named
            # ``setup.py``, not a packaging manifest. pip-audit rejects such a
            # directory with "couldn't find a supported project file", so skip
            # it. A ``pyproject.toml`` is always a real manifest and is never
            # skipped.
            if (
                resolved.name == "setup.py"
                and (resolved.parent / "__init__.py").exists()
            ):
                continue
            project_dir = str(resolved.parent)
            if project_dir not in project_dirs:
                project_dirs.append(project_dir)

    return requirement_targets + [[project_dir] for project_dir in project_dirs]


def _normalize_no_resolve_files(value: object) -> list[str]:
    """Return the requirements files a ``no_resolve_files`` option names.

    Args:
        value: A list of paths relative to the project root, or one string of
            paths separated by ``|``, or ``None`` for none.

    Returns:
        The paths, deduplicated in first-seen order.

    Raises:
        ValueError: If the value is not a list or string of non-empty paths.
    """
    if value is None:
        return []
    raw = value.split("|") if isinstance(value, str) else value
    if not isinstance(raw, (list, tuple)) or not all(
        isinstance(entry, str) and entry.strip() for entry in raw
    ):
        msg = f"no_resolve_files must be a list of file paths, not {value!r}"
        raise ValueError(msg)
    entries = list(dict.fromkeys(entry.strip() for entry in raw))
    for entry in entries:
        if Path(entry).anchor or ".." in Path(entry).parts:
            msg = f"no_resolve_files entry {entry!r} must stay inside the project"
            raise ValueError(msg)
    return entries


#: A line break other than LF or CRLF. pip splits lines on LF only when it looks
#: for a coding declaration, so these would make the two readings disagree.
_OTHER_BREAK_RE = re.compile(r"\r(?!\n)|[\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")

#: A PEP 263 declaration, which pip honours and which would let it read the file
#: differently from how it is parsed here.
_CODING_COOKIE_RE = re.compile(r"coding[:=]\s*[-\w.]+")

_HASH = r"--hash=sha(?:256|384|512):[0-9a-f]+"
#: ``name==version``, optionally with its hashes, at the start of a line.
_PIN_LINE_RE = re.compile(
    r"([A-Za-z0-9][A-Za-z0-9._-]*(?:\[[A-Za-z0-9._,-]+\])?"
    r"==[A-Za-z0-9][A-Za-z0-9._+!-]*)"
    rf"((?: {_HASH})*)(?: \\)?",
)
#: An indented continuation line holding only hashes.
_HASH_LINE_RE = re.compile(rf"[ \t]+({_HASH}(?: {_HASH})*)(?: \\)?")


def _read_pins(requirements: Path) -> tuple[list[str], str | None]:
    """Parse a hashed lock, accepting only what is understood completely.

    Without pip, pip-audit silently drops lines it does not follow and splits
    files differently from installers, so it is never given the original file.
    Anything but full-line comments, ``name==version`` pins and their hashes
    is refused.

    Args:
        requirements: The lock to be audited without resolution.

    Returns:
        One ``name==version --hash=...`` line per pin, and the first thing that
        was not understood (or None).
    """
    try:
        # Bytes, so that no newline is translated before it is checked.
        content = requirements.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        return [], str(error)
    other_break = _OTHER_BREAK_RE.search(content)
    if other_break:
        return [], f"the line break {other_break[0]!r}"
    lines = content.split("\n")
    pins: list[list[str]] = []
    continuing = False
    for line in (line.rstrip() for line in lines):
        text = line.strip()
        if text.startswith("#"):
            declares_coding = _CODING_COOKIE_RE.search(text)
            if continuing or declares_coding or text.endswith("\\"):
                return [], line
            continue
        if continuing:
            match = _HASH_LINE_RE.fullmatch(line)
            if match is None:
                return [], line
            pins[-1].extend(match[1].split())
        elif text:
            match = _PIN_LINE_RE.fullmatch(line)
            if match is None:
                return [], line
            pins.append([match[1], *match[2].split()])
        continuing = line.endswith("\\")
    unhashed = next((pin[0] for pin in pins if len(pin) == 1), None)
    if continuing or unhashed or not pins:
        return [], unhashed or "an empty or truncated file"
    return [" ".join(pin) for pin in pins], None


def _plan_audits(
    targets: list[list[str]],
    no_resolve: set[Path],
    scratch: Path,
) -> tuple[list[tuple[list[str], list[str]]], list[str]]:
    """Decide how each target is audited.

    Args:
        targets: Argument groups from :func:`_build_targets`.
        no_resolve: Locks configured to be audited without pip.
        scratch: Directory for the parsed copies of those locks.

    Returns:
        ``(target, pip-audit arguments)`` for every target to run, and why each
        of the others must not be audited.
    """
    audits: list[tuple[list[str], list[str]]] = []
    refusals: list[str] = []
    for index, target in enumerate(targets):
        source = Path(_target_source(target))
        if target[:1] != ["-r"] or source not in no_resolve:
            audits.append((target, target))
            continue
        pins, offending = _read_pins(source)
        if offending is None:
            copy = scratch / f"lock-{index}.txt"
            copy.write_text("\n".join(pins) + "\n", encoding="utf-8")
            audits.append((target, ["--disable-pip", "-r", str(copy)]))
        else:
            refusals.append(
                f"pip-audit did not audit {source}: a no_resolve_files lock may "
                f"hold only comments and hashed name==version pins, not "
                f"{offending.strip()!r}",
            )
    return audits, refusals


def _target_source(target: list[str]) -> str:
    """Return the display source for an audit target.

    Args:
        target: A single pip-audit argument group from :func:`_build_targets`.

    Returns:
        The requirements file path or project directory shown for each issue.
    """
    return target[1] if target[:1] == ["-r"] else target[0]


@register_tool
@dataclass
class PipAuditPlugin(BaseToolPlugin):
    """pip-audit plugin for Lintro.

    Provides security vulnerability scanning for Python dependencies using
    pip-audit to check against the PyPI Advisory Database and OSV.
    """

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition.

        Returns:
            ToolDefinition with pip-audit configuration.
        """
        return ToolDefinition(
            name="pip_audit",
            description="Security vulnerability scanner for Python dependencies",
            can_fix=False,
            tool_type=ToolType.SECURITY,
            file_patterns=PIP_AUDIT_FILE_PATTERNS,
            claims=[
                Claim(
                    patterns=PIP_AUDIT_FILE_PATTERNS,
                    capabilities={Cap.CHECK},
                ),
            ],
            reads_tree=True,
            partitionable=False,
            # The verdict follows the PyPI advisory data, not only the requirements.
            incremental_cacheable=False,
            native_configs=[],  # pip-audit has no native config file
            version_command=["pip-audit", "--version"],
            min_version=get_min_version(ToolName.PIP_AUDIT),
            default_options={
                "timeout": PIP_AUDIT_DEFAULT_TIMEOUT,
            },
            default_timeout=PIP_AUDIT_DEFAULT_TIMEOUT,
            option_kinds={
                "timeout": RUN,
                "ignore_vulns": no_native_home("pip-audit has no config file"),
                "no_resolve_files": no_native_home("pip-audit has no config file"),
            },
        )

    def set_options(self, **kwargs: Any) -> None:
        """Set tool-specific options.

        Args:
            **kwargs: Options to set: ``timeout``, and ``ignore_vulns``, the
                advisory ids pip-audit is told to ignore (``--ignore-vuln``),
                as a list or a ``|``-separated string from ``--tool-options``.
                Pair every entry with a time-boxed ``[[IgnoredVulns]]`` row in
                ``.osv-scanner.toml`` that names the same id, so the two
                scanners agree and the ignore cannot outlive its reason.
                ``no_resolve_files`` names hashed locks, relative to the
                config file's directory, that pip cannot resolve. Their pins
                are audited without resolution (``--disable-pip``), so pip-audit
                cannot see a missing transitive pin: list only a lock whose
                completeness something else checks.

        Raises:
            ValueError: If timeout is negative or not a number, or an ignored
                id is not an advisory id, or ``no_resolve_files`` is not a list
                of paths.
        """
        if "timeout" in kwargs:
            timeout = kwargs["timeout"]
            if timeout is not None:
                if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
                    raise ValueError("timeout must be a number")
                if timeout < 0:
                    raise ValueError("timeout must be non-negative")
        if "ignore_vulns" in kwargs:
            kwargs["ignore_vulns"] = _normalize_ignored_ids(kwargs["ignore_vulns"])
        if "no_resolve_files" in kwargs:
            kwargs["no_resolve_files"] = _normalize_no_resolve_files(
                kwargs["no_resolve_files"],
            )
        super().set_options(**kwargs)

    def _build_command(self) -> list[str]:
        """Build the base pip-audit command.

        Returns:
            Command prefix for running pip-audit with JSON output. Per-target
            arguments (``-r <file>`` or a project path) are appended by
            :meth:`check`. ``--strict`` makes pip-audit exit non-zero when
            dependency collection is incomplete (e.g. editable or unresolvable
            requirements it would otherwise skip), so an un-audited dependency
            fails the scan instead of passing as clean.
        """
        command = [
            "pip-audit",
            "--strict",
            "--format",
            "json",
            "--progress-spinner",
            "off",
        ]
        ignored = self.options.get("ignore_vulns")
        if isinstance(ignored, list):
            for vuln_id in ignored:
                command += ["--ignore-vuln", str(vuln_id)]
        return command

    def doc_url(self, code: str) -> str | None:
        """Return the OSV advisory URL for the given vulnerability ID.

        pip-audit's advisory IDs (PYSEC/GHSA/CVE) are all resolvable on
        osv.dev.

        Args:
            code: Vulnerability ID (e.g. "PYSEC-2019-217").

        Returns:
            URL to the OSV vulnerability page, or None if code is empty.
        """
        if not code:
            return None
        return DocUrlTemplate.OSV.format(code=code)

    def _effective_timeout(self, options: dict[str, object]) -> float:
        """Resolve the per-invocation timeout from options and defaults.

        Used on the requirements-directory fast path, where the shared
        execution context is skipped (no basename-matched files) and therefore
        carries no computed timeout.

        Args:
            options: Runtime options passed to :meth:`check`.

        Returns:
            Timeout in seconds.
        """
        merged = dict(self.options)
        merged.update(options)
        return execution_preparation.get_effective_timeout(
            timeout=None,
            options=merged,
            default_timeout=PIP_AUDIT_DEFAULT_TIMEOUT,
        )

    def _no_resolve_paths(self) -> set[Path]:
        """Return the ``no_resolve_files`` entries as absolute paths.

        Returns:
            Each configured path under the loaded config file's directory, not
            following symlinks, so only the named file itself can match. Empty
            when no config file was loaded.
        """
        configured = self.options.get("no_resolve_files")
        config_path = get_config().config_path
        if not isinstance(configured, list) or not config_path:
            return set()
        root = Path(config_path).resolve().parent
        return {root / str(entry) for entry in configured}

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Check Python dependencies for security vulnerabilities.

        Args:
            paths: List of paths to check.
            options: Additional options for the check.

        Returns:
            ToolResult with security scan results.
        """
        ctx = self.prepare(paths, options)
        # Requirements files in a ``requirements/`` directory (e.g.
        # ``requirements/base.txt``) are not matched by lintro's basename-only
        # discovery, so collect them separately and audit them via ``-r``.
        extra_req_files = _collect_requirements_dir_files(paths)

        if isinstance(ctx, ToolResult):
            # A version-check failure (tool missing or too old) must short-circuit
            # even when requirements-directory files were found; that skip result
            # is flagged via ``skipped``. A plain "no files" skip is not.
            if not extra_req_files or ctx.skipped:
                return ctx
            # No basename-matched files, but ``requirements/<name>.txt`` files
            # exist: run the version gate ourselves (it was skipped when no files
            # matched), then audit those files.
            version_skip = execution_preparation.verify_tool_version(self.definition)
            if version_skip is not None:
                return version_skip
            framework_files: list[str] = []
            timeout = self._effective_timeout(options)
        else:
            framework_files = ctx.files
            timeout = ctx.timeout

        targets = _build_targets(framework_files)
        # Append requirements-directory files not already covered by framework
        # discovery (a ``requirements/requirements.txt`` matches both paths).
        covered = {target[1] for target in targets if target[:1] == ["-r"]}
        for req_file in extra_req_files:
            resolved = str(Path(req_file).resolve())
            if resolved not in covered:
                targets.append(["-r", resolved])
                covered.add(resolved)

        if not targets:
            # Reached only when discovery *did* match files and
            # ``_build_targets`` declined every one of them — today that is
            # the ``setup.py`` inside an importable package. An empty
            # discovery set never gets here: ``prepare`` returns its own
            # no-files result long before. So this is a declined-after-match,
            # not a matched-nothing, and must not carry ``no_files``: that
            # flag drives the "no files matched" note, which would blame
            # discovery for a decision pip-audit made about real files.
            return ToolResult.from_outcome(
                ToolOutcome(execution=Checked(success=True, inspected_files=False)),
                name=self.definition.name,
                output=(
                    "No auditable requirements or project file among the "
                    "matched paths; skipping pip-audit."
                ),
            )

        base_cmd = self._build_command()
        with tempfile.TemporaryDirectory(prefix="lintro-pip-audit-") as scratch:
            audits, refusals = _plan_audits(
                targets,
                self._no_resolve_paths(),
                Path(scratch),
            )
            issues: list[PipAuditIssue] = []
            output_chunks: list[str] = list(refusals)
            all_success = not refusals
            parse_failures_count = 0
            any_timed_out = False

            for target, arguments in audits:
                source = _target_source(target)
                # Run from the target's own directory: requirements files may
                # reference relative paths (editable installs, -r includes) that
                # must resolve against the file's location, not lintro's cwd.
                source_path = Path(source).resolve()
                target_cwd = str(
                    source_path if source_path.is_dir() else source_path.parent,
                )
                try:
                    proc = self._run_subprocess_result(
                        base_cmd + arguments,
                        timeout=timeout,
                        cwd=target_cwd,
                    )
                except subprocess.TimeoutExpired:
                    # A slow target must not end the scan: record the timeout as a
                    # failure for this target and keep auditing the rest, so a
                    # timeout can never silently skip coverage of later targets.
                    all_success = False
                    any_timed_out = True
                    output_chunks.append(
                        f"pip-audit timed out after {timeout}s for {source}",
                    )
                    continue

                # pip-audit writes its JSON report to stdout; parse stdout only so a
                # stderr warning cannot corrupt parsing (see #1043).
                payload = extract_pip_audit_payload(proc.stdout)
                issues.extend(
                    parse_pip_audit_output(proc.stdout, source=source, data=payload),
                )

                # Fail closed on missing or unparseable output. pip-audit is a
                # security scanner: with --format json a successful run always
                # writes a JSON report, so no payload — whether stdout held
                # garbage or nothing at all — must never be reported as a clean
                # pass (see #1044).
                if payload is None:
                    all_success = False
                    parse_failures_count += 1

                if not proc.success:
                    all_success = False
                if proc.output.strip():
                    output_chunks.append(proc.output.strip())

        # Overall success: every invocation succeeded AND no issues found.
        overall_success = all_success and len(issues) == 0
        combined_output = "\n".join(output_chunks)
        should_show_output = bool(issues) or not all_success

        return ToolResult.from_outcome(
            ToolOutcome(
                execution=(
                    TimedOut(combined_output if should_show_output else None)
                    if any_timed_out
                    else Checked(success=overall_success, inspected_files=True)
                ),
                issues_count=len(issues),
            ),
            name=self.definition.name,
            output=combined_output if should_show_output else None,
            issues=issues,
            parse_failures_count=parse_failures_count,
        )

    def fix(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """pip-audit cannot automatically fix vulnerabilities in lintro.

        Args:
            paths: List of paths (unused).
            options: Additional options (unused).

        Returns:
            ToolResult: Never returns, always raises NotImplementedError.

        Raises:
            NotImplementedError: Always, as lintro does not drive pip-audit's
                experimental ``--fix`` mode.
        """
        raise NotImplementedError(
            "pip-audit cannot automatically fix vulnerabilities via lintro. "
            "Update dependencies manually, e.g. `pip install --upgrade <package>`.",
        )
