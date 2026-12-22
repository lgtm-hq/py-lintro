#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Check that a built lintro binary can run Trivy (#423).

A compiled lintro starts Trivy through a launcher: it runs its own payload
binary again, which enters the held policy directory and replaces itself
with Trivy, so the process lintro times out is Trivy's. Nothing else in the
release gate takes that path. This driver runs ``lintro check --tools
trivy`` through the binary on a throwaway project and requires:

1. With the fake trivy fixture (``fixtures/fake-trivy``, always): the
   synthetic GitHub token under ``./--help``, a directory named like an
   option, is reported, and Trivy started in the directory that holds
   ``trivy.yaml``.
2. With the fake trivy told to hang: the run times out and the scanner
   process itself is gone afterwards.
3. With a real ``trivy`` on PATH (developer machines; release runners have
   none): Trivy's own ``github-pat`` rule reports the same token.

Stdlib only: the runner has no lintro environment, only ``python3``.

Usage:
    python3 scripts/build/drive_trivy_gate.py <binary-path>

Exit status is 0 when every check passed, 1 otherwise. The diagnosis goes to
stdout so it lands in the workflow log.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404 - the binary under test is spawned with shell=False
import sys
import tempfile
import time
from pathlib import Path

#: Whole-command budget, including the cold onefile extraction.
COMMAND_BUDGET_SECONDS = 120

#: Seconds lintro gives the hanging fake before it stops it.
HANG_TIMEOUT_SECONDS = 5

#: How long the stopped scanner may take to disappear.
REAP_GRACE_SECONDS = 10

#: The fake trivy fixture.
FAKE_DIR = Path(__file__).resolve().parent / "fixtures" / "fake-trivy"

#: Where the secret sits, relative to the project.
SECRET_FILE = "--help/vendor/settings.ini"


class GateError(Exception):
    """One check failed; the message is the diagnosis."""


def _stage(work: Path) -> Path:
    """Stage a git root with a secret-only trivy.yaml and a token.

    The token is assembled here so no token-shaped literal sits in the
    repository.

    Args:
        work: Scratch directory.

    Returns:
        The project's real path.
    """
    project = work / "project"
    (project / ".git").mkdir(parents=True)
    (project / "trivy.yaml").write_text("scan:\n  scanners: [secret]\n")
    secret = project / SECRET_FILE
    secret.parent.mkdir(parents=True)
    token = "ghp" + "_" + "abcdefghijklmnopqrstuvwxyzABCDEF0123"
    secret.write_text(f"[github]\ntoken = {token}\n")
    return project.resolve()


def _check(
    binary: str,
    project: Path,
    env: dict[str, str],
    *extra: str,
) -> tuple[int, dict, str]:
    """Run ``lintro check --tools trivy`` on ``./--help``.

    Args:
        binary: The binary under test.
        project: Directory to run in.
        env: Environment for the run.
        *extra: More ``check`` arguments.

    Returns:
        Exit status, Trivy's entry from the JSON summary, and all output.

    Raises:
        GateError: The run outlived its budget or printed no summary.
    """
    try:
        proc = subprocess.run(  # nosec B603 - fixed argv, shell=False
            [
                binary,
                "check",
                "--tools",
                "trivy",
                "--output-format",
                "json",
                *extra,
                "./--help",
            ],
            cwd=project,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=COMMAND_BUDGET_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise GateError(f"lintro did not exit within {exc.timeout}s") from exc
    output = proc.stdout + proc.stderr
    start = proc.stdout.rfind('\n{\n  "results"')
    try:
        summary, _ = json.JSONDecoder().raw_decode(proc.stdout, start + 1)
        (entry,) = [r for r in summary["results"] if r.get("tool") == "trivy"]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise GateError(f"no trivy result in the output:\n{output}") from exc
    return proc.returncode, entry, output


def _assert_secret(status: int, entry: dict, output: str, label: str) -> None:
    """Require the github-pat finding in ``SECRET_FILE``.

    Args:
        status: lintro's exit status.
        entry: Trivy's result.
        output: All output, for the diagnosis.
        label: Which run this was.

    Raises:
        GateError: The finding is missing.
    """
    found = {(i.get("file"), i.get("code")) for i in entry.get("issues") or []}
    if status != 1 or found != {(SECRET_FILE, "github-pat")}:
        raise GateError(
            f"{label}: expected exactly the github-pat finding in {SECRET_FILE} "
            f"(exit 1), got exit {status} and {sorted(found)}:\n{output}",
        )


def _alive(pid: int) -> bool:
    """Return whether a process exists.

    Args:
        pid: Process id.

    Returns:
        True while the process exists.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def run_gate(binary: str) -> list[str]:
    """Run every check against ``binary``.

    Args:
        binary: The binary under test.

    Returns:
        One success line per check.

    Raises:
        GateError: A check failed.
    """
    real_trivy = shutil.which("trivy")
    passed: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        project = _stage(work)
        record = work / "record"
        base = {
            **os.environ,
            "LINTRO_GLOBAL_CONFIG": "off",
            "TRIVY_SKIP_VERSION_CHECK": "true",
            "TRIVY_DISABLE_TELEMETRY": "true",
            "TRIVY_CACHE_DIR": str(work / "trivy-cache"),
        }
        fake = {
            **base,
            "PATH": f"{FAKE_DIR}{os.pathsep}{base.get('PATH', '')}",
            "LINTRO_FAKE_TRIVY_RECORD": str(record),
        }

        status, entry, output = _check(binary, project, fake)
        _assert_secret(status, entry, output, "fake trivy")
        _, cwd = record.read_text().split(" ", 1)
        if cwd.strip() != str(project):
            raise GateError(f"trivy started in {cwd.strip()!r}, not {project}")
        passed.append("fake trivy: secret reported, started beside trivy.yaml")

        record.unlink()
        status, entry, output = _check(
            binary,
            project,
            {**fake, "LINTRO_FAKE_TRIVY_HANG": "1"},
            "--tool-options",
            f"trivy:timeout={HANG_TIMEOUT_SECONDS}",
        )
        if status == 0 or not entry.get("timed_out"):
            raise GateError(f"hanging trivy: no timed-out run (exit {status}):\n{output}")
        if not record.exists():
            raise GateError(f"hanging trivy never started:\n{output}")
        pid = int(record.read_text().split(" ", 1)[0])
        deadline = time.monotonic() + REAP_GRACE_SECONDS
        while _alive(pid) and time.monotonic() < deadline:
            time.sleep(0.2)
        if _alive(pid):
            os.kill(pid, 9)
            raise GateError(f"trivy (pid {pid}) outlived lintro's timeout")
        passed.append("hanging trivy: the timeout stopped the scanner itself")

        if real_trivy:
            status, entry, output = _check(binary, project, base)
            _assert_secret(status, entry, output, f"real trivy ({real_trivy})")
            passed.append(f"real trivy ({real_trivy}): secret reported")
        else:
            passed.append("real trivy: not on PATH, fake trivy checks only")
    return passed


def main(argv: list[str]) -> int:
    """Run the gate.

    Args:
        argv: Command-line arguments after the program name.

    Returns:
        Exit status.
    """
    if len(argv) != 1:
        print("usage: drive_trivy_gate.py <binary-path>")
        return 2
    binary = os.path.abspath(argv[0])
    if not os.path.isfile(binary):
        print(f"FAIL trivy gate: binary not found: {argv[0]}")
        return 1
    try:
        passed = run_gate(binary)
    except GateError as exc:
        print(f"FAIL trivy gate: {exc}")
        return 1
    for line in passed:
        print(f"OK trivy gate: {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
