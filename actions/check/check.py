"""Run lintro for the public check action and report its verdict (#3665).

Standard library only. The verdict is lintro's own detailed exit code, with one
extra rule: a pass or findings without a readable report is ``no-verdict``.

``runtime: image`` runs the digest pinned in ``actions/runtime.json`` and never
falls back to anything else. ``mode: format`` runs on a private copy of the
workspace, because lintro and its tools write caches next to the files they
read even with ``--dry-run``. A link that leads out of that copy would take
those writes with it, so such a workspace gets no verdict.
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import stat
import subprocess  # nosec B404 - runs docker or lintro with shell=False
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

if tuple(map(int, platform.python_version_tuple()[:2])) < (3, 10):
    sys.exit("The check action needs Python 3.10 or later at /usr/bin/python3.")

# Appended, so nothing in the action repository can shadow the stdlib.
sys.path.append(str(Path(__file__).resolve().parents[2]))

from actions._lib import event, inputs, provenance, runtime, verdict
from actions.check import comment

__all__ = ["main"]

IMAGE: Final[str] = "ghcr.io/lgtm-hq/py-lintro"
#: Left in RUNNER_TEMP once this job runs lintro; the poster refuses on sight.
EXECUTED: Final[str] = ".lintro-check-executed"
KEY: Final = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_TOOL: Final = re.compile(r"[a-z0-9_][a-z0-9_-]*")
_OPTION: Final = re.compile(r"[a-z0-9_][a-z0-9_-]*:[^=\s]+=[^\r\n]*")
_SHA: Final = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
#: What the comment step reports when lintro may run. Anything else, also
#: nothing at all, stops the job before it touches repository content.
_MAY_RUN: Final = frozenset({"disabled", "no-pull-request", "forbidden"})
_ENV_DROPPED: Final = re.compile(r"(GITHUB|INPUT|LINTRO)_")
_MAX_REPORT_BYTES: Final = 64 * 1024 * 1024
_MAX_FINDINGS: Final = 50
_MAX_TOOLS: Final = 100
_PROBE_SECONDS: Final = 120
#: Notes and diagnostics listed for one tool.
_MAX_PER_TOOL: Final = 10
#: Size of each list in the comment, counted as the poster will send it. With
#: the tool table they stay below the 60,000 characters the poster keeps.
_GAP_CHARS: Final = 7_000
_IDLE_CHARS: Final = 5_000
_NAMES_CHARS: Final = 3_000
_NOTE_CHARS: Final = 9_000
_WARNING_CHARS: Final = 4_000
_BASELINE_CHARS: Final = 2_000
_FINDING_CHARS: Final = 16_000
#: Counts stop here. Two readable integers can add up to one Python will not print.
_MAX_COUNT: Final = 10**9
#: Notes, diagnostics and warnings in the step log: a tool name, a line, all lines.
_LOG_NAME_CHARS: Final = 64
_LOG_LINE_CHARS: Final = 10_000
_LOG_CHARS: Final = 500_000
#: How lintro words an incomplete reason that already counts parse failures.
_UNPARSED: Final = re.compile(r"\d+ part\(s\) of \S+ output could not be parsed")
#: Controls, such as ESC and BEL, and marks that reorder the text around them.
_UNPRINTABLE: Final = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]",
)
#: The entrypoint changes to /code, so the working directory is set after it.
#: -P keeps a "lintro" directory in the workspace from replacing the pinned one.
_IN_IMAGE: Final[str] = (
    "import os, sys; os.chdir(sys.argv[1]); os.execv(sys.executable, "
    "[sys.executable, '-P', '-m', 'lintro', *sys.argv[2:]])"
)


class NoVerdictError(Exception):
    """Lintro could not be run at all."""

    def __init__(self, reason: str, log: str = "") -> None:
        """Keep the reason and any subprocess output.

        Args:
            reason: Fixed text for the verdict.
            log: Untrusted output, for the step log only.
        """
        super().__init__(reason)
        self.log = log


@dataclass(frozen=True, slots=True, kw_only=True)
class Request:
    """Validated action inputs."""

    mode: str
    directory: Path
    paths: tuple[str, ...]
    tools: str
    tool_options: str
    config: str
    runtime: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Outcome:
    """What one attempt produced."""

    code: int
    reason: str = ""
    report: dict[str, Any] | None = None
    log: str = ""
    root: str = "/code"


def _existing(root: Path, value: str, name: str) -> Path:
    if value.startswith("-"):
        raise ValueError(f"{name} must not start with a dash")
    try:
        return inputs.relative_path(root, value)
    except (OSError, RuntimeError, ValueError):
        raise ValueError(
            f"{name} must be an existing relative path that stays inside its root",
        ) from None


def _entries(value: str, pattern: re.Pattern[str], name: str) -> str:
    entries = [entry.strip() for entry in value.split(",")] if value.strip() else []
    if not all(pattern.fullmatch(entry) for entry in entries):
        raise ValueError(f"{name} has an invalid entry")
    return ",".join(entries)


def parse(env: Mapping[str, str]) -> Request:
    """Validate every input before anything runs.

    Args:
        env: Step environment.

    Returns:
        The validated request; ``directory`` is relative to the workspace.

    Raises:
        ValueError: For any invalid input. The message never repeats the value.
    """
    for name, allowed in (
        ("mode", {"check", "format"}),
        ("runtime", {"image", "bare"}),
        ("comment", {"true", "false"}),
    ):
        if env[f"INPUT_{name.upper()}"] not in allowed:
            raise ValueError(f"{name} must be one of {', '.join(sorted(allowed))}")
    if not KEY.fullmatch(env["INPUT_COMMENT_KEY"]):
        raise ValueError("comment-key must match [a-z0-9][a-z0-9_-]{0,63}")
    workspace = Path(env["GITHUB_WORKSPACE"]).resolve()
    directory = _existing(
        workspace,
        env["INPUT_WORKING_DIRECTORY"],
        "working-directory",
    )
    if not directory.is_dir():
        raise ValueError("working-directory must be a directory")
    paths = tuple(p for p in map(str.strip, env["INPUT_PATHS"].splitlines()) if p)
    if not paths:
        raise ValueError("paths must name at least one path")
    for path in paths:
        # A bare comma is lintro's command separator, not a path.
        if path == ",":
            raise ValueError("paths must be listed one per line")
        _existing(directory, path, "paths")
    config = env["INPUT_CONFIG"]
    if config and not _existing(directory, config, "config").is_file():
        raise ValueError("config must be a file")
    return Request(
        mode=env["INPUT_MODE"],
        directory=directory.relative_to(workspace),
        paths=paths,
        tools=_entries(env["INPUT_TOOLS"], _TOOL, "tools"),
        tool_options=_entries(env["INPUT_TOOL_OPTIONS"], _OPTION, "tool-options"),
        config=config,
        runtime=env["INPUT_RUNTIME"],
    )


def arguments(request: Request, report: str) -> list[str]:
    """Build lintro's arguments.

    Args:
        request: Validated inputs.
        report: Where lintro writes its JSON report.

    Returns:
        Arguments after ``lintro``.
    """
    args = ["chk"] if request.mode == "check" else ["fmt", "--dry-run"]
    args += ["--exit-code-detail", "--strict-missing-tools", "--no-art", "--yes"]
    args += ["--output-format=json", f"--output={report}"]
    if request.tools:
        args.append(f"--tools={request.tools}")
    if request.tool_options:
        args.append(f"--tool-options={request.tool_options}")
    return [*args, "--", *request.paths]


def _call(command: list[str], **options: Any) -> tuple[int, str]:
    try:
        done = subprocess.run(  # nosec B603 - fixed argv, shell=False
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
            **options,
        )
    except OSError as error:
        raise NoVerdictError(f"Could not start {Path(command[0]).name}") from error
    return done.returncode, done.stdout.decode("utf-8", errors="replace")


def _probe(command: list[str], **options: Any) -> str:
    """Return the version ``lintro --version`` reports, empty when it does not."""
    try:
        code, log = _call(command, timeout=_PROBE_SECONDS, **options)
    except (NoVerdictError, subprocess.TimeoutExpired):
        return ""
    return provenance.observed_version(log) if code == 0 else ""


def run_image(
    request: Request,
    root: Path,
    out: Path,
    record: provenance.Recorder,
) -> tuple[int, str]:
    """Run the pinned image.

    Args:
        request: Validated inputs.
        root: Tree to mount at ``/code``.
        out: Directory that receives ``report.json``.
        record: Writes provenance once the runtime is resolved.

    Returns:
        Exit code and captured output.

    Raises:
        NoVerdictError: When the image cannot run here. There is no fallback.
    """
    if platform.system() != "Linux" or platform.machine() not in {"x86_64", "aarch64"}:
        raise NoVerdictError("runtime: image needs Linux on x86_64 or arm64")
    docker = shutil.which("docker")
    if docker is None:
        raise NoVerdictError("runtime: image needs Docker, which is not installed")
    try:
        manifest = json.loads(runtime.MANIFEST.read_text(encoding="utf-8"))
        pins = runtime.validate(manifest)
    except (OSError, ValueError) as error:
        record(provenance.Source.REJECTED)
        raise NoVerdictError("The action's runtime manifest is invalid") from error
    image = f"{IMAGE}@{pins['app_digest']}"
    code, log = _call([docker, "pull", "--quiet", image])
    if code != 0:
        raise NoVerdictError("Could not pull the pinned Lintro image", log)
    sandbox = (
        *(docker, "run", "--rm", "--init", "--pull=never"),
        *("--cap-drop=ALL", "--security-opt=no-new-privileges"),
        f"--user={os.getuid()}:{os.getgid()}",
        *("-e", "HOME=/tmp"),  # nosec B108 - inside the container
    )
    launch = ("python", "-I", "-c", _IN_IMAGE)
    # Before the run, so a timeout or cancellation still leaves the record.
    record(
        provenance.Source.MANIFEST,
        version=pins["lintro"],
        digest=pins["app_digest"],
        observed=_probe([*sandbox, "--network=none", image, *launch, "/", "--version"]),
    )
    # Format mode only verifies, so it installs nothing.
    install = int(request.mode == "check")
    inside = Path("/code") / request.directory
    config = str(inside / request.config) if request.config else "off"
    return _call(
        [
            *sandbox,
            *("-e", f"LINTRO_GLOBAL_CONFIG={config}"),
            *("-e", f"LINTRO_AUTO_INSTALL_DEPS={install}"),
            *("-e", "SEMGREP_ENABLE_VERSION_CHECK=0"),
            *("-v", f"{root}:/code", "-v", f"{out}:/out", image),
            *(*launch, str(inside)),
            *arguments(request, "/out/report.json"),
        ],
    )


def run_bare(
    request: Request,
    root: Path,
    out: Path,
    record: provenance.Recorder,
) -> tuple[int, str]:
    """Run the lintro that the caller put on ``PATH``.

    Args:
        request: Validated inputs.
        root: Tree to run in.
        out: Directory that receives ``report.json``.
        record: Writes provenance once the runtime is resolved.

    Returns:
        Exit code and captured output.

    Raises:
        NoVerdictError: When lintro is not installed.
    """
    lintro = shutil.which("lintro")
    if lintro is None:
        raise NoVerdictError("runtime: bare needs lintro on PATH")
    directory = root / request.directory
    # Tools can run pull request code: no credentials, no runner command files.
    env = {
        name: value
        for name, value in os.environ.items()
        if not inputs.is_credential(name) and not _ENV_DROPPED.match(name)
    }
    config = str(directory / request.config) if request.config else "off"
    env["LINTRO_GLOBAL_CONFIG"] = config
    version = _probe([lintro, "--version"], cwd=directory, env=env)
    record(provenance.Source.BARE, observed=version)
    command = [lintro, *arguments(request, str(out / "report.json"))]
    return _call(command, cwd=directory, env=env)


def read_report(path: Path) -> dict[str, Any] | None:
    """Read a report that pull request code may have written.

    Args:
        path: Expected report.

    Returns:
        The report, or None when it is missing or malformed. A link or an
        oversized file is removed, so no later step can follow or upload it.
    """
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_REPORT_BYTES:
            path.unlink()
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        # A lone surrogate is valid JSON, but could not be printed or written.
        text = json.dumps(data, ensure_ascii=False).encode("utf-8", "replace")
        data = json.loads(text)
    except (OSError, ValueError, RecursionError):
        return None
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list) or not all(isinstance(r, dict) for r in results):
        return None
    return dict(data)


def _unreadable(error: OSError) -> None:
    # os.walk skips what it cannot list unless told otherwise.
    raise error


def copy_workspace(workspace: Path, target: Path) -> None:
    """Copy the workspace so that no link in the copy leads out of it.

    Links stay links. One that is absolute or climbs out could take a write back
    into the original tree, also when its target does not exist yet.

    Args:
        workspace: Resolved workspace.
        target: New directory for the copy.

    Raises:
        NoVerdictError: When a link in the copy resolves outside it.
    """
    shutil.copytree(workspace, target, symlinks=True)
    root = Path(os.path.realpath(target))
    for parent, directories, files in os.walk(root, onerror=_unreadable):
        for name in (*directories, *files):
            path = Path(parent, name)
            if path.is_symlink() and not Path(os.path.realpath(path)).is_relative_to(
                root,
            ):
                raise NoVerdictError(
                    "mode: format cannot copy a symbolic link that is absolute or"
                    " leads out of the workspace; see the job log",
                    f"Symbolic link: {path.relative_to(root).as_posix()!r}",
                )


def execute(
    request: Request,
    workspace: Path,
    work: Path,
    record: provenance.Recorder,
) -> Outcome:
    """Run lintro and decide the verdict.

    Args:
        request: Validated inputs.
        workspace: Resolved workspace.
        work: Private directory for the copy and the report.
        record: Writes provenance once the runtime is resolved.

    Returns:
        The outcome.
    """
    out = work / "out"
    out.mkdir()
    root = workspace
    runner = run_image if request.runtime == "image" else run_bare
    try:
        if request.mode == "format":
            root = work / "tree"
            copy_workspace(workspace, root)
        code, log = runner(request, root, out, record)
    finally:
        if root != workspace:
            shutil.rmtree(root, ignore_errors=True)
    report = read_report(out / "report.json")
    if code == 2:
        reason = "Lintro rejected its options or configuration; see the job log"
        return Outcome(code=2, reason=reason, log=log)
    if report is None:
        # Lintro can also crash with exit 1, which must not read as findings.
        reason = f"Lintro left no readable report (exit {code})"
        return Outcome(code=3, reason=reason, log=log)
    reason = "" if code in {0, 1} else "At least one tool produced no usable verdict"
    inside = "/code" if request.runtime == "image" else str(root)
    details = [
        f"{result.get('tool')}: {result.get('output')}"
        for result in report["results"]
        if tool_note(result)
    ]
    return Outcome(
        code=code if code in {0, 1} else 3,
        reason=reason,
        report=report,
        log="\n".join([*details, *messages(report, inside)]),
        root=inside,
    )


def _clean(value: object) -> str:
    """Return a value as one line without control or reordering characters.

    Args:
        value: Any report value.

    Returns:
        The text, possibly empty.
    """
    return _UNPRINTABLE.sub("", " ".join(str(value).split()))


def _quote(value: object, limit: int) -> str:
    """Return data as an inert code span: no mention, link, HTML or marker.

    Args:
        value: Any report value.
        limit: Longest text kept.

    Returns:
        A single-line code span.
    """
    text = _clean(value).replace("`", "'").replace("|", "¦")
    return f"`{text[:limit]}…`" if len(text) > limit else f"`{text or '-'}`"


def _text(value: object) -> str:
    """Return a report value that is a string with something to show.

    Args:
        value: Any report value.

    Returns:
        The string, or an empty one for blank text and other types.
    """
    return value if isinstance(value, str) and _clean(value) else ""


def _count(value: object) -> int:
    """Return a report value that is a positive integer, else zero.

    Args:
        value: Any report value.

    Returns:
        The count, at most ``_MAX_COUNT``; a bool is not one.
    """
    return min(value, _MAX_COUNT) if type(value) is int and value > 0 else 0


def _amount(count: int) -> str:
    """Word a count, marking one that stopped at the limit.

    Args:
        count: A result of :func:`_count`, or a sum of them.

    Returns:
        The number, or the limit followed by ``+``.
    """
    return f"{_MAX_COUNT}+" if count >= _MAX_COUNT else str(count)


def _objects(value: object) -> list[dict[str, Any]]:
    """Return the objects in a report value that should be a list of them.

    Args:
        value: Any report value.

    Returns:
        Its well-formed entries, in order.
    """
    entries = value if isinstance(value, list) else []
    return [entry for entry in entries if isinstance(entry, dict)]


def _metadata(result: Mapping[str, Any], key: str) -> list[dict[str, Any]]:
    metadata = result.get("metadata")
    return _objects(metadata.get(key) if isinstance(metadata, dict) else None)


def _budget_messages(report: Mapping[str, Any]) -> list[str]:
    summary = report.get("summary")
    warnings = (
        summary.get("timeout_budget_warnings") if isinstance(summary, dict) else None
    )
    return [
        message
        for entry in _objects(warnings)
        if (message := _text(entry.get("message")))
    ]


def _cost(line: str) -> int:
    # The poster adds a character after each construct it makes inert.
    return len(comment._LIVE.sub("\\g<0> ", line)) + 1


def _capped(entries: list[tuple[str, int]], budget: int) -> list[str]:
    """Keep list lines within a size, then say how many entries were left out.

    Args:
        entries: Each line with the number of entries it stands for.
        budget: Characters the lines may take.

    Returns:
        The leading lines that fit, then the omission notice, if any.
    """
    lines: list[str] = []
    for index, (line, _) in enumerate(entries):
        budget -= _cost(line)
        if budget < 0:
            left = sum(stands_for for _, stands_for in entries[index:])
            return [*lines, f"- … and {left} more"]
        lines.append(line)
    return lines


def tool_reasons(result: Mapping[str, Any]) -> list[str]:
    """Return everything that says a tool gave no complete verdict.

    Args:
        result: One entry of the report's ``results``.

    Returns:
        The distinct reasons; none for a complete result.
    """
    reasons = [
        str(result[key])
        for key in (
            "unavailable_reason",
            "skip_reason",
            "incomplete_reason",
            "residual_unknown_reason",
        )
        if result.get(key)
    ]
    said = " ".join(reasons)
    # A flag is added only when no reason already says the same.
    if result.get("timed_out") is True and "timed out" not in said:
        reasons.append("timed out")
    if result.get("execution_failed") is True and "fail" not in said:
        reasons.append("tool failed")
    unparsed = _count(result.get("parse_failures_count"))
    if unparsed and not any(map(_UNPARSED.match, reasons)):
        amount = _amount(unparsed)
        reasons.append(f"{amount} part(s) of the output could not be parsed")
    unmeasured = result.get("residual_unknown") is True
    explained = result.get("residual_unknown_reason")
    if unmeasured and not explained and "remaining issues unknown" not in said:
        reasons.append("remaining issues unknown")
    if result.get("incomplete") is True and not reasons:
        reasons.append("incomplete")
    return list(dict.fromkeys(reasons))


def tool_note(result: Mapping[str, Any]) -> str:
    """Return why a tool gave no complete verdict.

    Args:
        result: One entry of the report's ``results``.

    Returns:
        The reasons in one line, or an empty string for a complete result.
    """
    return "; ".join(tool_reasons(result))


def issues_cell(result: Mapping[str, Any]) -> str:
    """Return what to show as a tool's issue count, which zero must not fake.

    Args:
        result: One entry of the report's ``results``.

    Returns:
        ``-`` for a tool that did not run, ``unknown`` or ``ERROR`` when the
        count cannot be trusted or is not one, else the count.
    """
    status, count = result.get("status"), result.get("issues_count", 0)
    if status in ("skipped", "unavailable"):
        return "-"
    if result.get("execution_failed") is True:
        return "ERROR"
    if result.get("residual_unknown") is True:
        return "unknown"
    if result.get("incomplete") is True or (status == "failed" and count == 0):
        return "ERROR"
    if type(count) is not int or count < 0:
        return "unknown"
    return _amount(min(count, _MAX_COUNT))


def _location(diagnostic: Mapping[str, Any], root: str) -> str:
    path = _text(diagnostic.get("path")).removeprefix(f"{root}/")
    line = _count(diagnostic.get("line"))
    if path:
        return f"{path}:{line}" if line else path
    return f"line {line}" if line else ""


def note_lines(results: list[dict[str, Any]], root: str) -> list[str]:
    """Render each tool's notes and diagnostics, which are not findings.

    Args:
        results: Entries of the report's ``results``.
        root: Directory lintro ran in, removed from the start of a path.

    Returns:
        A bounded list item per distinct note and diagnostic, by tool.
    """
    # Keyed by the whole text, so entries that only look alike once cut both count.
    tools: dict[str, dict[tuple[str, ...], str]] = {}
    for result in results:
        items = tools.setdefault(_quote(result.get("tool"), 40), {})
        for note in _metadata(result, "notes"):
            text = _text(note.get("summary")) or _text(note.get("message"))
            if text:
                items[(text,)] = _quote(text, 200)
        for entry in _objects(result.get("diagnostics")):
            message = _text(entry.get("message"))
            if not message:
                continue
            parts = [
                (_location(entry, root), 120),
                (_text(entry.get("type")), 40),
                (_text(entry.get("rule_id")), 80),
                (message, 200),
            ]
            key = tuple(part for part, _ in parts)
            items[key] = " ".join(_quote(part, size) for part, size in parts if part)
    entries: list[tuple[str, int]] = []
    for tool, items in tools.items():
        shown = list(items.values())[:_MAX_PER_TOOL]
        entries += [(f"- {tool}: {item}", 1) for item in shown]
        left = len(items) - _MAX_PER_TOOL
        if left > 0:
            entries.append((f"- {tool}: … and {left} more", left))
    return _capped(entries, _NOTE_CHARS)


def warning_lines(report: Mapping[str, Any]) -> list[str]:
    """Render what the run as a whole warned about.

    Args:
        report: Lintro's report.

    Returns:
        Bounded list items for config diagnostics and for tools that came
        close to their timeout.
    """
    lines = []
    for entry in _objects(report.get("diagnostics")):
        message = _text(entry.get("message"))
        if not message:
            continue
        line = f"- Config {_quote(_text(entry.get('code')) or '-', 40)}"
        if location := _text(entry.get("location")):
            line += f" at {_quote(location, 80)}"
        line += f": {_quote(message, 200)}"
        if suggestion := _text(entry.get("suggestion")):
            line += f" Suggestion: {_quote(suggestion, 80)}"
        lines.append(line)
    lines += [
        f"- Timeout budget warning: {_quote(message, 200)}"
        for message in _budget_messages(report)
    ]
    return _capped([(line, 1) for line in lines], _WARNING_CHARS)


def baseline_lines(report: Mapping[str, Any]) -> list[str]:
    """Count what a baseline hid and which suppressions need attention.

    Args:
        report: Lintro's report.

    Returns:
        Bounded list items, the total first; none when there is nothing.
    """
    lines = []
    hidden = 0
    for result in report.get("results", []):
        tool = _quote(result.get("tool"), 40)
        if count := _count(result.get("baselined_count")):
            hidden += count
            lines.append(f"- {tool}: {_quote(_amount(count), 12)} baselined finding(s)")
        statuses = [entry.get("status") for entry in _metadata(result, "suppressions")]
        overdue = [
            f"{_quote(statuses.count(status), 10)} {status}"
            for status in ("expired", "stale")
            if status in statuses
        ]
        if overdue:
            lines.append(f"- {tool}: {', '.join(overdue)} suppression(s)")
    summary = report.get("summary")
    stated = summary.get("total_baselined") if isinstance(summary, dict) else None
    if total := _count(stated) or _count(hidden):
        lines.insert(0, f"- {_quote(_amount(total), 12)} baselined finding(s) in total")
    return _capped([(line, 1) for line in lines], _BASELINE_CHARS)


def messages(report: Mapping[str, Any], root: str) -> list[str]:
    """Word the run's warnings and each tool's notes, for the step log.

    Args:
        report: Lintro's report.
        root: Directory lintro ran in.

    Returns:
        Bounded untrusted lines, to be printed only while commands are stopped.
        The last says how many were left out, if any.
    """
    lines = []
    for entry in _objects(report.get("diagnostics")):
        keys = ("code", "location", "message", "suggestion")
        if text := ": ".join(filter(None, (_text(entry.get(key)) for key in keys))):
            lines.append(f"config: {text}")
    lines += [f"timeout budget: {message}" for message in _budget_messages(report)]
    for result in report.get("results", []):
        # Repeated on every line below, so a long name would multiply the log.
        tool = _clean(result.get("tool"))[:_LOG_NAME_CHARS]
        lines += [
            f"{tool}: note: {text}"
            for note in _metadata(result, "notes")
            if (text := _text(note.get("message")) or _text(note.get("summary")))
        ]
        for entry in _objects(result.get("diagnostics")):
            if message := _text(entry.get("message")):
                parts = (
                    _location(entry, root),
                    _text(entry.get("type")),
                    _text(entry.get("rule_id")),
                    message,
                )
                lines.append(f"{tool}: {': '.join(filter(None, parts))}")
    cut = [
        f"{line[:_LOG_LINE_CHARS]}…" if len(line) > _LOG_LINE_CHARS else line
        for line in dict.fromkeys(lines)
    ]
    return _capped([(line, 1) for line in cut], _LOG_CHARS)


def findings(outcome: Outcome) -> list[tuple[str, str, str]]:
    """Flatten the report's issues, with paths relative to the workspace.

    Args:
        outcome: What happened.

    Returns:
        Tool and code, location, and message of each issue.
    """
    found = []
    for result in (outcome.report or {}).get("results", []):
        issues = result.get("issues")
        for issue in issues if isinstance(issues, list) else []:
            if isinstance(issue, dict):
                rule = f"{result.get('tool')}/{issue.get('code') or '-'}"
                name = str(issue.get("file") or "").removeprefix(f"{outcome.root}/")
                where = f"{name}:{issue.get('line') or 0}"
                found.append((rule, where, str(issue.get("message") or "")))
    return found


def render(outcome: Outcome, mode: str, runtime_name: str, sha: str) -> str:
    """Render the bounded Markdown body shared by comment and job summary.

    Args:
        outcome: What happened.
        mode: ``check`` or ``format``.
        runtime_name: ``image`` or ``bare``.
        sha: Commit under test.

    Returns:
        Markdown without the marker; every report value is an inert code span.
    """
    name = verdict.VERDICTS[outcome.code]
    lines = [f"### Lintro {mode}: {name}", ""]
    if outcome.reason:
        lines += [f"{outcome.reason}.", ""]
    report = outcome.report or {}
    every = report.get("results", [])
    results = every[:_MAX_TOOLS]
    ran = [r for r in results if r.get("status") != "not_run"]
    idle = [r for r in results if r.get("status") == "not_run"]
    if ran:
        lines += ["| Tool | Status | Issues |", "| --- | --- | --- |"]
        lines += [
            f"| {_quote(r.get('tool'), 40)} | {_quote(r.get('status'), 20)}"
            f" | {_quote(issues_cell(r), 12)} |"
            for r in ran
        ]
        lines.append("")
    elif outcome.report is not None and all(
        r.get("status") == "not_run" for r in every
    ):
        lines += ["No tool checked any file.", ""]
    if len(every) > _MAX_TOOLS:
        lines += [f"… and {len(every) - _MAX_TOOLS} more tool(s) not listed.", ""]
    gaps = [
        (f"- {_quote(r.get('tool'), 40)}: {'; '.join(quoted)}", 1)
        for r in ran
        if (quoted := [_quote(reason, 150) for reason in tool_reasons(r)])
    ]
    # A tool can also decline, so say why instead of guessing.
    reasons: dict[str, list[str]] = {}
    for r in idle:
        why = _quote(r.get("not_run_reason") or "no reason given", 150)
        reasons.setdefault(why, []).append(_quote(r.get("tool"), 40))
    declined = []
    for why, tools in reasons.items():
        names = _capped([(tool, 1) for tool in tools], _NAMES_CHARS)
        listed = ", ".join(name.removeprefix("- ") for name in names)
        declined.append((f"- {listed}: {why}", len(tools)))
    for title, section in (
        ("Skipped or incomplete", _capped(gaps, _GAP_CHARS)),
        ("Not run", _capped(declined, _IDLE_CHARS)),
        ("Notes", note_lines(every, outcome.root)),
        ("Warnings", warning_lines(report)),
        ("Baseline and suppressions", baseline_lines(report)),
    ):
        if section:
            lines += [f"**{title}**", "", *section, ""]
    found = findings(outcome)
    if found:
        shown: list[str] = []
        budget = _FINDING_CHARS
        for rule, where, message in found[:_MAX_FINDINGS]:
            line = f"- {_quote(where, 120)} {_quote(rule, 80)} {_quote(message, 200)}"
            budget -= _cost(line)
            if budget < 0:
                break
            shown.append(line)
        total = f"{len(shown)} of {len(found)} findings"
        lines += [f"<details><summary>{total}</summary>", "", *shown]
        lines += ["", "</details>", ""]
    lines.append(f"Runtime {_quote(runtime_name, 10)}, commit {_quote(sha, 40)}.")
    return "\n".join(lines) + "\n"


def commit(env: Mapping[str, str]) -> str:
    """Return the commit to name in the result.

    Args:
        env: Step environment.

    Returns:
        The head on ``pull_request``, where ``GITHUB_SHA`` is a temporary merge
        commit, else ``GITHUB_SHA``.
    """
    if env.get("GITHUB_EVENT_NAME") == "pull_request":
        head = event.pull_request(env).get("head")
        sha = head.get("sha") if isinstance(head, dict) else None
        if isinstance(sha, str) and _SHA.fullmatch(sha):
            return sha
    return env.get("GITHUB_SHA", "")


def _attempt(
    env: Mapping[str, str],
    work: Path,
    record: provenance.Recorder | None = None,
) -> Outcome:
    try:
        # First, because the comment step reports failed for a bad input too.
        request = parse(env)
        if env["INPUT_COMMENT_STATUS"] not in _MAY_RUN:
            reason = (
                "Lintro did not run, because this job's token can write to the pull"
                " request, or that could not be ruled out; see comment-status"
            )
            return Outcome(code=3, reason=reason)
        # Before lintro, so a crash or cancellation cannot leave it out.
        (Path(env["RUNNER_TEMP"]) / EXECUTED).touch()
        return execute(
            request,
            Path(env["GITHUB_WORKSPACE"]).resolve(),
            work,
            record or provenance.Recorder(env),
        )
    except ValueError as error:
        return Outcome(code=2, reason=str(error))
    except NoVerdictError as error:
        return Outcome(code=3, reason=str(error), log=error.log)
    except (OSError, shutil.Error) as error:
        return Outcome(code=3, reason=f"The action failed ({type(error).__name__})")


def main() -> int:
    """Run one check and publish outputs, job summary and comment body.

    Returns:
        The detailed exit code; only a pass is 0.
    """
    env = os.environ
    mode = env["INPUT_MODE"]
    if mode == "comment":
        return 0
    temp = Path(env["RUNNER_TEMP"]).resolve()
    work = Path(tempfile.mkdtemp(prefix="lintro-check-", dir=temp))
    record = provenance.Recorder(env)
    outcome = _attempt(env, work, record)
    if not record.done:
        record(provenance.Source.SKIPPED)
    output = Path(env["GITHUB_OUTPUT"])
    summary = Path(env["GITHUB_STEP_SUMMARY"])
    key = env["INPUT_COMMENT_KEY"]
    paths = {"report-path": "", "comment-body-path": ""}
    if outcome.report is not None:
        paths["report-path"] = str(work / "out" / "report.json")
    body = ""
    # Without a valid mode and key there is no comment this could belong to.
    if mode in {"check", "format"} and KEY.fullmatch(key):
        body = render(outcome, mode, env["INPUT_RUNTIME"], commit(env))
        target = work / "comment.md"
        target.write_text(
            f"<!-- lintro-{mode}:{key} -->\n{body}",
            encoding="utf-8",
            newline="\n",
        )
        paths["comment-body-path"] = str(target)
    with output.open("a", encoding="utf-8") as stream:
        stream.writelines(f"{name}={value}\n" for name, value in paths.items())
    found = findings(outcome)
    return verdict.publish(
        outcome.code,
        output,
        summary,
        findings=[(rule, f"{where} {message}") for rule, where, message in found],
        reason=outcome.reason,
        log=outcome.log,
        body=body,
    )


if __name__ == "__main__":
    raise SystemExit(main())
