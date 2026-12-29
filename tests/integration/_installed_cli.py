"""Check installed Lintro entry points in profiles that promise Ruff."""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - exercise the installed console script
from pathlib import Path
from typing import Any

from assertpy import assert_that


def ruff_result(output: str, *, status: str) -> dict[str, Any]:
    """Require a single Ruff result with the expected execution status.

    Args:
        output: JSON from the installed CLI.
        status: Expected status for this fixture.

    Returns:
        The validated Ruff result.
    """
    results = json.loads(output)["results"]
    assert_that(results).described_as("Expected one Ruff result").is_length(1)
    result: dict[str, Any] = results[0]
    assert_that(result["tool"]).is_equal_to("ruff")
    assert_that(result["status"]).is_equal_to(status)
    return result


def assert_installed_ruff(*, executable: Path, workdir: Path) -> None:
    """Check a clean control, a real violation and a formatting edit.

    Args:
        executable: Installed Lintro entry point beside the promised tools.
        workdir: New scratch directory outside the source tree.
    """
    workdir.mkdir()
    home = workdir / "home"
    home.mkdir()
    # Stop Lintro and Ruff from finding configuration above the scratch directory.
    (workdir / ".lintro-config.yaml").write_text("{}\n", encoding="utf-8")
    (workdir / "pyproject.toml").write_text(
        '[tool.ruff.lint]\nselect = ["F821"]\n',
        encoding="utf-8",
    )
    sample = workdir / "sample.py"
    env = {
        "PATH": str(executable.parent),
        "HOME": str(home),
        "XDG_CACHE_HOME": str(home / "cache"),
        "XDG_CONFIG_HOME": str(home / "config"),
        "PYTHONNOUSERSITE": "1",
        "PYTHONUTF8": "1",
        "CI": "true",
    }
    if os.name == "nt":
        env.update(
            SYSTEMROOT=os.environ["SYSTEMROOT"],
            USERPROFILE=str(home),
            TEMP=str(home),
            TMP=str(home),
        )

    def run(action: str, source: str, *, exit_code: int) -> dict[str, Any]:
        """Run the installed command with only its own tools on PATH.

        Args:
            action: Check or format command.
            source: Contents of the disposable file.
            exit_code: Expected process exit code.

        Returns:
            Ruff's report for the sample.

        Raises:
            AssertionError: If the command fails or its report is invalid.
        """
        sample.write_text(source, encoding="utf-8")
        process = subprocess.run(  # nosec B603 - fixed arguments and test installation
            [
                str(executable),
                action,
                "--tools",
                "ruff",
                "--yes",
                "--output-format",
                "json",
                sample.name,
            ],
            cwd=workdir,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        details = f"{action} stdout: {process.stdout}\nstderr: {process.stderr}"
        assert_that(process.returncode).described_as(details).is_equal_to(exit_code)
        try:
            return ruff_result(process.stdout, status="failed" if exit_code else "ok")
        except json.JSONDecodeError as exc:
            raise AssertionError(f"Invalid JSON from {executable} {details}") from exc

    clean = "ANSWER = 42\n"
    control = run("chk", clean, exit_code=0)
    assert_that(control["issues_count"]).is_zero()

    broken = "ANSWER = unknown_name\n"
    report = run("chk", broken, exit_code=1)
    assert_that(report).described_as("Failed Ruff report").contains_key("issues")
    findings = [
        ((workdir / issue["file"]).resolve(), issue["line"], issue["code"])
        for issue in report["issues"]
    ]
    assert_that(findings).contains((sample.resolve(), 1, "F821"))
    assert_that(sample.read_text(encoding="utf-8")).is_equal_to(broken)

    run("fmt", "ANSWER=42\n", exit_code=0)
    assert_that(sample.read_text(encoding="utf-8")).is_equal_to(clean)
