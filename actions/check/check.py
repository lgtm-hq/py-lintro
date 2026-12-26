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
    details = [
        f"{result.get('tool')}: {result.get('output')}"
        for result in report["results"]
        if tool_note(result)
    ]
    return Outcome(
        code=code if code in {0, 1} else 3,
        reason=reason,
        report=report,
        log="\n".join(details),
        root="/code" if request.runtime == "image" else str(root),
    )


def _quote(value: object, limit: int) -> str:
    """Return data as an inert code span: no mention, link, HTML or marker.

    Args:
        value: Any report value.
        limit: Longest text kept.

    Returns:
        A single-line code span.
    """
    text = " ".join(str(value).split()).replace("`", "'").replace("|", "¦")
    return f"`{text[:limit]}…`" if len(text) > limit else f"`{text or '-'}`"


def tool_note(result: Mapping[str, Any]) -> str:
    """Return why a tool gave no complete verdict.

    Args:
        result: One entry of the report's ``results``.

    Returns:
        The reason, or an empty string for a complete one.
    """
    for key in (
        "unavailable_reason",
        "skip_reason",
        "incomplete_reason",
        "residual_unknown_reason",
    ):
        if result.get(key):
            return str(result[key])
    if result.get("timed_out"):
        return "timed out"
    return "tool failed" if result.get("execution_failed") else ""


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
    results = (outcome.report or {}).get("results", [])[:_MAX_TOOLS]
    ran = [r for r in results if r.get("status") != "not_run"]
    idle = [r for r in results if r.get("status") == "not_run"]
    notes = [(r.get("tool"), note) for r in ran if (note := tool_note(r))]
    if ran:
        lines += ["| Tool | Status | Issues |", "| --- | --- | --- |"]
        lines += [
            f"| {_quote(r.get('tool'), 40)} | {_quote(r.get('status'), 20)}"
            f" | {_quote(r.get('issues_count', 0), 10)} |"
            for r in ran
        ]
        lines.append("")
    elif outcome.report is not None:
        lines += ["No tool checked any file.", ""]
    if notes:
        lines += ["**Skipped or incomplete**", ""]
        lines += [f"- {_quote(tool, 40)}: {_quote(note, 150)}" for tool, note in notes]
        lines.append("")
    if idle:
        # A tool can also decline, so say why instead of guessing.
        reasons: dict[str, list[str]] = {}
        for r in idle:
            why = _quote(r.get("not_run_reason") or "no reason given", 150)
            reasons.setdefault(why, []).append(_quote(r.get("tool"), 40))
        lines += ["**Not run**", ""]
        lines += [f"- {', '.join(tools)}: {why}" for why, tools in reasons.items()]
        lines.append("")
    found = findings(outcome)
    if found:
        shown = min(len(found), _MAX_FINDINGS)
        lines += [f"<details><summary>{shown} of {len(found)} findings</summary>", ""]
        lines += [
            f"- {_quote(where, 120)} {_quote(rule, 80)} {_quote(message, 200)}"
            for rule, where, message in found[:shown]
        ]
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
